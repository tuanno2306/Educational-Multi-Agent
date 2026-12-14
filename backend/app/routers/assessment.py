import json
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request

from app.config import get_settings
from app.db import get_conn
from app.multimodal import file_parts_from_bytes, inspect_upload
from app.routers.vectors import retrieve_materials
from app.storage import storage_service

router = APIRouter(prefix="/api/assessment", tags=["assessment"])
MAX_FILE_BYTES = 50 * 1024 * 1024
DOCUMENT_TYPES = {"syllabus": "Đề cương", "textbook": "Sách giáo khoa", "lesson_plan": "Kế hoạch bài dạy", "worksheet": "Phiếu bài tập", "reference": "Tài liệu tham khảo"}


async def _uploaded_parts(form, key: str, label: str, pages: dict) -> list[dict]:
    upload = form.get(key)
    if not upload or not getattr(upload, "filename", None):
        raise HTTPException(400, f"Thiếu {label}")
    data = await upload.read(MAX_FILE_BYTES + 1)
    if not data or len(data) > MAX_FILE_BYTES:
        raise HTTPException(400, f"{label}: tệp rỗng hoặc vượt quá 50 MB")
    try:
        inspect_upload(data, upload.filename)
        return file_parts_from_bytes(data, upload.filename, label, pages.get("start"), pages.get("end"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


async def _exam_search_text(client: httpx.AsyncClient, exam: list[dict], settings) -> str:
    """Prepare text for retrieval; image-based exams need multimodal transcription."""
    if not any(part.get("type") == "image_url" for part in exam):
        text = "\n".join(part.get("text", "") for part in exam if part.get("type") == "text").strip()
        if not text:
            raise HTTPException(400, "Không đọc được nội dung đề kiểm tra để tìm học liệu.")
        return text

    instruction = (
        "Hãy trích xuất nội dung đề kiểm tra từ tài liệu được cung cấp để tìm học liệu liên quan. "
        "Giữ nguyên các câu hỏi, dữ kiện và công thức đọc được; mô tả ngắn hình vẽ nếu có. "
        "Không giải bài, không thêm dữ kiện; nếu không đọc được hãy ghi rõ. Chỉ trả về nội dung đề."
    )
    try:
        response = await client.post(
            f"{settings.nvidia_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {settings.nvidia_api_key}"},
            json={"model": settings.assessment_model, "messages": [{"role": "user", "content": [{"type": "text", "text": instruction}, *exam]}], "max_tokens": 8192, "temperature": 0, "chat_template_kwargs": {"enable_thinking": False}},
        )
        response.raise_for_status()
        choice = response.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ValueError("Nội dung đề quá dài để trích xuất đầy đủ; hãy chọn ít trang hơn.")
        text = choice["message"].get("content") or ""
        if not text.strip():
            raise ValueError("Model không trích xuất được nội dung đề.")
        return text.strip()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"Không thể đọc đề kiểm tra bằng NVIDIA (HTTP {exc.response.status_code}).") from exc
    except (httpx.RequestError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Không thể đọc đề kiểm tra để tìm học liệu.") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _retrieved_material_parts(query: str, doc_ids: list[UUID], documents: dict, pdf_cache: dict) -> list[dict]:
    material_parts = []
    try:
        for hit in retrieve_materials(query, [str(i) for i in doc_ids]):
            doc_id = str(hit.get("document_id"))
            doc = documents.get(doc_id)
            if not doc:
                raise ValueError("Kết quả tìm kiếm không thuộc tài liệu đã chọn")
            doc_type = hit.get("doc_type") or doc.get("doc_type")
            type_label = DOCUMENT_TYPES.get(doc_type, doc_type or "Không xác định")
            if hit.get("modality") == "page_image":
                page = hit.get("page")
                if type(page) is not int or page < 1 or not doc.get("storage_path"):
                    raise ValueError("Kết quả tìm kiếm thiếu thông tin trang PDF")
                if doc_id not in pdf_cache:
                    pdf_cache[doc_id] = storage_service.get_object_bytes(doc["storage_path"])[0]
                material_parts.extend(file_parts_from_bytes(pdf_cache[doc_id], doc["storage_path"], f"Học liệu {doc['title']} (loại: {type_label})", page, page))
            elif hit.get("text"):
                label = "Ghi chú do giáo viên nhập" if hit.get("modality") == "manual_text" else "Học liệu"
                material_parts.append({"type": "text", "text": f"{label} {doc['title']} (loại: {type_label}; trang {hit.get('page') or 'không xác định'}):\n{hit['text']}"})
            else:
                raise ValueError("Kết quả học liệu không có nội dung được hỗ trợ")
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        raise HTTPException(400, f"Không thể đọc học liệu: {exc}") from exc
    if not material_parts:
        raise HTTPException(400, "Không tìm thấy nội dung trong học liệu đã chọn")
    return material_parts


@router.post("/run")
async def run_assessment(request: Request):
    form = await request.form()
    try:
        config = json.loads(str(form.get("config", "{}")))
        classroom_id = UUID(config["classroom_id"])
        students = config["students"]
        ids = [UUID(item["profile_id"]) for item in students]
        doc_ids = [UUID(item["id"]) for item in config.get("documents", [])]
        if not ids or len(ids) > 30 or len(ids) != len(set(ids)) or len(doc_ids) != len(set(doc_ids)):
            raise ValueError("Danh sách học sinh hoặc học liệu không hợp lệ")
        if config.get("mode") not in ("shared", "individual"):
            raise ValueError("Chọn chế độ đề chung hoặc đề riêng")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, f"Đầu vào không hợp lệ: {exc}") from exc

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM public.v_student_assessment_context WHERE student_profile_id = ANY(%s) AND classroom_id = %s", (ids, classroom_id))
        profiles = {str(row["student_profile_id"]): row for row in cur.fetchall()}
        if len(profiles) != len(ids):
            raise HTTPException(400, "Có học sinh không thuộc lớp đã chọn hoặc không tồn tại")
        documents = {}
        if doc_ids:
            cur.execute("SELECT id, title, doc_type, grade_level, topic_name, extracted_text, storage_path FROM public.documents WHERE id = ANY(%s)", (doc_ids,))
            documents = {str(row["id"]): row for row in cur.fetchall()}
            if len(documents) != len(doc_ids):
                raise HTTPException(400, "Có học liệu không tồn tại")

    if doc_ids:
        settings = get_settings()
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT document_id FROM public.document_indexes WHERE document_id = ANY(%s) AND status = 'ready' AND collection_name = %s AND embedding_model = %s", (doc_ids, settings.qdrant_materials_collection, settings.nvidia_embedding_model))
            if len(cur.fetchall()) != len(doc_ids):
                raise HTTPException(400, "Có học liệu chưa lập chỉ mục Qdrant. Hãy lập chỉ mục trước khi đánh giá.")

    shared = []
    if config["mode"] == "shared":
        shared = await _uploaded_parts(form, "shared_exam", "Đề chung", config.get("shared_exam_pages") or {})
    # Validate every file before starting calls to the model.
    inputs = []
    for student in students:
        pid = student["profile_id"]
        exam = shared if shared else await _uploaded_parts(form, f"exam_{pid}", "Đề riêng", student.get("exam_pages") or {})
        answer = await _uploaded_parts(form, f"answer_{pid}", "Bài làm học sinh", student.get("answer_pages") or {})
        inputs.append((profiles[pid], exam, answer))

    settings = get_settings()
    if not settings.nvidia_api_key:
        raise HTTPException(503, "Chưa cấu hình NVIDIA_API_KEY")
    results = []
    async with httpx.AsyncClient(timeout=300) as client:
        pdf_cache = {}
        shared_materials = None
        for profile, exam, answer in inputs:
            material_parts = []
            if doc_ids:
                if config["mode"] == "shared" and shared_materials is not None:
                    material_parts = shared_materials
                else:
                    exam_text = await _exam_search_text(client, exam, settings)
                    teacher_hint = str(config.get("retrieval_query") or "").strip()
                    query = f"Nội dung đề kiểm tra:\n{exam_text}"
                    if teacher_hint:
                        query += f"\nThông tin bổ sung của giáo viên:\n{teacher_hint}"
                    material_parts = _retrieved_material_parts(query, doc_ids, documents, pdf_cache)
                    if config["mode"] == "shared":
                        shared_materials = material_parts
            profile_context = {key: profile.get(key) for key in ("grade_level", "plain_text_profile", "current_total_score", "differentiation_band")}
            profile_context["abilities"] = [{key: ability.get(key) for key in ("dimension_code", "dimension_name", "score", "level_label", "level_description")} for ability in profile.get("abilities") or []]
            prompt = "Hãy đánh giá sơ bộ bài làm thật dựa trên đề, hồ sơ năng lực và học liệu được cung cấp. Nêu điểm mạnh, khó khăn và gợi ý hoạt động phù hợp. Nếu không đủ dữ liệu, hãy nói rõ. Đây là kết quả demo cần giáo viên kiểm tra."
            content = [{"type": "text", "text": prompt + "\nHồ sơ năng lực trước đánh giá: " + json.dumps(profile_context, ensure_ascii=False, default=str)}, *material_parts, *exam, *answer]
            try:
                response = await client.post(f"{settings.nvidia_base_url.rstrip('/')}/chat/completions", headers={"Authorization": f"Bearer {settings.nvidia_api_key}"}, json={"model": settings.assessment_model, "messages": [{"role": "user", "content": content}], "max_tokens": 2048, "temperature": 0.2, "chat_template_kwargs": {"enable_thinking": False}})
                response.raise_for_status()
                text = response.json()["choices"][0]["message"].get("content") or ""
                if not text.strip():
                    raise ValueError("Model không trả về nội dung")
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"], "result": text, "error": None})
            except httpx.HTTPStatusError as exc:
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"], "result": None, "error": f"NVIDIA từ chối request (HTTP {exc.response.status_code}). Kiểm tra key, quyền model hoặc giới hạn API."})
            except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"], "result": None, "error": f"Không thể đánh giá: {type(exc).__name__}"})
    return {"results": results, "saved": False}

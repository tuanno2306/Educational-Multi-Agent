import json
import asyncio
import threading
import logging
import time
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request

from app.agents.assessment_baseline import (
    ANSWER_READER_MAX_TOKENS, ANSWER_READER_THINKING_LEVEL, ASSESSMENT_MAX_TOKENS,
    ASSESSMENT_READ_TIMEOUT_SECONDS, ASSESSMENT_THINKING_LEVEL, AnswerReaderError,
    AssessmentOutputError, read_answers, run_baseline,
)
from app.agents.assessment_pdf_text import embedded_text_parts
from app.agents.gemini import gemini_error_detail
from app.assessment_results import save_result
from app.config import get_settings
from app.db import get_conn
from app.multimodal import file_parts_from_bytes, inspect_upload
from app.routers.vectors import expand_materials, retrieve_materials
from app.storage import storage_service

router = APIRouter(prefix="/api/assessment", tags=["assessment"])
logger = logging.getLogger("uvicorn.error")
MAX_FILE_BYTES = 50 * 1024 * 1024
DOCUMENT_TYPES = {"syllabus": "Đề cương", "textbook": "Sách giáo khoa", "lesson_plan": "Kế hoạch bài dạy", "worksheet": "Phiếu bài tập", "reference": "Tài liệu tham khảo"}


def _model_error_message(response):
    detail = gemini_error_detail(response)
    return f"Gemini trả HTTP {response.status_code} khi đánh giá" + (f": {detail}" if detail else ".")


async def _uploaded_parts(form, key: str, label: str, pages: dict) -> list[dict]:
    upload = form.get(key)
    if not upload or not getattr(upload, "filename", None):
        raise HTTPException(400, f"Thiếu {label}")
    if not upload.filename.lower().endswith(".pdf"):
        raise HTTPException(400, f"{label}: chỉ nhận tệp PDF")
    data = await upload.read(MAX_FILE_BYTES + 1)
    if not data or len(data) > MAX_FILE_BYTES:
        raise HTTPException(400, f"{label}: tệp rỗng hoặc vượt quá 50 MB")
    try:
        await asyncio.to_thread(inspect_upload, data, upload.filename)
        image_parts = await asyncio.to_thread(file_parts_from_bytes, data, upload.filename, label, pages.get("start"), pages.get("end"))
        text_parts = await asyncio.to_thread(embedded_text_parts, data, label, pages.get("start"), pages.get("end"))
        return [*text_parts, *image_parts]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _retrieved_material_parts(questions: list[dict], hint: str, doc_ids: list[UUID], documents: dict, pdf_cache: dict, cancelled: threading.Event | None = None) -> tuple[list[dict], list[str]]:
    material_parts = []
    document_ids = [str(i) for i in doc_ids]
    def check_cancel():
        if cancelled and cancelled.is_set():
            raise RuntimeError("Đã hủy đánh giá")
    by_question = {question["id"]: question for question in questions}
    merged = {}
    warnings = []
    try:
        for question in questions:
            query = f"Câu {question['id']}: {question['text']}\nHình: {question['diagram_description']}"
            for ref in question["references"]:
                referenced = by_question.get(ref.strip())
                if referenced:
                    query += f"\nThông tin được đề dẫn tới ({ref}): {referenced['text']}\nHình: {referenced['diagram_description']}"
                else:
                    warnings.append(f"Câu {question['id']} có tham chiếu {ref} chưa xác định được; kiểm tra đề gốc.")
            if hint:
                query += f"\nThông tin bổ sung của giáo viên: {hint}"
            check_cancel()
            hits = retrieve_materials(query, document_ids, limit=5)
            logger.info("RAG câu=%s: %s node gốc: %s", question["id"], len(hits), [{"id": hit.get("node_id"), "document": hit.get("document_id"), "page": hit.get("page"), "type": hit.get("modality"), "score": hit.get("similarity_score")} for hit in hits])
            for hit in hits:
                check_cancel()
                if hit["node_id"] not in merged:
                    merged[hit["node_id"]] = {**hit, "for_questions": [], "retrieval_origin": "search"}
                if question["id"] not in merged[hit["node_id"]]["for_questions"]:
                    merged[hit["node_id"]]["for_questions"].append(question["id"])
        if not merged:
            raise ValueError("Không tìm thấy nội dung trong học liệu đã chọn")
        initial_count = len(merged)
        expanded = expand_materials(list(merged.values()), document_ids)
        for hit in expanded:
            if hit["node_id"] not in merged:
                merged[hit["node_id"]] = hit
        logger.info("RAG tổng: %s câu, %s node gốc sau gộp, %s node mở rộng, tổng %s (ảnh=%s, text=%s)", len(questions), initial_count, len(expanded), len(merged), sum(hit.get("modality") in ("image", "table_image", "formula_image", "page_image") for hit in merged.values()), sum(hit.get("modality") in ("text", "table_text", "manual_text") for hit in merged.values()))
        selected_hits = [hit for hit in merged.values() if hit.get("modality") in ("text", "table_text", "manual_text")]
        logger.info("RAG chỉ dùng text: %s node, 0 ảnh học liệu", len(selected_hits))
        for hit in selected_hits:
            check_cancel()
            doc_id = str(hit.get("document_id"))
            doc = documents.get(doc_id)
            if not doc:
                raise ValueError("Kết quả tìm kiếm không thuộc tài liệu đã chọn")
            doc_type = hit.get("doc_type") or doc.get("doc_type")
            type_label = DOCUMENT_TYPES.get(doc_type, doc_type or "Không xác định")
            if hit.get("modality") in ("image", "table_image", "formula_image"):
                image_path = hit.get("image_path")
                if not image_path:
                    raise ValueError("Kết quả tìm kiếm thiếu đường dẫn hình")
                data = storage_service.get_object_bytes(image_path)[0]
                material_parts.extend(file_parts_from_bytes(data, image_path, f"Học liệu {doc['title']} (loại: {type_label}; trang {hit.get('page') or 'không xác định'})"))
            elif hit.get("modality") == "page_image":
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
    return material_parts, list(dict.fromkeys(warnings))


@router.post("/run")
async def run_assessment(request: Request):
    form = await request.form()
    cancelled = threading.Event()
    task = asyncio.create_task(_run_assessment(form, cancelled))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.5)
            if not task.done() and await request.is_disconnected():
                cancelled.set()
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                raise HTTPException(499, "Đã hủy đánh giá")
        return await task
    finally:
        if not task.done():
            cancelled.set()
            task.cancel()


async def _run_assessment(form, cancelled):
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
            cur.execute("SELECT id, title, doc_type, grade_level, topic_name, extracted_text, storage_path FROM public.documents WHERE id = ANY(%s) AND COALESCE(metadata->>'library', 'materials') = 'materials'", (doc_ids,))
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
    if not settings.gemini_api_key:
        raise HTTPException(503, "Chưa cấu hình GEMINI_API_KEY")
    test_id = str(config.get("test_id") or uuid4())
    feedback = {item["profile_id"]: item.get("teacher_feedback") for item in students}
    run_id = str(uuid4())
    results = []
    run_warnings = []
    async with httpx.AsyncClient(timeout=300) as client:
        pdf_cache = {}
        shared_materials = None
        shared_questions = None
        for position, (profile, exam, answer) in enumerate(inputs, start=1):
            logger.info("Đánh giá học sinh %s/%s (profile=%s): bắt đầu", position, len(inputs), profile["student_profile_id"])
            material_parts = []
            parsed_questions = shared_questions if config["mode"] == "shared" else None
            profile_context = {key: profile.get(key) for key in ("grade_level", "plain_text_profile", "current_total_score", "differentiation_band")}
            profile_context["abilities"] = [{key: ability.get(key) for key in ("dimension_code", "dimension_name", "score", "level_label", "level_description")} for ability in profile.get("abilities") or []]
            started = time.monotonic()
            retrieval_seconds = 0
            stage = "đọc phiếu"
            debug = {} if config.get("debug") is True else None
            reader_log = debug if debug is not None else {}
            try:
                parsed_questions, readback, reader_usage = await read_answers(
                    client, settings, parsed_questions, exam=exam, answer=answer, debug=reader_log,
                )
                if config["mode"] == "shared" and shared_questions is None:
                    shared_questions = parsed_questions
                if doc_ids:
                    stage = "tìm học liệu"
                    if config["mode"] == "shared" and shared_materials is not None:
                        material_parts = shared_materials
                    else:
                        retrieval_started = time.monotonic()
                        try:
                            teacher_hint = str(config.get("retrieval_query") or "").strip()
                            material_parts, warnings = await asyncio.to_thread(_retrieved_material_parts, parsed_questions, teacher_hint, doc_ids, documents, pdf_cache, cancelled)
                            run_warnings.extend(warnings)
                        finally:
                            retrieval_seconds = time.monotonic() - retrieval_started
                        if config["mode"] == "shared":
                            shared_materials = material_parts
                stage = "chấm bài"
                logger.info("Đánh giá học sinh %s/%s: đã đọc %s câu, gọi chấm model=%s; phần học liệu=%s", position, len(inputs), len(parsed_questions), settings.gemini_model, len(material_parts))
                assessment, usage = await run_baseline(
                    client, settings, test_id=test_id,
                    student_id=str(profile.get("student_id") or profile["student_profile_id"]),
                    questions=parsed_questions, profile=profile_context,
                    teacher_feedback=feedback.get(str(profile["student_profile_id"])),
                    materials=material_parts, exam=exam, readback=readback, debug=debug,
                )
                usage = {"assessment": usage, "answer_reader": reader_usage,
                         "scope": "worksheet/answer reading + assessment; excludes retrieval"}
                text = json.dumps(assessment, ensure_ascii=False, indent=2)
                logger.info("Đánh giá học sinh %s/%s: Gemini hoàn tất sau %.1f giây", position, len(inputs), time.monotonic() - started)
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"], "result": text, "assessment": assessment, "usage": usage, "error": None, "parsed_questions": parsed_questions, "debug": debug})
            except (AnswerReaderError, AssessmentOutputError) as exc:
                elapsed = round(time.monotonic() - started, 3)
                logger.error("Đánh giá học sinh %s/%s thất bại sau %.1f giây: %s", position, len(inputs), elapsed, exc)
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"],
                                "result": None, "error": str(exc), "error_type": type(exc).__name__,
                                "latency_seconds": elapsed, "parsed_questions": parsed_questions, "debug": debug})
            except httpx.ReadTimeout:
                elapsed = round(time.monotonic() - started, 3)
                logger.error("Assessment read timeout run=%s position=%s elapsed=%.1fs", run_id, position, elapsed)
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"],
                                "result": None, "error": f"Hết thời gian chờ model ở bước {stage} ({ASSESSMENT_READ_TIMEOUT_SECONDS} giây chưa nhận thêm dữ liệu). Chưa có kết quả chấm; hãy thử lại sau hoặc chọn ít trang hơn.",
                                "error_type": "ReadTimeout", "latency_seconds": elapsed,
                                "parsed_questions": parsed_questions, "debug": debug})
            except httpx.HTTPStatusError as exc:
                message = _model_error_message(exc.response)
                logger.error("Đánh giá học sinh %s/%s thất bại sau %.1f giây: %s", position, len(inputs), time.monotonic() - started, message)
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"], "result": None, "error": message, "parsed_questions": parsed_questions, "debug": debug})
            except HTTPException as exc:
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"],
                                "result": None, "error": str(exc.detail), "error_type": "RetrievalError",
                                "parsed_questions": parsed_questions, "debug": debug})
            except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                logger.error("Đánh giá học sinh %s/%s thất bại sau %.1f giây (%s)", position, len(inputs), time.monotonic() - started, type(exc).__name__)
                results.append({"profile_id": str(profile["student_profile_id"]), "student_name": profile["full_name"], "result": None, "error": f"Không thể đánh giá: {type(exc).__name__}", "parsed_questions": parsed_questions, "debug": debug})
            record = results[-1]
            record.update(readback=reader_log.get("readback"), answer_reader={
                key: value for key, value in reader_log.get("answer_reader", {}).items() if key != "request"})
            record["latency_seconds"] = round(time.monotonic() - started - retrieval_seconds, 3)
            record["variant"] = "v4-worksheet-reader-debug" if debug is not None else "v4-worksheet-reader"
            record["error_stage"] = stage if record.get("error") else None
            stop_shared = config["mode"] == "shared" and (shared_questions is None or (doc_ids and shared_materials is None))
            if stop_shared:
                run_warnings.append("Không hoàn tất đọc phiếu đầu tiên hoặc truy xuất học liệu chung; đã dừng đề chung, chưa xử lý các học sinh tiếp theo.")
            metadata = {
                "run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(),
                "test_id": test_id, "provider": "gemini", "model": settings.gemini_model,
                "max_tokens": ASSESSMENT_MAX_TOKENS, "thinking_level": ASSESSMENT_THINKING_LEVEL,
                "answer_reader_max_tokens": ANSWER_READER_MAX_TOKENS, "answer_reader_thinking_level": ANSWER_READER_THINKING_LEVEL,
                "read_timeout_seconds": ASSESSMENT_READ_TIMEOUT_SECONDS,
                "variant": record["variant"],
                "profile_id": record["profile_id"], "classroom_id": str(classroom_id),
                "config": config, "warnings": list(dict.fromkeys(run_warnings)),
                "latency_scope": "worksheet/answer reading + assessment; excludes retrieval",
                "question_source_profile_id": str(inputs[0][0]["student_profile_id"]) if config["mode"] == "shared" else record["profile_id"],
            }
            try:
                record["saved_path"] = await asyncio.to_thread(save_result, record, metadata, run_id, position)
            except (OSError, ValueError):
                logger.error("Không thể lưu kết quả assessment run=%s position=%s", run_id, position)
                record["save_error"] = "Không thể lưu kết quả ra folder; kết quả vẫn hiển thị trên UI."
            if stop_shared:
                break
    return {"results": results, "warnings": list(dict.fromkeys(run_warnings)), "saved": all(r.get("saved_path") for r in results), "run_id": run_id}

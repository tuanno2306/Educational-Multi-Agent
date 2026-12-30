import json
import asyncio
import threading
import logging
import time
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import Error as PostgresError
from psycopg_pool import PoolTimeout

from app.access import require_classroom
from app.ai_usage import track_ai
from app.agents.assessment_baseline import (
    ANSWER_READER_MAX_TOKENS, ANSWER_READER_THINKING_LEVEL, ASSESSMENT_MAX_TOKENS,
    ASSESSMENT_READ_TIMEOUT_SECONDS, ASSESSMENT_THINKING_LEVEL, RECOMMENDATION_THINKING_LEVEL, AnswerReaderError,
    AssessmentOutputError, read_answers, run_baseline,
)
from app.agents.assessment_pdf_text import embedded_text_parts
from app.agents.provider import model_error_detail
from app.agents.practice import PracticeConfig
from app.assessment_results import AssessmentMaterials, save_result, select_question_materials, save_processing_report
from app.auth import User, require_staff
from app.observability import bind_log_context, event, log_step, timed
from app.processing_timings import collect_timings, processing_step, profile_step
from app.config import configured_ai_key, get_settings
from app.db import get_conn
from app.learning_profile import build_learning_profile
from app.multimodal import file_parts_from_bytes, inspect_upload
from app.result_store import save_assessment
from app.routers.vectors import expand_materials, retrieve_materials_batch
from app.storage import storage_service

router = APIRouter(prefix="/api/assessment", tags=["assessment"])
logger = logging.getLogger("eduagent")
MAX_FILE_BYTES = 50 * 1024 * 1024
DOCUMENT_TYPES = {"syllabus": "Đề cương", "textbook": "Sách giáo khoa", "lesson_plan": "Kế hoạch bài dạy", "worksheet": "Phiếu bài tập", "reference": "Tài liệu tham khảo"}


def _model_error_message(response):
    detail = model_error_detail(response)
    provider = {"nvidia": "NVIDIA", "openrouter": "OpenRouter"}.get(getattr(get_settings(), "llm_provider", "gemini"), "Gemini")
    return f"{provider} trả HTTP {response.status_code} khi đánh giá" + (f": {detail}" if detail else ".")


@profile_step("assessment.pdf.prepare", unit="files")
@timed("assessment.pdf.prepare")
async def _uploaded_parts(form, key: str, label: str, pages: dict) -> list[dict]:
    upload = form.get(key)
    if not upload or not getattr(upload, "filename", None):
        raise HTTPException(400, f"Thiếu {label}")
    if not upload.filename.lower().endswith(".pdf"):
        raise HTTPException(400, f"{label}: chỉ nhận tệp PDF")
    data = await upload.read(MAX_FILE_BYTES + 1)
    if not data or len(data) > MAX_FILE_BYTES:
        raise HTTPException(400, f"{label}: tệp rỗng hoặc vượt quá 50 MB")
    event("assessment.pdf.input", file_key=key, label=label, bytes=len(data), page_start=pages.get("start"), page_end=pages.get("end"))
    try:
        await asyncio.to_thread(inspect_upload, data, upload.filename)
        image_parts = await asyncio.to_thread(file_parts_from_bytes, data, upload.filename, label, pages.get("start"), pages.get("end"))
        text_parts = await asyncio.to_thread(embedded_text_parts, data, label, pages.get("start"), pages.get("end"))
        event("assessment.pdf.ready", file_key=key, image_pages=sum(part.get("type") == "image_url" for part in image_parts), text_pages=len(text_parts))
        return [*text_parts, *image_parts]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@timed("assessment.rag.total")
def _retrieved_material_parts(questions: list[dict], hint: str, doc_ids: list[UUID], documents: dict,
                              cancelled: threading.Event | None = None) -> tuple[AssessmentMaterials, list[str]]:
    document_ids = [str(item) for item in doc_ids]
    by_question = {question["id"]: question for question in questions}
    warnings = []
    queries = []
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
        queries.append(query)

    if cancelled and cancelled.is_set():
        raise RuntimeError("Đã hủy đánh giá")
    batches = retrieve_materials_batch(queries, document_ids, limit=5)
    merged = {}
    for question, hits in zip(questions, batches, strict=True):
        logger.info("RAG câu=%s: %s node gốc", question["id"], len(hits))
        for hit in hits:
            node = merged.setdefault(hit["node_id"], {**hit, "for_questions": [], "retrieval_origin": "search"})
            if question["id"] not in node["for_questions"]:
                node["for_questions"].append(question["id"])
    if not merged:
        raise HTTPException(400, "Không tìm thấy nội dung trong học liệu đã chọn")
    initial = len(merged)
    for hit in expand_materials(list(merged.values()), document_ids):
        merged.setdefault(hit["node_id"], hit)
    materials: AssessmentMaterials = {"node_ids_by_question": {}, "nodes_by_id": {}}
    for hit in merged.values():
        if cancelled and cancelled.is_set():
            raise RuntimeError("Đã hủy đánh giá")
        doc = documents.get(str(hit.get("document_id")))
        if doc is None:
            raise HTTPException(400, "Kết quả tìm kiếm không thuộc học liệu đã chọn")
        if hit.get("modality") not in ("text", "table_text", "manual_text") or not hit.get("text"):
            continue
        doc_type = hit.get("doc_type") or doc.get("doc_type")
        type_label = DOCUMENT_TYPES.get(doc_type, doc_type or "Không xác định")
        node_id = hit["node_id"]
        page = hit.get("page") or "không xác định"
        materials["nodes_by_id"][node_id] = f"Học liệu {doc['title']} (loại: {type_label}; trang {page}):\n{hit['text']}"
        for question_id in hit["for_questions"]:
            if question_id in by_question:
                materials["node_ids_by_question"].setdefault(question_id, []).append(node_id)
    logger.info("RAG batch: %s câu, %s node gốc, %s node sau mở rộng", len(questions), initial, len(merged))
    return materials, list(dict.fromkeys(warnings))



def _check_classroom_access(form, user: User) -> None:
    raw_config = form.get("config")
    if not raw_config:
        raise HTTPException(400, "Thiếu cấu hình đánh giá.")
    try:
        config = json.loads(str(raw_config))
        if not isinstance(config, dict) or "classroom_id" not in config:
            raise ValueError("Thiếu classroom_id")
        classroom_id = UUID(str(config["classroom_id"]))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Cấu hình lớp học không hợp lệ.") from exc

    with get_conn() as conn, conn.cursor() as cur:
        require_classroom(cur, user, classroom_id)


@router.post("/run")
async def run_assessment(request: Request, user: User = Depends(require_staff)):
    with log_step("assessment.upload.receive"):
        form = await request.form()
    await asyncio.to_thread(_check_classroom_access, form, user)
    cancelled = threading.Event()
    with track_ai(user.id, "assessment"):
        task = asyncio.create_task(_run_assessment(form, cancelled, created_by=user.id))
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


async def _run_assessment(form, cancelled, *, created_by=None):
    run_id = str(uuid4())
    with collect_timings("assessment") as timings, bind_log_context(run_id=run_id), log_step("assessment.total") as metrics:
        result = await _run_assessment_impl(form, cancelled, run_id, created_by=created_by)
        metrics.update(students=len(result["results"]), succeeded=sum(not row.get("error") for row in result["results"]),
                       failed=sum(bool(row.get("error")) for row in result["results"]), warnings=len(result["warnings"]))
        metrics["status"] = "partial_error" if metrics["failed"] else "ok"
        result["processing_timings"] = timings.report()
        try:
            await asyncio.to_thread(save_processing_report, run_id, result["processing_timings"])
        except OSError:
            logger.warning("Không lưu được thống kê thời gian cho lượt %s", run_id)
        return result


async def _run_assessment_impl(form, cancelled, run_id, *, created_by=None):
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
        use_answer_key = config.get("use_answer_key") is True
        practice_configs = {}
        for student in students:
            quota = PracticeConfig.model_validate(student.get("practice_config") or {})
            practice_configs[student["profile_id"]] = quota
            student["practice_config"] = quota.model_dump()
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, f"Đầu vào không hợp lệ: {exc}") from exc

    with processing_step("assessment.database"), log_step("assessment.database"):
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
                cur.execute("SELECT document_id FROM public.document_indexes WHERE document_id = ANY(%s) AND status = 'ready' AND collection_name = %s AND embedding_model = %s", (doc_ids, settings.qdrant_materials_collection, settings.embedding_model))
                if len(cur.fetchall()) != len(doc_ids):
                    raise HTTPException(400, "Có học liệu chưa lập chỉ mục Qdrant. Hãy lập chỉ mục trước khi đánh giá.")

    with log_step("assessment.pdf.prepare_all", students=len(students)):
        shared = []
        shared_answer_key = None
        if config["mode"] == "shared":
            shared = await _uploaded_parts(form, "shared_exam", "Đề chung", config.get("shared_exam_pages") or {})
            if use_answer_key:
                shared_answer_key = await _uploaded_parts(form, "shared_answer_key", "Đáp án giáo viên", config.get("shared_answer_key_pages") or {})
        # Validate every file before starting calls to the model.
        inputs = []
        for student in students:
            pid = student["profile_id"]
            exam = shared if shared else await _uploaded_parts(form, f"exam_{pid}", "Đề riêng", student.get("exam_pages") or {})
            answer = await _uploaded_parts(form, f"answer_{pid}", "Bài làm học sinh", student.get("answer_pages") or {})
            answer_key = shared_answer_key
            if use_answer_key and config["mode"] == "individual":
                answer_key = await _uploaded_parts(form, f"answer_key_{pid}", "Đáp án giáo viên", student.get("answer_key_pages") or {})
            inputs.append((profiles[pid], exam, answer, answer_key))

    settings = get_settings()
    if not configured_ai_key(settings):
        raise HTTPException(503, "Chưa cấu hình API key cho nhà cung cấp AI")
    test_id = str(config.get("test_id") or uuid4())
    feedback = {item["profile_id"]: item.get("teacher_feedback") for item in students}
    event("assessment.config", students=len(students), mode=config["mode"], use_answer_key=use_answer_key, documents=len(doc_ids), concurrency=settings.assessment_concurrency)
    results = []
    run_warnings = []
    async with httpx.AsyncClient(timeout=300) as client:
        shared_materials = None
        shared_questions = None
        for position, (profile, exam, answer, answer_key) in enumerate(inputs, start=1):
            with bind_log_context(student=position, profile_id=str(profile["student_profile_id"])), log_step("assessment.student.total") as student_metrics:
                logger.info("Đánh giá học sinh %s/%s (profile=%s): bắt đầu", position, len(inputs), profile["student_profile_id"])
                materials: AssessmentMaterials = {"node_ids_by_question": {}, "nodes_by_id": {}}
                incorrect_question_materials = None
                parsed_questions = shared_questions if config["mode"] == "shared" else None
                profile_context = build_learning_profile(profile, settings)
                practice_config = practice_configs[str(profile["student_profile_id"])]
                generation_plan = None
                started = time.monotonic()
                retrieval_seconds = 0
                stage = "đọc phiếu"
                student_warnings = []
                debug = {} if config.get("debug") is True else None
                reader_log = debug if debug is not None else {}
                try:
                    parsed_questions, readback, reader_usage = await read_answers(
                        client, settings, parsed_questions, exam=exam, answer=answer, debug=reader_log,
                        **({"answer_key": answer_key} if use_answer_key else {}),
                    )
                    event("assessment.reader.output", questions=len(parsed_questions), answer_parts=len(readback), reused_questions=shared_questions is not None)
                    if config["mode"] == "shared" and shared_questions is None:
                        shared_questions = parsed_questions
                    if doc_ids:
                        stage = "tìm học liệu"
                        if config["mode"] == "shared" and shared_materials is not None:
                            event("assessment.rag.reused", questions=len(parsed_questions))
                            materials = shared_materials
                        else:
                            retrieval_started = time.monotonic()
                            try:
                                teacher_hint = str(config.get("retrieval_query") or "").strip()
                                materials, warnings = await asyncio.to_thread(_retrieved_material_parts, parsed_questions, teacher_hint, doc_ids, documents, cancelled)
                                run_warnings.extend(warnings)
                            finally:
                                retrieval_seconds = time.monotonic() - retrieval_started
                            if config["mode"] == "shared":
                                shared_materials = materials
                    stage = "chấm bài"
                    material_parts = {
                        question_id: [{"type": "text", "text": materials["nodes_by_id"][node_id]} for node_id in node_ids]
                        for question_id, node_ids in materials["node_ids_by_question"].items()
                    }
                    material_count = sum(len(parts) for parts in material_parts.values())
                    logger.info("Đánh giá học sinh %s/%s: đã đọc %s câu, gọi chấm model=%s; số đoạn học liệu gửi=%s", position, len(inputs), len(parsed_questions), settings.assessment_model, material_count)
                    assessment, usage, generation_plan = await run_baseline(
                        client, settings, test_id=test_id,
                        student_id=str(profile.get("student_id") or profile["student_profile_id"]),
                        questions=parsed_questions, profile=profile_context,
                        teacher_feedback=feedback.get(str(profile["student_profile_id"])),
                        materials=material_parts, exam=exam, readback=readback, debug=debug, warnings=student_warnings,
                        practice_config=practice_config,
                        **({"use_answer_key": True} if use_answer_key else {}),
                    )
                    incorrect_ids = {
                        row["question_id"] for row in assessment["questions"]
                        if row["performance"]["correctness"] == "incorrect"
                    }
                    incorrect_question_materials = select_question_materials(materials, incorrect_ids)
                    run_warnings.extend(student_warnings)
                    usage = {"assessment": usage, "answer_reader": reader_usage,
                             "scope": "worksheet/answer reading + assessment; excludes retrieval"}
                    text = json.dumps(assessment, ensure_ascii=False, indent=2)
                    logger.info("Đánh giá học sinh %s/%s: model hoàn tất sau %.1f giây", position, len(inputs), time.monotonic() - started)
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
                record["run_id"] = run_id
                record["grading_mode"] = "answer_key" if use_answer_key else "self"
                record.update(learning_profile=profile_context, practice_config=practice_config.model_dump(),
                              generation_plan=generation_plan)
                record.update(readback=reader_log.get("readback"), answer_reader={
                    key: value for key, value in reader_log.get("answer_reader", {}).items() if key != "request"})
                record["retrieval_seconds"] = round(retrieval_seconds, 3)
                record["latency_seconds"] = round(time.monotonic() - started - retrieval_seconds, 3)
                record["variant"] = "v6-paper-plan-debug" if debug is not None else "v6-paper-plan"
                record["error_stage"] = stage if record.get("error") else None
                stop_shared = config["mode"] == "shared" and (shared_questions is None or (doc_ids and shared_materials is None))
                if stop_shared:
                    run_warnings.append("Không hoàn tất đọc phiếu đầu tiên hoặc truy xuất học liệu chung; đã dừng đề chung, chưa xử lý các học sinh tiếp theo.")
                metadata = {
                    "run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(),
                    "test_id": test_id, "provider": getattr(settings, "llm_provider", "gemini"), "model": settings.assessment_model,
                    "max_tokens": ASSESSMENT_MAX_TOKENS, "thinking_level": ASSESSMENT_THINKING_LEVEL,
                    "answer_reader_max_tokens": ANSWER_READER_MAX_TOKENS, "answer_reader_thinking_level": ANSWER_READER_THINKING_LEVEL,
                    "recommendation_thinking_level": RECOMMENDATION_THINKING_LEVEL,
                    "read_timeout_seconds": ASSESSMENT_READ_TIMEOUT_SECONDS,
                    "assessment_concurrency": settings.assessment_concurrency,
                    "variant": record["variant"],
                    "profile_id": record["profile_id"], "classroom_id": str(classroom_id),
                    "config": config, "warnings": list(dict.fromkeys(run_warnings)),
                    "latency_scope": "worksheet/answer reading + assessment; excludes retrieval",
                    "question_source_profile_id": str(inputs[0][0]["student_profile_id"]) if config["mode"] == "shared" else record["profile_id"],
                }
                try:
                    record["saved_path"] = await asyncio.to_thread(
                        save_result, record, metadata, run_id, position,
                        incorrect_question_materials=incorrect_question_materials,
                    )
                except (OSError, ValueError):
                    logger.error("Không thể lưu kết quả assessment run=%s position=%s", run_id, position)
                    record["save_error"] = "Không thể lưu kết quả ra folder; kết quả vẫn hiển thị trên UI."
                try:
                    result_id = await asyncio.to_thread(
                        save_assessment,
                        record,
                        run_id=run_id,
                        classroom_id=classroom_id,
                        created_by=created_by,
                        materials=incorrect_question_materials,
                    )
                    record["result_id"] = str(result_id)
                except (PostgresError, PoolTimeout, OSError, RuntimeError, ValueError) as exc:
                    logger.error(
                        "Không thể lưu kết quả chấm vào cơ sở dữ liệu run=%s position=%s: %s",
                        run_id, position, type(exc).__name__,
                    )
                    db_error = "Không thể lưu kết quả vào cơ sở dữ liệu; kết quả vẫn hiển thị trên UI."
                    record["save_error"] = (
                        f"{record['save_error']} {db_error}" if record.get("save_error") else db_error
                    )
                student_metrics.update(questions=len(parsed_questions or []), success=not bool(record.get("error")), error_stage=record.get("error_stage"), retrieval_seconds=record["retrieval_seconds"])
                student_metrics["status"] = "error" if record.get("error") else "ok"
                if stop_shared:
                    break
    return {"results": results, "warnings": list(dict.fromkeys(run_warnings)), "saved": all(r.get("saved_path") for r in results), "run_id": run_id}

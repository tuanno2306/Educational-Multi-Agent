import asyncio
import logging
import time
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import Error as PostgresError
from psycopg_pool import PoolTimeout

from app.access import require_profile
from app.ai_usage import track_ai
from app.agents.exercise_generator import GeneratorOutputError, GeneratorRequest, SectionRevision, generate_section
from app.agents.batches import bounded_map
from app.agents.provider import model_error_detail
from app.agents.practice import QUESTION_TYPES, QUESTION_TYPE_LABELS
from app.assessment_results import AssessmentMaterials, load_incorrect_question_materials, select_question_materials
from app.auth import User, require_staff
from app.db import get_conn
from app.observability import bind_log_context, event, log_step
from app.processing_timings import collect_timings, profile_step
from app.config import configured_ai_key, get_settings
from app.routers.vectors import retrieve_reference_exams_batch


router = APIRouter(prefix="/api/generator", tags=["generator"])
logger = logging.getLogger("eduagent")
REFERENCE_TOP_K = 10


def ensure_profile_access(payload: GeneratorRequest, user: User) -> dict:
    raw_profile_id = (payload.student_profile_id or "").strip()
    if not raw_profile_id:
        raise HTTPException(400, "Thiếu hồ sơ học sinh cho đề luyện.")
    try:
        profile_id = UUID(raw_profile_id)
    except ValueError as exc:
        raise HTTPException(400, "Thiếu hồ sơ học sinh cho đề luyện.") from exc

    with get_conn() as conn, conn.cursor() as cur:
        return require_profile(cur, user, profile_id)


@router.post("/run")
async def run_generator(
    payload: GeneratorRequest,
    request: Request,
    user: User = Depends(require_staff),
):
    await asyncio.to_thread(ensure_profile_access, payload, user)
    with track_ai(user.id, "generation"):
        return await generate_paper(payload, request)


async def generate_paper(payload, request, *, assessment_materials=None):
    if not payload.groups or not any(payload.practice_config.model_dump().values()):
        return {"sections": [], "warnings": [], "complete": True}
    if len({target.group_id for target in payload.groups}) != len(payload.groups):
        raise HTTPException(400, "Mã nhóm bài luyện bị trùng.")
    settings = get_settings()
    if not configured_ai_key(settings):
        raise HTTPException(503, "Chưa cấu hình API key cho nhà cung cấp AI")
    return await run_until_disconnect(
        request, _generate_practice(payload, settings, assessment_materials=assessment_materials), "Đã hủy sinh bài tập",
    )


async def run_until_disconnect(request, work, cancellation_message):
    task = asyncio.create_task(work)
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.5)
            if not task.done() and await request.is_disconnected():
                raise HTTPException(499, cancellation_message)
        return await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _generate_practice(payload, settings, *, revisions=None, assessment_materials=None):
    context = {key: value for key, value in {"run_id": payload.assessment_run_id, "profile_id": payload.student_profile_id}.items() if value}
    with collect_timings("generator", reuse=True) as timings, bind_log_context(generation_id=uuid4().hex[:12], **context), log_step("generator.total") as metrics:
        event("generator.config", groups=len(payload.groups), grade=payload.grade_level,
              requested_counts=_requested_counts(payload, revisions), concurrency=settings.generator_concurrency)
        result = await _generate_practice_impl(payload, settings, revisions=revisions, assessment_materials=assessment_materials)
        metrics.update(counts=result["counts"], complete=result["complete"], warnings=len(result["warnings"]),
                       retrieval_seconds=result["retrieval_seconds"])
        metrics["status"] = "ok" if result["complete"] and not result["warnings"] else "partial_error"
        result["processing_timings"] = timings.report()
        return result


def _requested_counts(payload, revisions):
    if revisions is None:
        return payload.practice_config.model_dump()
    return {kind: len(revisions[kind].indices) if kind in revisions else 0 for kind in QUESTION_TYPES}


def _is_submission_assessment(run_id: str, profile_id: str) -> bool:
    try:
        run_uuid = UUID(str(run_id))
        profile_uuid = UUID(str(profile_id))
    except (ValueError, TypeError):
        return False
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT source
                FROM public.assessment_results
                WHERE run_id = %s AND profile_id = %s
                """,
                (run_uuid, profile_uuid),
            )
            row = cur.fetchone()
    except (PostgresError, PoolTimeout, OSError, RuntimeError):
        return False
    return bool(row and row.get("source") == "submission")


@profile_step("generator.load_assessment_materials", unit="files")
async def read_assessment_materials(payload) -> tuple[AssessmentMaterials, str | None]:
    if payload.assessment_run_id and payload.student_profile_id:
        if await asyncio.to_thread(_is_submission_assessment, payload.assessment_run_id, payload.student_profile_id):
            return {"node_ids_by_question": {}, "nodes_by_id": {}}, None
        try:
            materials = await asyncio.to_thread(
                load_incorrect_question_materials, payload.assessment_run_id, payload.student_profile_id,
            )
            return materials, None
        except (OSError, ValueError) as exc:
            logger.warning("Generator không đọc được học liệu từ Assessment: %s", type(exc).__name__)
            return {"node_ids_by_question": {}, "nodes_by_id": {}}, (
                "Không đọc được học liệu từ lượt chấm Assessment. Vẫn sinh bài luyện theo luồng Kho đề tham khảo."
            )
    return {"node_ids_by_question": {}, "nodes_by_id": {}}, None


async def _generate_practice_impl(
    payload, settings, *, revisions: dict[str, SectionRevision] | None = None,
    assessment_materials: AssessmentMaterials | None = None,
):
    started = time.monotonic()
    warnings = []
    if assessment_materials is None:
        assessment_materials, warning = await read_assessment_materials(payload)
        if warning:
            warnings.append(warning)
    retrieval_started = time.monotonic()
    requested_counts = _requested_counts(payload, revisions)
    groups = payload.groups
    if revisions is not None:
        source_ids = {
            qid for kind, revision in revisions.items() for index in revision.indices
            for qid in getattr(payload.generation_plan, kind)[index].target_question_ids
        }
        groups = [group for group in groups if source_ids.intersection(group.source_question_ids)]
    # Read the document list once, batch all queries, preserve each group's results.
    # RAG batching is independent of the LLM concurrency setting.
    try:
        batches = await asyncio.to_thread(
            retrieve_reference_exams_batch, [target.query for target in groups],
            grade_level=payload.grade_level, top_k=REFERENCE_TOP_K,
        )
    except (HTTPException, PostgresError, PoolTimeout, RuntimeError, ValueError):
        ids = ", ".join(target.group_id for target in groups)
        logger.warning("Generator không truy xuất được batch kho đề cho các nhóm %s", ids)
        batches = [[] for _ in groups]
        warnings.append(f"Không truy xuất được Kho đề tham khảo cho các nhóm {ids}.")
    references = [{**target.model_dump(), "reference_excerpts": [hit["text"] for hit in hits]}
                  for target, hits in zip(groups, batches, strict=True)]
    retrieval_seconds = round(time.monotonic() - retrieval_started, 3)
    event("generator.rag.output", groups=[{"group_id": item["group_id"], "source_question_ids": item["source_question_ids"], "nodes": len(item["reference_excerpts"])} for item in references], seconds=retrieval_seconds)
    types = [kind for kind in QUESTION_TYPES if requested_counts[kind] > 0]
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30, read=600, write=60, pool=30)) as client:
        async def generate(kind):
            with bind_log_context(question_type=kind):
                return await generate_one(kind)

        async def generate_one(kind):
            label = QUESTION_TYPE_LABELS[kind]
            slots = getattr(payload.generation_plan, kind)
            revision = revisions.get(kind) if revisions is not None else None
            if revision is not None:
                slots = [slots[index] for index in revision.indices]
            ids = {qid for slot in slots for qid in slot.target_question_ids}
            related = [group for group in references if ids.intersection(group["source_question_ids"])]
            section_materials = select_question_materials(assessment_materials, ids)
            event("generator.section.input", requested_count=len(slots), source_questions=sorted(ids), reference_groups=len(related), nodes=sum(len(group["reference_excerpts"]) for group in related))
            log = {}
            try:
                exercises = await generate_section(
                    client, settings, grade_level=payload.grade_level, question_type=kind,
                    learning_profile=payload.learning_profile, paper_plan=payload.generation_plan,
                    reference_groups=related, assessment_materials=section_materials, revision=revision, debug=log,
                )
            except GeneratorOutputError as exc:
                event("generator.section.failed", level=logging.ERROR, error_type=type(exc).__name__, detail=str(exc))
                return None, f"Chưa sinh được phần {label}. {exc}"
            except httpx.TimeoutException:
                return None, f"Hết thời gian chờ sinh phần {label}."
            except httpx.HTTPStatusError as exc:
                detail = model_error_detail(exc.response)
                return None, f"Model trả HTTP {exc.response.status_code} khi sinh phần {label}. {detail}".strip()
            except httpx.RequestError:
                return None, f"Không kết nối được model để sinh phần {label}."
            logger.info("Generator dạng=%s câu=%s LLM=%.1fs", kind, len(exercises), log.get("latency_seconds", 0))
            return {
                "question_type": kind, "exercises": exercises,
                "reference_count": sum(len(group["reference_excerpts"]) for group in related),
                "usage": log.get("usage"), "latency_seconds": log.get("latency_seconds"),
            }, None
        outputs = await bounded_map(types, generate, settings.generator_concurrency, label="generator.sections")
    warnings.extend(warning for _, warning in outputs if warning)
    sections = [section for section, _ in outputs if section is not None]
    counts = {kind: next((len(section["exercises"]) for section in sections if section["question_type"] == kind), 0)
              for kind in QUESTION_TYPES}
    return {"sections": sections, "warnings": warnings, "requested_counts": requested_counts,
            "counts": counts, "complete": counts == requested_counts,
            "retrieval_seconds": retrieval_seconds, "latency_seconds": round(time.monotonic() - started, 3)}

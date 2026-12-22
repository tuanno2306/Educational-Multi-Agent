import asyncio
import logging
import time
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as PostgresError
from psycopg_pool import PoolTimeout

from app.agents.exercise_generator import GeneratorOutputError, GeneratorRequest, generate_section
from app.agents.batches import bounded_map
from app.agents.gemini import model_error_detail
from app.agents.practice import QUESTION_TYPES, QUESTION_TYPE_LABELS
from app.observability import bind_log_context, event, log_step
from app.config import get_settings
from app.routers.vectors import retrieve_reference_exams_batch


router = APIRouter(prefix="/api/generator", tags=["generator"])
logger = logging.getLogger("eduagent")
REFERENCE_TOP_K = 10


@router.post("/run")
async def run_generator(payload: GeneratorRequest, request: Request):
    if not payload.groups or not any(payload.practice_config.model_dump().values()):
        return {"sections": [], "warnings": [], "complete": True}
    if len({target.group_id for target in payload.groups}) != len(payload.groups):
        raise HTTPException(400, "Mã nhóm bài luyện bị trùng.")
    settings = get_settings()
    if not settings.gemini_api_key:
        raise HTTPException(503, "Chưa cấu hình GEMINI_API_KEY")
    task = asyncio.create_task(_generate_practice(payload, settings))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.5)
            if not task.done() and await request.is_disconnected():
                raise HTTPException(499, "Đã hủy sinh bài tập")
        return await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _generate_practice(payload, settings):
    context = {key: value for key, value in {"run_id": payload.assessment_run_id, "profile_id": payload.student_profile_id}.items() if value}
    with bind_log_context(generation_id=uuid4().hex[:12], **context), log_step("generator.total") as metrics:
        event("generator.config", groups=len(payload.groups), grade=payload.grade_level,
              requested_counts=payload.practice_config.model_dump(), concurrency=settings.generator_concurrency)
        result = await _generate_practice_impl(payload, settings)
        metrics.update(counts=result["counts"], complete=result["complete"], warnings=len(result["warnings"]),
                       retrieval_seconds=result["retrieval_seconds"])
        metrics["status"] = "ok" if result["complete"] and not result["warnings"] else "partial_error"
        return result


async def _generate_practice_impl(payload, settings):
    started = time.monotonic()
    warnings = []
    # Read the document list once, batch all queries, preserve each group's results.
    # RAG batching is independent of the LLM concurrency setting.
    try:
        batches = await asyncio.to_thread(
            retrieve_reference_exams_batch, [target.query for target in payload.groups],
            grade_level=payload.grade_level, top_k=REFERENCE_TOP_K,
        )
    except (HTTPException, PostgresError, PoolTimeout, RuntimeError, ValueError):
        ids = ", ".join(target.group_id for target in payload.groups)
        logger.warning("Generator không truy xuất được batch kho đề cho các nhóm %s", ids)
        batches = [[] for _ in payload.groups]
        warnings.append(f"Không truy xuất được Kho đề tham khảo cho các nhóm {ids}.")
    references = [{**target.model_dump(), "reference_excerpts": [hit["text"] for hit in hits]}
                  for target, hits in zip(payload.groups, batches, strict=True)]
    retrieval_seconds = round(time.monotonic() - started, 3)
    event("generator.rag.output", groups=[{"group_id": item["group_id"], "source_question_ids": item["source_question_ids"], "nodes": len(item["reference_excerpts"])} for item in references], seconds=retrieval_seconds)
    types = [kind for kind in QUESTION_TYPES if getattr(payload.practice_config, kind) > 0]
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30, read=600, write=60, pool=30)) as client:
        async def generate(kind):
            with bind_log_context(question_type=kind):
                return await generate_one(kind)

        async def generate_one(kind):
            label = QUESTION_TYPE_LABELS[kind]
            slots = getattr(payload.generation_plan, kind)
            ids = {qid for slot in slots for qid in slot.target_question_ids}
            related = [group for group in references if ids.intersection(group["source_question_ids"])]
            event("generator.section.input", requested_count=len(slots), source_questions=sorted(ids), reference_groups=len(related), nodes=sum(len(group["reference_excerpts"]) for group in related))
            log = {}
            try:
                exercises = await generate_section(
                    client, settings, grade_level=payload.grade_level, question_type=kind,
                    learning_profile=payload.learning_profile, paper_plan=payload.generation_plan,
                    reference_groups=related, debug=log,
                )
            except GeneratorOutputError as exc:
                event("generator.section.failed", level=logging.ERROR, error_type=type(exc).__name__, detail=str(exc))
                return None, f"Chưa sinh được phần {label}. {exc}"
            except httpx.TimeoutException:
                return None, f"Hết thời gian chờ sinh phần {label}."
            except httpx.HTTPStatusError as exc:
                detail = model_error_detail(exc.response)
                return None, f"Gemini trả HTTP {exc.response.status_code} khi sinh phần {label}. {detail}".strip()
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
    return {"sections": sections, "warnings": warnings, "requested_counts": payload.practice_config.model_dump(),
            "counts": counts, "complete": counts == payload.practice_config.model_dump(),
            "retrieval_seconds": retrieval_seconds, "latency_seconds": round(time.monotonic() - started, 3)}

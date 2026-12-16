import asyncio
import logging

import httpx
from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as PostgresError
from psycopg_pool import PoolTimeout

from app.agents.exercise_generator import GeneratorOutputError, GeneratorRequest, generate_group
from app.agents.gemini import gemini_error_detail
from app.config import get_settings
from app.routers.vectors import retrieve_reference_exams


router = APIRouter(prefix="/api/generator", tags=["generator"])
logger = logging.getLogger("uvicorn.error")
REFERENCE_TOP_K = 10


@router.post("/run")
async def run_generator(payload: GeneratorRequest, request: Request):
    targets = payload.groups
    if not targets:
        return {"groups": [], "warnings": []}
    if len({target.group_id for target in targets}) != len(targets):
        raise HTTPException(400, "Mã nhóm bài luyện bị trùng.")

    settings = get_settings()
    if not settings.gemini_api_key:
        raise HTTPException(503, "Chưa cấu hình GEMINI_API_KEY")

    task = asyncio.create_task(_generate_practice(targets, payload.grade_level, settings))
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


async def _generate_practice(targets, grade_level, settings):
    groups, warnings = [], []
    retrieval_failures = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30, read=600, write=60, pool=30)) as client:
        for target in targets:
            group_id = target.group_id
            excerpts = []
            try:
                hits = await asyncio.to_thread(
                    retrieve_reference_exams, target.query, grade_level=grade_level, top_k=REFERENCE_TOP_K,
                )
                excerpts = [hit["text"] for hit in hits]
            except (HTTPException, PostgresError, PoolTimeout, RuntimeError) as exc:
                logger.warning("Generator không truy xuất được kho đề: %s", type(exc).__name__)
                retrieval_failures.append(group_id)
            try:
                result = await generate_group(
                    client, settings, grade_level=grade_level, query=target.query,
                    recommend_type=target.recommend_type,
                    reference_excerpts=excerpts,
                )
            except GeneratorOutputError as exc:
                warnings.append(f"Chưa sinh được bài cho nhóm {group_id}. {exc}")
                continue
            except httpx.TimeoutException:
                warnings.append(f"Hết thời gian chờ sinh bài cho nhóm {group_id}.")
                continue
            except httpx.HTTPStatusError as exc:
                detail = gemini_error_detail(exc.response)
                message = f"Gemini trả HTTP {exc.response.status_code} khi sinh bài cho nhóm {group_id}."
                warnings.append(f"{message} {detail}" if detail else message)
                continue
            except httpx.RequestError:
                warnings.append(f"Không kết nối được model để sinh bài cho nhóm {group_id}.")
                continue
            groups.append({
                **result.model_dump(), "group_id": group_id,
                "source_question_ids": target.source_question_ids,
                "recommendation": target.recommendation,
                "reference_count": len(excerpts),
            })
    if retrieval_failures:
        warnings.append(f"Không truy xuất được Kho đề tham khảo cho nhóm {', '.join(retrieval_failures)}.")
    return {"groups": groups, "warnings": warnings}

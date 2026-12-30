import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import Error as PostgresError
from psycopg_pool import PoolTimeout
from pydantic import Field

from app import practice_reviews
from app.access import require_profile
from app.ai_usage import track_ai
from app.agents.exercise_evaluator import EvaluationOutputError, evaluate_paper, propose_revision
from app.agents.exercise_generator import GeneratorRequest, NonEmptyText
from app.agents.practice import PracticeModel
from app.auth import User, require_staff
from app.config import configured_ai_key, get_settings
from app.db import get_conn
from app.practice_reviews import merge_revision, new_version, public_review, revision_sections
from app.processing_timings import collect_timings
from app.routers import generator as generator_router
from app.routers.generator import _generate_practice, generate_paper, read_assessment_materials, run_until_disconnect


router = APIRouter(prefix="/api/practice-reviews", tags=["practice-reviews"])
logger = logging.getLogger("eduagent")
active_reviews: set[UUID] = set()
_edit_seq = 0
_STORAGE_ERRORS = (OSError, PostgresError, PoolTimeout)


class RevisionRequest(PracticeModel):
    instruction: NonEmptyText = Field(max_length=4000)


class RevisionConfirmation(PracticeModel):
    proposal_id: NonEmptyText


def _load(review_id: UUID):
    try:
        return practice_reviews.load_review(review_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Không tìm thấy phiên duyệt đề.") from exc
    except (*_STORAGE_ERRORS, ValueError) as exc:
        logger.error("Không đọc được phiên duyệt %s: %s", review_id, type(exc).__name__)
        raise HTTPException(500, "Không đọc được phiên duyệt đề.") from exc


def _check_review_access(review: dict, user: User) -> None:
    raw_profile_id = (review.get("generator_input") or {}).get("student_profile_id")
    try:
        profile_id = UUID(str(raw_profile_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(404, "Không tìm thấy phiên duyệt đề.") from exc
    try:
        with get_conn() as conn, conn.cursor() as cur:
            require_profile(cur, user, profile_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "Không tìm thấy phiên duyệt đề.") from exc
        raise
    except _STORAGE_ERRORS as exc:
        logger.error("Không kiểm tra được quyền phiên duyệt %s: %s", review.get("review_id"), type(exc).__name__)
        raise HTTPException(500, "Không đọc được phiên duyệt đề.") from exc


def _load_authorized(review_id: UUID, user: User) -> dict:
    review = _load(review_id)
    _check_review_access(review, user)
    return review


def _commit(review):
    try:
        practice_reviews.save_review(review)
    except _STORAGE_ERRORS as exc:
        logger.error("Không lưu được phiên duyệt %s: %s", review["review_id"], type(exc).__name__)
        raise HTTPException(500, "Không lưu được thay đổi của phiên duyệt đề.") from exc
    return public_review(review)


@asynccontextmanager
async def _edit(review_id: UUID, version_id: UUID, user: User):
    global _edit_seq
    seq = _edit_seq
    review = await asyncio.to_thread(_load_authorized, review_id, user)
    if review_id in active_reviews:
        raise HTTPException(409, "Phiên duyệt này đang xử lý một thao tác khác.")
    active_reviews.add(review_id)
    try:
        if _edit_seq != seq:
            review = await asyncio.to_thread(_load_authorized, review_id, user)
        version = review["versions"][-1]
        if version["version_id"] != version_id.hex:
            raise HTTPException(409, "Bản đề hiện hành đã thay đổi. Hãy tải lại phiên duyệt.")
        yield review, version
    finally:
        _edit_seq += 1
        active_reviews.remove(review_id)


def _require_open(review):
    if review["approved_version_id"]:
        raise HTTPException(409, "Đề đã được duyệt.")


async def _run_evaluator(request, operation, **inputs):
    settings = get_settings()
    if not configured_ai_key(settings):
        raise HTTPException(503, "Chưa cấu hình API key cho nhà cung cấp AI")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30, read=600, write=60, pool=30)) as client:
            return await run_until_disconnect(
                request, operation(client, settings, **inputs), "Đã hủy xử lý đề luyện.",
            )
    except EvaluationOutputError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("Evaluator không nhận được kết quả từ model: %s", type(exc).__name__)
        raise HTTPException(502, "Không nhận được kết quả từ model. Hãy thử lại.") from exc


@router.post("")
async def create_review(
    payload: GeneratorRequest,
    request: Request,
    user: User = Depends(require_staff),
):
    await asyncio.to_thread(generator_router.ensure_profile_access, payload, user)
    with track_ai(user.id, "generation"), collect_timings("generator"):
        materials, warning = await read_assessment_materials(payload)
        paper = await generate_paper(payload, request, assessment_materials=materials)
        if warning:
            paper["warnings"].insert(0, warning)
        if not paper["complete"] or not paper["sections"]:
            return {"paper": paper, "review": None}
        try:
            review = await asyncio.to_thread(
                practice_reviews.start_review, payload, paper, materials, created_by=str(user.id)
            )
        except _STORAGE_ERRORS as exc:
            logger.error("Không tạo được phiên duyệt đề: %s", type(exc).__name__)
            paper["warnings"].append("Không lưu được phiên duyệt đề. Hãy thử sinh đề lại để tiếp tục duyệt.")
            return {"paper": paper, "review": None}
        return {"paper": paper, "review": public_review(review)}


@router.get("/{review_id}")
async def get_review(review_id: UUID, user: User = Depends(require_staff)):
    review = await asyncio.to_thread(_load_authorized, review_id, user)
    return public_review(review)


@router.post("/{review_id}/versions/{version_id}/evaluate")
async def evaluate_version(
    review_id: UUID,
    version_id: UUID,
    request: Request,
    user: User = Depends(require_staff),
):
    with track_ai(user.id, "evaluation"), collect_timings("evaluator") as timings:
        async with _edit(review_id, version_id, user) as (review, version):
            if version["evaluation"] is not None:
                return public_review(review)
            _require_open(review)
            original = GeneratorRequest.model_validate(review["generator_input"])
            previous_version = review["versions"][-2] if len(review["versions"]) > 1 and version.get("revision") else None
            targets = [item["exercise_id"] for item in (version.get("revision") or {}).get("targets", [])]
            report = await _run_evaluator(
                request, evaluate_paper, version_id=version["version_id"], sections=version["paper"]["sections"],
                plan=original.generation_plan, learning_profile=original.learning_profile, materials=review["materials"],
                previous_version=previous_version, revision_targets=targets,
            )
            version["evaluation"] = report.model_dump()
            version["evaluation_timings"] = timings.report()
            return await asyncio.to_thread(_commit, review)


@router.post("/{review_id}/versions/{version_id}/proposal")
async def propose_version_revision(
    review_id: UUID,
    version_id: UUID,
    payload: RevisionRequest,
    request: Request,
    user: User = Depends(require_staff),
):
    with track_ai(user.id, "evaluation"), collect_timings("revision_scope") as timings:
        async with _edit(review_id, version_id, user) as (review, version):
            _require_open(review)
            if version["evaluation"] is None:
                raise HTTPException(409, "Hãy đánh giá bản đề trước khi yêu cầu sửa.")
            exercises = [
                {**exercise, "number": number}
                for number, exercise in enumerate(
                    (exercise for section in version["paper"]["sections"] for exercise in section["exercises"]), start=1,
                )
            ]
            proposal = await _run_evaluator(
                request, propose_revision, exercises=exercises, evaluation=version["evaluation"], instruction=payload.instruction,
            )
            review["pending_proposal"] = {
                "proposal_id": uuid4().hex, "version_id": version["version_id"],
                "instruction": payload.instruction, **proposal.model_dump(),
                "processing_timings": timings.report(),
            }
            return await asyncio.to_thread(_commit, review)


@router.post("/{review_id}/versions/{version_id}/revise")
async def revise_version(
    review_id: UUID,
    version_id: UUID,
    payload: RevisionConfirmation,
    request: Request,
    user: User = Depends(require_staff),
):
    with track_ai(user.id, "generation"):
        async with _edit(review_id, version_id, user) as (review, version):
            _require_open(review)
            proposal = review["pending_proposal"]
            if (not proposal or proposal["proposal_id"] != payload.proposal_id
                    or proposal["version_id"] != version["version_id"] or not proposal["targets"]):
                raise HTTPException(409, "Đề xuất không còn hợp lệ. Hãy chọn lại phạm vi sửa.")
            settings = get_settings()
            if not configured_ai_key(settings):
                raise HTTPException(503, "Chưa cấu hình API key cho nhà cung cấp AI")
            revisions = revision_sections(version, proposal)
            original = GeneratorRequest.model_validate(review["generator_input"])
            generated = await run_until_disconnect(
                request, _generate_practice(original, settings, revisions=revisions, assessment_materials=review["materials"]),
                "Đã hủy sửa đề luyện.",
            )
            if not generated["complete"]:
                detail = " ".join(generated["warnings"])
                raise HTTPException(502, f"Chưa sinh đủ các câu cần sửa. {detail}".strip())
            try:
                paper = merge_revision(version["paper"], generated, revisions)
            except (KeyError, ValueError) as exc:
                logger.warning("Không ghép được đề sửa %s: %s", review_id, type(exc).__name__)
                raise HTTPException(502, "Bản sửa không khớp với số câu đã xác nhận.") from exc
            review["versions"].append(new_version(paper, revision=proposal))
            review["pending_proposal"] = None
            return await asyncio.to_thread(_commit, review)


@router.post("/{review_id}/versions/{version_id}/approve")
async def approve_version(
    review_id: UUID,
    version_id: UUID,
    user: User = Depends(require_staff),
):
    async with _edit(review_id, version_id, user) as (review, version):
        if review["approved_version_id"] == version["version_id"]:
            return public_review(review)
        _require_open(review)
        if version["evaluation"] is None:
            raise HTTPException(409, "Hãy đánh giá bản đề trước khi duyệt.")
        review["approved_version_id"] = version["version_id"]
        review["approved_at"] = datetime.now(timezone.utc).isoformat()
        review["pending_proposal"] = None
        return await asyncio.to_thread(_commit, review)

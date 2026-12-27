import asyncio
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from app.agents.exercise_evaluator import EvaluationOutputError, evaluate_paper, propose_revision
from app.agents.exercise_generator import GeneratorRequest, NonEmptyText
from app.agents.practice import PracticeModel
from app.auth import User, require_staff
from app.config import get_settings
from app.processing_timings import collect_timings
from app.practice_reviews import (
    load_review, merge_revision, new_version, public_review, revision_sections, save_review, start_review,
)
from app.routers import generator as generator_router
from app.routers.generator import _generate_practice, generate_paper, read_assessment_materials, run_until_disconnect


router = APIRouter(prefix="/api/practice-reviews", tags=["practice-reviews"])
logger = logging.getLogger("eduagent")
active_reviews: set[UUID] = set()


class RevisionRequest(PracticeModel):
    instruction: NonEmptyText = Field(max_length=4000)


class RevisionConfirmation(PracticeModel):
    proposal_id: NonEmptyText


def _load(review_id):
    try:
        return load_review(review_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Không tìm thấy phiên duyệt đề.") from exc
    except (OSError, ValueError) as exc:
        logger.error("Không đọc được phiên duyệt %s: %s", review_id, type(exc).__name__)
        raise HTTPException(500, "Không đọc được phiên duyệt đề.") from exc


def _commit(review):
    try:
        save_review(review)
    except OSError as exc:
        logger.error("Không lưu được phiên duyệt %s: %s", review["review_id"], type(exc).__name__)
        raise HTTPException(500, "Không lưu được thay đổi của phiên duyệt đề.") from exc
    return public_review(review)


@contextmanager
def _edit(review_id, version_id):
    if review_id in active_reviews:
        raise HTTPException(409, "Phiên duyệt này đang xử lý một thao tác khác.")
    active_reviews.add(review_id)
    try:
        review = _load(review_id)
        version = review["versions"][-1]
        if version["version_id"] != version_id.hex:
            raise HTTPException(409, "Bản đề hiện hành đã thay đổi. Hãy tải lại phiên duyệt.")
        yield review, version
    finally:
        active_reviews.remove(review_id)


def _require_open(review):
    if review["approved_version_id"]:
        raise HTTPException(409, "Đề đã được duyệt.")


async def _run_evaluator(request, operation, **inputs):
    settings = get_settings()
    if not settings.gemini_api_key:
        raise HTTPException(503, "Chưa cấu hình GEMINI_API_KEY")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30, read=600, write=60, pool=30)) as client:
            return await run_until_disconnect(
                request, operation(client, settings, **inputs), "Đã hủy xử lý đề luyện.",
            )
    except EvaluationOutputError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        logger.warning("Evaluator không nhận được kết quả từ Gemini: %s", type(exc).__name__)
        raise HTTPException(502, "Không nhận được kết quả từ Gemini. Hãy thử lại.") from exc


@router.post("")
async def create_review(
    payload: GeneratorRequest,
    request: Request,
    user: User = Depends(require_staff),
):
    await asyncio.to_thread(generator_router.ensure_profile_access, payload, user)
    with collect_timings("generator"):
        materials, warning = await read_assessment_materials(payload)
        paper = await generate_paper(payload, request, assessment_materials=materials)
        if warning:
            paper["warnings"].insert(0, warning)
        if not paper["complete"] or not paper["sections"]:
            return {"paper": paper, "review": None}
        try:
            review = start_review(payload, paper, materials)
        except OSError as exc:
            logger.error("Không tạo được phiên duyệt đề: %s", type(exc).__name__)
            paper["warnings"].append("Không lưu được phiên duyệt đề. Hãy thử sinh đề lại để tiếp tục duyệt.")
            return {"paper": paper, "review": None}
        return {"paper": paper, "review": public_review(review)}


@router.get("/{review_id}")
async def get_review(review_id: UUID):
    return public_review(_load(review_id))


@router.post("/{review_id}/versions/{version_id}/evaluate")
async def evaluate_version(review_id: UUID, version_id: UUID, request: Request):
    with collect_timings("evaluator") as timings, _edit(review_id, version_id) as (review, version):
        if version["evaluation"] is not None:
            return public_review(review)
        _require_open(review)
        original = GeneratorRequest.model_validate(review["generator_input"])
        report = await _run_evaluator(
            request, evaluate_paper, version_id=version["version_id"], sections=version["paper"]["sections"],
            plan=original.generation_plan, learning_profile=original.learning_profile, materials=review["materials"],
        )
        version["evaluation"] = report.model_dump()
        version["evaluation_timings"] = timings.report()
        return _commit(review)


@router.post("/{review_id}/versions/{version_id}/proposal")
async def propose_version_revision(review_id: UUID, version_id: UUID, payload: RevisionRequest, request: Request):
    with collect_timings("revision_scope") as timings, _edit(review_id, version_id) as (review, version):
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
        return _commit(review)


@router.post("/{review_id}/versions/{version_id}/revise")
async def revise_version(review_id: UUID, version_id: UUID, payload: RevisionConfirmation, request: Request):
    with _edit(review_id, version_id) as (review, version):
        _require_open(review)
        proposal = review["pending_proposal"]
        if (not proposal or proposal["proposal_id"] != payload.proposal_id
                or proposal["version_id"] != version["version_id"] or not proposal["targets"]):
            raise HTTPException(409, "Đề xuất không còn hợp lệ. Hãy chọn lại phạm vi sửa.")
        settings = get_settings()
        if not settings.gemini_api_key:
            raise HTTPException(503, "Chưa cấu hình GEMINI_API_KEY")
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
        return _commit(review)


@router.post("/{review_id}/versions/{version_id}/approve")
async def approve_version(review_id: UUID, version_id: UUID):
    with _edit(review_id, version_id) as (review, version):
        if review["approved_version_id"] == version["version_id"]:
            return public_review(review)
        _require_open(review)
        if version["evaluation"] is None:
            raise HTTPException(409, "Hãy đánh giá bản đề trước khi duyệt.")
        review["approved_version_id"] = version["version_id"]
        review["approved_at"] = datetime.now(timezone.utc).isoformat()
        review["pending_proposal"] = None
        return _commit(review)

import copy
import logging
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from app import grading_worker
from app.access import require_assignment, require_classroom, require_profile, require_submission
from app.auth import User, require_staff
from app.db import get_conn
from app.papers import option_fields, paper_questions, text_field
from app.school_year import VN_TZ
from app.storage import storage_service
from app.submission_grading import result_questions, suggest_score

router = APIRouter(prefix="/api/assignments", tags=["assignments"])
logger = logging.getLogger("eduagent")

_STRIPPED_PAPER_KEYS = frozenset(
    {"processing_timings", "warnings", "retrieval_seconds", "latency_seconds"}
)
_REVOCABLE_STATUSES = frozenset({"assigned", "in_progress"})


class AssignPracticeRequest(BaseModel):
    review_id: UUID
    title: str | None = None
    instructions: str | None = None
    due_at: datetime | None = None


class QuestionReview(BaseModel):
    exercise_id: str
    correctness: Literal["correct", "partially_correct", "incorrect"]
    feedback: str | None = Field(default=None, max_length=2000)


class SubmissionReview(BaseModel):
    questions: list[QuestionReview] = Field(default_factory=list, max_length=100)
    score: float | None = Field(default=None, ge=0, le=10, allow_inf_nan=False)
    teacher_comment: str | None = Field(default=None, max_length=2000)


UNKNOWN_RESULT = "Còn câu chưa rõ kết quả. Hãy quyết định đúng hay sai trước khi công bố."
MISSING_SCORE = "Bài chưa có điểm. Hãy nhập điểm trước khi công bố."


def _clean_title(raw: str | None) -> str:
    if raw is None:
        today_vn = datetime.now(VN_TZ).date()
        return f"Đề luyện ngày {today_vn.strftime('%d/%m/%Y')}"
    if "\x00" in raw:
        raise HTTPException(400, "Tiêu đề chứa ký tự không hợp lệ.")
    cleaned = raw.strip()
    if not (1 <= len(cleaned) <= 200):
        raise HTTPException(400, "Tiêu đề phải có từ 1 đến 200 ký tự.")
    return cleaned


def _clean_instructions(raw: str | None) -> str | None:
    if raw is None:
        return None
    if "\x00" in raw:
        raise HTTPException(400, "Hướng dẫn chứa ký tự không hợp lệ.")
    cleaned = raw.strip()
    if len(cleaned) > 2000:
        raise HTTPException(400, "Hướng dẫn tối đa 2000 ký tự.")
    return cleaned or None


def _validate_due_at(due_at: datetime | None) -> datetime | None:
    if due_at is None:
        return None
    if due_at.tzinfo is None or due_at.utcoffset() is None:
        raise HTTPException(400, "Hạn nộp phải có múi giờ.")
    if due_at <= datetime.now(timezone.utc):
        raise HTTPException(400, "Hạn nộp phải ở thời điểm trong tương lai.")
    return due_at


def _snapshot_paper(paper: dict[str, Any]) -> dict[str, Any]:
    return {
        key: copy.deepcopy(value)
        for key, value in paper.items()
        if key not in _STRIPPED_PAPER_KEYS
    }


def _find_approved_version(review_data: Any) -> tuple[str, dict[str, Any]]:
    if not isinstance(review_data, dict):
        raise HTTPException(409, "Hãy duyệt đề trước khi giao.")
    approved_version_id = review_data.get("approved_version_id")
    if not isinstance(approved_version_id, str) or not approved_version_id.strip():
        raise HTTPException(409, "Hãy duyệt đề trước khi giao.")
    versions = review_data.get("versions")
    if isinstance(versions, list):
        for item in versions:
            if isinstance(item, dict) and item.get("version_id") == approved_version_id:
                paper = item.get("paper")
                if isinstance(paper, dict):
                    return approved_version_id, paper
                break
    raise HTTPException(409, "Không tìm thấy phiên bản đề đã duyệt.")


def _serialize_submission(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "student_id": row["student_id"],
        "full_name": row["full_name"],
        "status": row["status"],
        "mode": row["mode"],
        "submitted_at": row["submitted_at"],
        "is_late": bool(row["is_late"]),
        "has_file": bool(row["has_file"]),
        "score": float(row["score"]) if row["score"] is not None else None,
    }


def _serialize_assignment_detail(
    assignment: dict[str, Any],
    submissions: list[dict[str, Any]],
) -> dict[str, Any]:
    answer_key_key = assignment.get("answer_key_key")
    return {
        "id": assignment["id"],
        "classroom_id": assignment["classroom_id"],
        "classroom_name": assignment["classroom_name"],
        "kind": assignment["kind"],
        "title": assignment["title"],
        "instructions": assignment["instructions"],
        "due_at": assignment["due_at"],
        "review_id": assignment["review_id"],
        "version_id": assignment["version_id"],
        "paper": assignment["paper"],
        "has_answer_key": bool(answer_key_key and str(answer_key_key).strip()),
        "created_at": assignment["created_at"],
        "submissions": [_serialize_submission(row) for row in submissions],
    }


@router.post("/practice", status_code=201)
def assign_practice(
    payload: AssignPracticeRequest,
    user: User = Depends(require_staff),
):
    title = _clean_title(payload.title)
    instructions = _clean_instructions(payload.instructions)
    due_at = _validate_due_at(payload.due_at)

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, profile_id, data
            FROM public.practice_reviews
            WHERE id = %s
            FOR SHARE
            """,
            (payload.review_id,),
        )
        review_row = cur.fetchone()
        if review_row is None:
            raise HTTPException(404, "Không tìm thấy phiên duyệt đề.")

        try:
            profile = require_profile(cur, user, review_row["profile_id"])
        except HTTPException as exc:
            if exc.status_code == 404:
                raise HTTPException(404, "Không tìm thấy phiên duyệt đề.") from exc
            raise

        cur.execute(
            """
            SELECT s.id, s.classroom_id, s.is_active, s.full_name, c.name AS classroom_name
            FROM public.students s
            LEFT JOIN public.classrooms c ON c.id = s.classroom_id
            WHERE s.id = %s
            FOR SHARE OF s
            """,
            (profile["student_id"],),
        )
        student = cur.fetchone()
        if student is None:
            raise HTTPException(404, "Không tìm thấy phiên duyệt đề.")
        if not student["is_active"]:
            raise HTTPException(409, "Học sinh này đã nghỉ, không thể giao bài.")
        if student["classroom_id"] is None:
            raise HTTPException(409, "Học sinh chưa thuộc lớp học nào, không thể giao bài.")

        version_id, approved_paper = _find_approved_version(review_row["data"])
        paper_snapshot = _snapshot_paper(approved_paper)

        try:
            cur.execute(
                """
                INSERT INTO public.assignments
                  (classroom_id, created_by, kind, title, instructions, due_at,
                   review_id, version_id, paper)
                VALUES (%s, %s, 'practice', %s, %s, %s, %s, %s, %s::jsonb)
                RETURNING id, classroom_id, created_by, kind, title, instructions,
                          due_at, review_id, version_id, paper, answer_key_key, created_at
                """,
                (
                    student["classroom_id"],
                    user.id,
                    title,
                    instructions,
                    due_at,
                    payload.review_id,
                    version_id,
                    Jsonb(paper_snapshot),
                ),
            )
            assignment = cur.fetchone()
            assignment["classroom_name"] = student["classroom_name"]

            cur.execute(
                """
                INSERT INTO public.submissions (assignment_id, student_id)
                VALUES (%s, %s)
                RETURNING id, student_id, status, mode, submitted_at, score
                """,
                (assignment["id"], student["id"]),
            )
            submission = cur.fetchone()
            conn.commit()
        except psycopg.errors.UniqueViolation as exc:
            conn.rollback()
            if getattr(exc.diag, "constraint_name", None) == "uq_assignments_practice_review_version":
                raise HTTPException(409, "Đề này đã được giao.") from exc
            raise

    submission_row = {
        **submission,
        "full_name": student["full_name"],
        "is_late": False,
        "has_file": False,
    }
    return _serialize_assignment_detail(assignment, [submission_row])


@router.get("")
def list_assignments(
    classroom_id: UUID | None = None,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        conditions: list[str] = []
        params: list[Any] = []

        if classroom_id is not None:
            require_classroom(cur, user, classroom_id)
            conditions.append("a.classroom_id = %s")
            params.append(classroom_id)
        elif user.role == "teacher":
            conditions.append("c.teacher_id = %s")
            params.append(user.id)
        elif user.role != "admin":
            return {"items": []}

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        cur.execute(
            f"""
            SELECT a.id,
                   a.title,
                   a.kind,
                   a.classroom_id,
                   c.name AS classroom_name,
                   a.due_at,
                   a.created_at,
                   COUNT(sub.id)::int AS total_submissions,
                   jsonb_build_object(
                     'assigned', COUNT(*) FILTER (WHERE sub.status = 'assigned')::int,
                     'in_progress', COUNT(*) FILTER (WHERE sub.status = 'in_progress')::int,
                     'submitted', COUNT(*) FILTER (WHERE sub.status = 'submitted')::int,
                     'grading', COUNT(*) FILTER (WHERE sub.status = 'grading')::int,
                     'graded', COUNT(*) FILTER (WHERE sub.status = 'graded')::int,
                     'published', COUNT(*) FILTER (WHERE sub.status = 'published')::int,
                     'failed', COUNT(*) FILTER (WHERE sub.status = 'failed')::int
                   ) AS status_counts,
                   CASE WHEN a.kind = 'practice' AND COUNT(sub.id) = 1
                        THEN MAX(st.full_name)
                        ELSE NULL
                   END AS student_name
            FROM public.assignments a
            JOIN public.classrooms c ON c.id = a.classroom_id
            LEFT JOIN public.submissions sub ON sub.assignment_id = a.id
            LEFT JOIN public.students st ON st.id = sub.student_id
            {where_sql}
            GROUP BY a.id, c.name
            ORDER BY a.created_at DESC, a.id DESC
            LIMIT 200
            """,
            params,
        )
        return {"items": cur.fetchall()}


@router.get("/{assignment_id}")
def get_assignment(
    assignment_id: UUID,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        assignment = require_assignment(cur, user, assignment_id)
        cur.execute(
            """
            SELECT sub.id,
                   sub.student_id,
                   st.full_name,
                   sub.status,
                   sub.mode,
                   sub.submitted_at,
                   (a.due_at IS NOT NULL AND sub.submitted_at IS NOT NULL AND sub.submitted_at > a.due_at) AS is_late,
                   (sub.file_key IS NOT NULL AND btrim(sub.file_key) <> '') AS has_file,
                   sub.score
            FROM public.submissions sub
            JOIN public.students st ON st.id = sub.student_id
            JOIN public.assignments a ON a.id = sub.assignment_id
            WHERE sub.assignment_id = %s
            ORDER BY st.full_name ASC, sub.id ASC
            """,
            (assignment_id,),
        )
        submissions = cur.fetchall()
    return _serialize_assignment_detail(assignment, submissions)


@router.delete("/{assignment_id}", status_code=204)
def delete_assignment(
    assignment_id: UUID,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        require_assignment(cur, user, assignment_id)
        cur.execute(
            """
            SELECT id, status, file_key
            FROM public.submissions
            WHERE assignment_id = %s
            ORDER BY id
            FOR UPDATE
            """,
            (assignment_id,),
        )
        submissions = cur.fetchall()
        if any(row["status"] not in _REVOCABLE_STATUSES for row in submissions):
            conn.rollback()
            raise HTTPException(
                409,
                "Đã có học sinh nộp bài nên không thể thu hồi.",
            )

        file_keys = list(dict.fromkeys(
            str(row["file_key"]).strip()
            for row in submissions
            if row.get("file_key") and str(row["file_key"]).strip()
        ))
        cur.execute(
            "DELETE FROM public.assignments WHERE id = %s RETURNING id",
            (assignment_id,),
        )
        if cur.fetchone() is None:
            conn.rollback()
            raise HTTPException(404, "Không tìm thấy bài giao.")
        conn.commit()
    if file_keys:
        try:
            storage_service.delete_objects(file_keys)
        except Exception:
            logger.warning(
                "Không thể xóa tệp bài nộp sau khi xóa bài giao %s",
                assignment_id,
                exc_info=True,
            )
    return Response(status_code=204)


def _publish_blocker(result: Any, score: Any) -> str | None:
    if any(row.get("correctness") == "unknown" for row in result_questions(result)):
        return UNKNOWN_RESULT
    return MISSING_SCORE if score is None else None


def _score(value: Any) -> float | None:
    return float(value) if value is not None else None


def _serialize_review(row: dict[str, Any]) -> dict[str, Any]:
    answers = row["answers"] if isinstance(row["answers"], dict) else {}
    results = {item.get("exercise_id"): item for item in result_questions(row["result"])}
    questions = []
    for exercise_id, number, question_type, exercise in paper_questions(row["paper"]):
        answer = answers.get(exercise_id)
        questions.append({
            "exercise_id": exercise_id,
            "number": number,
            "question_type": question_type,
            "question": text_field(exercise, "question"),
            "options": option_fields(exercise) if question_type == "multiple_choice" else None,
            "answer": text_field(exercise, "answer"),
            "solution": text_field(exercise, "solution"),
            "student_answer": answer if isinstance(answer, str) else "",
            "result": results.get(exercise_id),
        })
    return {
        **{key: row[key] for key in (
            "id", "assignment_id", "title", "kind", "classroom_id", "classroom_name", "due_at", "student_id",
            "profile_id", "full_name", "status", "mode", "submitted_at", "is_late", "graded_at", "published_at",
            "teacher_comment", "error",
        )},
        "has_file": bool(row.get("file_key") and str(row["file_key"]).strip()),
        "score": _score(row["score"]),
        "suggested_score": _score(suggest_score(row["result"])),
        "questions": questions,
    }


@router.get("/submissions/{submission_id}")
def get_submission(submission_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        return _serialize_review(require_submission(cur, user, submission_id))


@router.get("/submissions/{submission_id}/file")
def get_submission_file(submission_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        row = require_submission(cur, user, submission_id)

    file_key = row.get("file_key")
    if not (file_key and str(file_key).strip()):
        raise HTTPException(404, "Không tìm thấy tệp bài nộp.")

    try:
        data, _ = storage_service.get_object_bytes(file_key)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Không tìm thấy tệp bài nộp.") from exc
    except Exception as exc:
        raise HTTPException(503, "Không thể đọc tệp bài nộp.") from exc

    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.patch("/submissions/{submission_id}")
def review_submission(submission_id: UUID, payload: SubmissionReview, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        row = require_submission(cur, user, submission_id, lock=True)
        if row["status"] == "published":
            raise HTTPException(409, "Bài đã công bố. Hãy gỡ công bố trước khi sửa.")
        if row["status"] != "graded":
            raise HTTPException(409, "Bài chưa chấm xong nên chưa sửa được.")

        questions = [dict(item) for item in result_questions(row["result"])]
        by_id = {item.get("exercise_id"): item for item in questions}
        for change in payload.questions:
            item = by_id.get(change.exercise_id)
            if item is None:
                raise HTTPException(400, "Mã câu hỏi không hợp lệ.")
            feedback = item.get("feedback") if change.feedback is None else _clean_text(change.feedback) or ""
            if change.correctness == item.get("correctness") and feedback == item.get("feedback"):
                continue
            if change.correctness == "correct":
                item["errors"] = []
            item.update(correctness=change.correctness, feedback=feedback, graded_by="teacher")
        result = {**row["result"], "questions": questions}

        # Giữ điểm giáo viên đã nhập khi lần lưu này chỉ sửa nhận xét chung.
        score = row["score"]
        if payload.score is not None:
            score = Decimal(str(payload.score)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        elif payload.questions or "score" in payload.model_fields_set:
            score = suggest_score(result)
        comment = row["teacher_comment"]
        if "teacher_comment" in payload.model_fields_set:
            comment = _clean_text(payload.teacher_comment)
        cur.execute(
            """
            UPDATE public.submissions
            SET result = %s, score = %s, teacher_comment = %s, updated_at = now()
            WHERE id = %s
            """,
            (Jsonb(result), score, comment, submission_id),
        )
        conn.commit()
        return _serialize_review({**row, "result": result, "score": score, "teacher_comment": comment})


def _clean_text(raw: str | None) -> str | None:
    if raw is not None and "\x00" in raw:
        raise HTTPException(400, "Nhận xét chứa ký tự không hợp lệ.")
    return (raw or "").strip() or None


@router.post("/submissions/{submission_id}/publish")
def publish_submission(submission_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        row = require_submission(cur, user, submission_id, lock=True)
        if row["status"] == "published":
            raise HTTPException(409, "Bài này đã công bố rồi.")
        if row["status"] != "graded":
            raise HTTPException(409, "Bài chưa chấm xong nên chưa công bố được.")
        if blocker := _publish_blocker(row["result"], row["score"]):
            raise HTTPException(409, blocker)
        cur.execute(
            """
            UPDATE public.submissions SET status = 'published', published_at = now(), updated_at = now()
            WHERE id = %s
            """,
            (submission_id,),
        )
        updated = require_submission(cur, user, submission_id)
        conn.commit()
        return _serialize_review(updated)


@router.post("/submissions/{submission_id}/unpublish")
def unpublish_submission(submission_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        row = require_submission(cur, user, submission_id, lock=True)
        if row["status"] != "published":
            raise HTTPException(409, "Bài này chưa công bố.")
        cur.execute(
            """
            UPDATE public.submissions SET status = 'graded', published_at = NULL, updated_at = now()
            WHERE id = %s
            """,
            (submission_id,),
        )
        conn.commit()
        return _serialize_review({**row, "status": "graded", "published_at": None})


@router.post("/submissions/{submission_id}/regrade")
def regrade_submission(submission_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        row = require_submission(cur, user, submission_id, lock=True)
        if row["status"] == "published":
            raise HTTPException(409, "Bài đã công bố. Hãy gỡ công bố trước khi chấm lại.")
        if row["status"] not in ("graded", "failed"):
            raise HTTPException(409, "Bài đang chờ chấm hoặc chưa nộp.")
        cur.execute(
            """
            UPDATE public.submissions
            SET status = 'submitted', attempts = 0, result = NULL, score = NULL, error = NULL,
                graded_at = NULL, updated_at = now()
            WHERE id = %s
            """,
            (submission_id,),
        )
        conn.commit()
    grading_worker.wake()
    return _serialize_review(
        {**row, "status": "submitted", "result": None, "score": None, "error": None, "graded_at": None})


_NOT_GRADED_REASONS = {
    "submitted": "Đang chờ chấm.", "grading": "Đang chấm.", "failed": "Chấm bị lỗi. Hãy mở bài để chấm lại.",
}


@router.post("/{assignment_id}/publish")
def publish_assignment(assignment_id: UUID, user: User = Depends(require_staff)):
    """Công bố mọi bài đủ điều kiện; bài đã nộp mà chưa công bố được thì trả kèm lý do."""
    with get_conn() as conn, conn.cursor() as cur:
        require_assignment(cur, user, assignment_id)
        cur.execute(
            """
            SELECT sub.id, st.full_name, sub.status, sub.result, sub.score
            FROM public.submissions sub
            JOIN public.students st ON st.id = sub.student_id
            WHERE sub.assignment_id = %s AND sub.status IN ('submitted', 'grading', 'failed', 'graded')
            ORDER BY st.full_name, sub.id
            FOR UPDATE OF sub
            """,
            (assignment_id,),
        )
        ready, skipped = [], []
        for row in cur.fetchall():
            reason = _NOT_GRADED_REASONS.get(row["status"]) or _publish_blocker(row["result"], row["score"])
            if reason:
                skipped.append({"submission_id": row["id"], "full_name": row["full_name"], "reason": reason})
            else:
                ready.append(row["id"])
        cur.execute(
            """
            UPDATE public.submissions SET status = 'published', published_at = now(), updated_at = now()
            WHERE id = ANY(%s)
            """,
            (ready,),
        )
        conn.commit()
    return {"published": len(ready), "skipped": skipped}

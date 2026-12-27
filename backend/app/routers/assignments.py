import copy
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from app.access import require_assignment, require_classroom, require_profile
from app.auth import User, require_staff
from app.db import get_conn
from app.school_year import VN_TZ

router = APIRouter(prefix="/api/assignments", tags=["assignments"])

_STRIPPED_PAPER_KEYS = frozenset(
    {"processing_timings", "warnings", "retrieval_seconds", "latency_seconds"}
)
_REVOCABLE_STATUSES = frozenset({"assigned", "in_progress"})


class AssignPracticeRequest(BaseModel):
    review_id: UUID
    title: str | None = None
    instructions: str | None = None
    due_at: datetime | None = None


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
            SELECT id, status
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

        cur.execute(
            "DELETE FROM public.assignments WHERE id = %s RETURNING id",
            (assignment_id,),
        )
        if cur.fetchone() is None:
            conn.rollback()
            raise HTTPException(404, "Không tìm thấy bài giao.")
        conn.commit()
    return Response(status_code=204)

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StrictStr

from app.auth import User, require_student
from app.db import get_conn

router = APIRouter(prefix="/api/student", tags=["student"])

_EDITABLE_STATUSES = frozenset({"assigned", "in_progress"})
_MC_CHOICES = frozenset({"A", "B", "C", "D"})
_MAX_ANSWER_LEN = 5000


class StudentAnswersPayload(BaseModel):
    answers: dict[str, StrictStr]


def _student_status(db_status: str) -> str:
    if db_status in ("assigned", "in_progress", "published"):
        return db_status
    return "submitted"


def _extract_student_questions(paper: Any) -> tuple[list[dict[str, Any]], dict[str, str]]:
    questions: list[dict[str, Any]] = []
    question_types: dict[str, str] = {}
    if not isinstance(paper, dict):
        return questions, question_types
    sections = paper.get("sections")
    if not isinstance(sections, list):
        return questions, question_types

    number = 0
    for section in sections:
        if not isinstance(section, dict):
            continue
        q_type = section.get("question_type")
        if not isinstance(q_type, str):
            continue
        exercises = section.get("exercises")
        if not isinstance(exercises, list):
            continue
        for idx, exercise in enumerate(exercises):
            if not isinstance(exercise, dict):
                continue
            number += 1
            raw_id = exercise.get("exercise_id")
            ex_id = raw_id if isinstance(raw_id, str) and raw_id else f"{q_type}:{idx}"
            raw_question = exercise.get("question")
            raw_hints = exercise.get("hints")
            item: dict[str, Any] = {
                "exercise_id": ex_id,
                "number": number,
                "question_type": q_type,
                "question": raw_question if isinstance(raw_question, str) else "",
                "hints": (
                    [h for h in raw_hints if isinstance(h, str)]
                    if isinstance(raw_hints, list)
                    else []
                ),
            }
            if q_type == "multiple_choice":
                raw_options = exercise.get("options")
                if isinstance(raw_options, dict):
                    item["options"] = {
                        key: raw_options[key]
                        for key in ("A", "B", "C", "D")
                        if key in raw_options and isinstance(raw_options[key], str)
                    }
                else:
                    item["options"] = {}
            questions.append(item)
            question_types[ex_id] = q_type
    return questions, question_types


def _filter_student_answers(raw_answers: Any, valid_ids: set[str]) -> dict[str, str]:
    if not isinstance(raw_answers, dict):
        return {}
    return {
        key: value
        for key, value in raw_answers.items()
        if isinstance(key, str) and key in valid_ids and isinstance(value, str)
    }


def _validate_answers(
    raw_answers: dict[str, str],
    question_types: dict[str, str],
) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for ex_id, value in raw_answers.items():
        if ex_id not in question_types:
            raise HTTPException(400, "Mã câu hỏi không hợp lệ.")
        if "\x00" in value:
            raise HTTPException(400, "Câu trả lời chứa ký tự không hợp lệ.")
        if len(value) > _MAX_ANSWER_LEN:
            raise HTTPException(400, "Mỗi câu trả lời tối đa 5000 ký tự.")
        if value.strip() == "":
            cleaned[ex_id] = ""
            continue
        if question_types[ex_id] == "multiple_choice":
            if value not in _MC_CHOICES:
                raise HTTPException(
                    400,
                    "Lựa chọn trắc nghiệm chỉ chấp nhận A, B, C, D hoặc để trống.",
                )
            cleaned[ex_id] = value
        else:
            cleaned[ex_id] = value
    return cleaned


@router.get("/assignments")
def list_student_assignments(
    response: Response,
    user: User = Depends(require_student),
):
    response.headers["Cache-Control"] = "no-store"
    if user.student_id is None:
        return {"items": []}

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT sub.id AS submission_id,
                   a.title,
                   a.kind,
                   a.due_at,
                   sub.status,
                   sub.submitted_at,
                   (a.due_at IS NOT NULL AND sub.submitted_at IS NOT NULL AND sub.submitted_at > a.due_at) AS is_late,
                   CASE
                     WHEN a.kind = 'practice' THEN
                       COALESCE(
                         (
                           SELECT SUM(
                             CASE
                               WHEN jsonb_typeof(sec) = 'object' THEN
                                 CASE
                                   WHEN jsonb_typeof(sec->'exercises') = 'array'
                                   THEN jsonb_array_length(sec->'exercises')
                                   ELSE 0
                                 END
                               ELSE 0
                             END
                           )::int
                           FROM jsonb_array_elements(
                             CASE
                               WHEN jsonb_typeof(a.paper) = 'object' THEN
                                 CASE
                                   WHEN jsonb_typeof(a.paper->'sections') = 'array'
                                   THEN a.paper->'sections'
                                   ELSE '[]'::jsonb
                                 END
                               ELSE '[]'::jsonb
                             END
                           ) AS sec
                         ),
                         0
                       )
                     WHEN a.kind = 'exam' THEN
                       CASE
                         WHEN jsonb_typeof(a.parsed_questions) = 'array'
                         THEN jsonb_array_length(a.parsed_questions)
                         ELSE 0
                       END
                     ELSE 0
                   END AS question_count,
                   CASE WHEN sub.status = 'published' THEN sub.score ELSE NULL END AS score
            FROM public.submissions sub
            JOIN public.assignments a ON a.id = sub.assignment_id
            WHERE sub.student_id = %s
            ORDER BY a.created_at DESC, sub.id DESC
            """,
            (user.student_id,),
        )
        rows = cur.fetchall()

    items = [
        {
            "submission_id": row["submission_id"],
            "title": row["title"],
            "kind": row["kind"],
            "due_at": row["due_at"],
            "status": _student_status(row["status"]),
            "submitted_at": row["submitted_at"],
            "is_late": bool(row["is_late"]),
            "question_count": int(row["question_count"] or 0),
            "score": (
                float(row["score"])
                if row["status"] == "published" and row["score"] is not None
                else None
            ),
        }
        for row in rows
    ]
    return {"items": items}


@router.get("/submissions/{submission_id}")
def get_student_submission(
    submission_id: UUID,
    response: Response,
    user: User = Depends(require_student),
):
    response.headers["Cache-Control"] = "no-store"
    if user.student_id is None:
        raise HTTPException(404, "Không tìm thấy bài tập.")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT sub.id AS submission_id,
                   a.kind,
                   a.title,
                   a.instructions,
                   a.due_at,
                   sub.status,
                   sub.submitted_at,
                   (a.due_at IS NOT NULL AND sub.submitted_at IS NOT NULL AND sub.submitted_at > a.due_at) AS is_late,
                   sub.answers,
                   a.paper
            FROM public.submissions sub
            JOIN public.assignments a ON a.id = sub.assignment_id
            WHERE sub.id = %s AND sub.student_id = %s
            """,
            (submission_id, user.student_id),
        )
        row = cur.fetchone()

    if row is None:
        raise HTTPException(404, "Không tìm thấy bài tập.")

    questions, question_types = _extract_student_questions(
        row["paper"] if row["kind"] == "practice" else None
    )
    answers = _filter_student_answers(row["answers"], set(question_types))
    return {
        "submission_id": row["submission_id"],
        "kind": row["kind"],
        "title": row["title"],
        "instructions": row["instructions"],
        "due_at": row["due_at"],
        "status": _student_status(row["status"]),
        "submitted_at": row["submitted_at"],
        "is_late": bool(row["is_late"]),
        "answers": answers,
        "questions": questions,
    }


@router.put("/submissions/{submission_id}/answers")
def save_student_answers(
    submission_id: UUID,
    payload: StudentAnswersPayload,
    response: Response,
    user: User = Depends(require_student),
):
    response.headers["Cache-Control"] = "no-store"
    if user.student_id is None:
        raise HTTPException(404, "Không tìm thấy bài tập.")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT sub.id, sub.status, a.kind, a.paper
            FROM public.submissions sub
            JOIN public.assignments a ON a.id = sub.assignment_id
            WHERE sub.id = %s AND sub.student_id = %s
            """,
            (submission_id, user.student_id),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "Không tìm thấy bài tập.")
        if row["kind"] != "practice":
            raise HTTPException(409, "Bài kiểm tra này chưa hỗ trợ làm trực tuyến.")
        if row["status"] not in _EDITABLE_STATUSES:
            raise HTTPException(409, "Bài đã nộp, không thể sửa.")

        _, question_types = _extract_student_questions(row["paper"])
        cleaned = _validate_answers(payload.answers, question_types)

        cur.execute(
            """
            UPDATE public.submissions
            SET status = 'in_progress',
                mode = 'online',
                answers = %s::jsonb,
                updated_at = now()
            WHERE id = %s
              AND student_id = %s
              AND status IN ('assigned', 'in_progress')
            RETURNING id AS submission_id, status, answers, updated_at
            """,
            (Jsonb(cleaned), submission_id, user.student_id),
        )
        updated = cur.fetchone()
        if updated is None:
            cur.execute(
                "SELECT id FROM public.submissions WHERE id = %s AND student_id = %s",
                (submission_id, user.student_id),
            )
            exists = cur.fetchone() is not None
            conn.rollback()
            if not exists:
                raise HTTPException(404, "Không tìm thấy bài tập.")
            raise HTTPException(409, "Bài đã nộp, không thể sửa.")
        conn.commit()

    return {
        "submission_id": updated["submission_id"],
        "status": _student_status(updated["status"]),
        "answers": _filter_student_answers(updated["answers"], set(question_types)),
        "updated_at": updated["updated_at"],
    }


@router.post("/submissions/{submission_id}/submit")
def submit_student_answers(
    submission_id: UUID,
    payload: StudentAnswersPayload,
    response: Response,
    user: User = Depends(require_student),
):
    response.headers["Cache-Control"] = "no-store"
    if user.student_id is None:
        raise HTTPException(404, "Không tìm thấy bài tập.")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT sub.id, sub.status, a.kind, a.due_at, a.paper
            FROM public.submissions sub
            JOIN public.assignments a ON a.id = sub.assignment_id
            WHERE sub.id = %s AND sub.student_id = %s
            """,
            (submission_id, user.student_id),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "Không tìm thấy bài tập.")
        if row["kind"] != "practice":
            raise HTTPException(409, "Bài kiểm tra này chưa hỗ trợ làm trực tuyến.")
        if row["status"] not in _EDITABLE_STATUSES:
            raise HTTPException(409, "Bài đã nộp, không thể sửa.")

        _, question_types = _extract_student_questions(row["paper"])
        cleaned = _validate_answers(payload.answers, question_types)

        cur.execute(
            """
            UPDATE public.submissions
            SET status = 'submitted',
                mode = 'online',
                answers = %s::jsonb,
                submitted_at = now(),
                updated_at = now()
            WHERE id = %s
              AND student_id = %s
              AND status IN ('assigned', 'in_progress')
            RETURNING id AS submission_id, status, submitted_at, answers
            """,
            (Jsonb(cleaned), submission_id, user.student_id),
        )
        updated = cur.fetchone()
        if updated is None:
            cur.execute(
                "SELECT id FROM public.submissions WHERE id = %s AND student_id = %s",
                (submission_id, user.student_id),
            )
            exists = cur.fetchone() is not None
            conn.rollback()
            if not exists:
                raise HTTPException(404, "Không tìm thấy bài tập.")
            raise HTTPException(409, "Bài đã nộp, không thể sửa.")
        conn.commit()

    is_late = bool(
        row["due_at"] is not None
        and updated["submitted_at"] is not None
        and updated["submitted_at"] > row["due_at"]
    )
    return {
        "submission_id": updated["submission_id"],
        "status": _student_status(updated["status"]),
        "submitted_at": updated["submitted_at"],
        "is_late": is_late,
        "answers": _filter_student_answers(updated["answers"], set(question_types)),
    }

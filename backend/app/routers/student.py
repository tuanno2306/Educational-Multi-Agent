import asyncio
from decimal import Decimal
import logging
import math
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from psycopg.types.json import Jsonb
from pydantic import BaseModel, StrictStr

from app import grading_worker, paper_upload
from app.auth import User, require_student
from app.db import get_conn
from app.papers import assignment_questions, option_fields, paper_questions, text_field
from app.storage import storage_service
from app.submission_grading import grade_multiple_choice, result_questions

router = APIRouter(prefix="/api/student", tags=["student"])
logger = logging.getLogger("eduagent")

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
    for exercise_id, number, question_type, exercise in paper_questions(paper):
        raw_hints = exercise.get("hints")
        item: dict[str, Any] = {
            "exercise_id": exercise_id,
            "number": number,
            "question_type": question_type,
            "question": text_field(exercise, "question"),
            "hints": [h for h in raw_hints if isinstance(h, str)] if isinstance(raw_hints, list) else [],
        }
        if question_type == "multiple_choice":
            item["options"] = option_fields(exercise)
        questions.append(item)
        question_types[exercise_id] = question_type
    return questions, question_types


def _student_result(row: dict[str, Any]) -> dict[str, Any]:
    """Kết quả đã công bố, dựng theo danh sách cho phép: không kèm lỗi nội bộ hay ai chấm."""
    graded = {item.get("exercise_id"): item for item in result_questions(row["result"])}
    is_exam = row.get("kind") == "exam"
    questions = []
    for exercise_id, number, question_type, exercise in assignment_questions(
        row.get("kind"), row.get("paper"), row.get("parsed_questions")
    ):
        item = graded.get(exercise_id)
        if item is None:
            continue
        if is_exam:
            questions.append({
                "exercise_id": exercise_id,
                "number": number,
                "label": text_field(exercise, "label") or f"Câu {number}",
                "question": text_field(exercise, "question"),
                "options": (option_fields(exercise) or None) if question_type == "multiple_choice" else None,
                "correctness": text_field(item, "correctness"),
                "feedback": text_field(item, "feedback"),
            })
        else:
            questions.append({
                "exercise_id": exercise_id,
                "correctness": text_field(item, "correctness"),
                "feedback": text_field(item, "feedback"),
                "correct_answer": text_field(exercise, "answer"),
                "solution": text_field(exercise, "solution"),
            })
    return {
        "score": float(row["score"]) if row["score"] is not None else None,
        "teacher_comment": row["teacher_comment"],
        "published_at": row["published_at"],
        "questions": questions,
    }


def _preliminary_result(row: dict[str, Any], answers: dict[str, str]) -> dict[str, Any] | None:
    """Kết quả trắc nghiệm báo ngay sau khi nộp online, trước khi giáo viên công bố.

    Chỉ gồm đúng/sai: đáp án, lời giải, điểm và phần AI hay giáo viên đang chấm vẫn giữ kín.
    """
    if row["kind"] != "practice" or row["mode"] != "online":
        return None
    questions = grade_multiple_choice(row["paper"], answers)
    if not questions:
        return None
    return {
        "correct": sum(item["correctness"] == "correct" for item in questions),
        "total": len(questions),
        "questions": questions,
    }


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
                     WHEN a.kind = 'exam' THEN NULL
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
            "question_count": None if row["question_count"] is None else int(row["question_count"]),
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
                   (a.exam_key IS NOT NULL AND btrim(a.exam_key) <> '') AS has_exam_file,
                   sub.status,
                   sub.mode,
                   (sub.file_key IS NOT NULL AND btrim(sub.file_key) <> '') AS has_file,
                   sub.submitted_at,
                   (a.due_at IS NOT NULL AND sub.submitted_at IS NOT NULL AND sub.submitted_at > a.due_at) AS is_late,
                   sub.answers,
                   sub.result,
                   sub.score,
                   sub.teacher_comment,
                   sub.published_at,
                   a.paper,
                   a.parsed_questions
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
    answers = (
        {}
        if row["mode"] == "paper" and row["status"] not in _EDITABLE_STATUSES
        else _filter_student_answers(row["answers"], set(question_types))
    )
    detail = {
        "submission_id": row["submission_id"],
        "kind": row["kind"],
        "title": row["title"],
        "instructions": row["instructions"],
        "due_at": row["due_at"],
        "has_exam_file": bool(row["has_exam_file"]),
        "status": _student_status(row["status"]),
        "mode": row["mode"],
        "has_file": bool(row["has_file"]),
        "submitted_at": row["submitted_at"],
        "is_late": bool(row["is_late"]),
        "answers": answers,
        "questions": questions,
    }
    if row["status"] == "published":
        detail["result"] = _student_result(row)
    elif row["status"] not in _EDITABLE_STATUSES:
        preliminary = _preliminary_result(row, answers)
        if preliminary is not None:
            detail["preliminary"] = preliminary
    return detail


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
            raise HTTPException(409, "Bài kiểm tra chỉ nhận nộp bài giấy.")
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
            raise HTTPException(409, "Bài kiểm tra chỉ nhận nộp bài giấy.")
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
    grading_worker.wake()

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


def _check_paper_submittable(submission_id: UUID, student_id: UUID) -> dict[str, Any]:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT sub.id, sub.status, a.due_at
            FROM public.submissions sub
            JOIN public.assignments a ON a.id = sub.assignment_id
            WHERE sub.id = %s AND sub.student_id = %s
            """,
            (submission_id, student_id),
        )
        row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "Không tìm thấy bài tập.")
    if row["status"] not in _EDITABLE_STATUSES:
        raise HTTPException(409, "Bài đã nộp, không thể sửa.")
    return row


def _commit_paper_submission(
    submission_id: UUID,
    student_id: UUID,
    file_key: str,
) -> tuple[dict[str, Any] | None, bool]:
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.submissions
            SET status = 'submitted',
                mode = 'paper',
                file_key = %s,
                submitted_at = now(),
                updated_at = now()
            WHERE id = %s
              AND student_id = %s
              AND status IN ('assigned', 'in_progress')
            RETURNING id AS submission_id, status, mode, submitted_at
            """,
            (file_key, submission_id, student_id),
        )
        updated = cur.fetchone()
        if updated is None:
            cur.execute(
                "SELECT id FROM public.submissions WHERE id = %s AND student_id = %s",
                (submission_id, student_id),
            )
            exists = cur.fetchone() is not None
            conn.rollback()
            return None, exists
        conn.commit()
        return updated, True


@router.post("/submissions/{submission_id}/paper")
async def submit_student_paper(
    submission_id: UUID,
    response: Response,
    files: list[UploadFile] = File(...),
    user: User = Depends(require_student),
):
    response.headers["Cache-Control"] = "no-store"
    if user.student_id is None:
        await paper_upload.close_uploads(files)
        raise HTTPException(404, "Không tìm thấy bài tập.")

    try:
        row = await asyncio.to_thread(_check_paper_submittable, submission_id, user.student_id)
    except BaseException:
        await paper_upload.close_uploads(files)
        raise

    uploaded_items = await paper_upload.read_uploads_limited(files)
    try:
        pdf_bytes = await asyncio.to_thread(paper_upload.build_submission_pdf, uploaded_items)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    file_key = f"submissions/{submission_id}/{uuid4().hex}.pdf"
    try:
        await asyncio.to_thread(
            storage_service.put_object_bytes,
            file_key,
            pdf_bytes,
            "application/pdf",
        )
    except Exception as exc:
        logger.exception("Không thể lưu tệp bài nộp %s", submission_id)
        raise HTTPException(503, "Không thể lưu tệp bài nộp. Vui lòng thử lại.") from exc

    try:
        updated, exists = await asyncio.to_thread(
            _commit_paper_submission,
            submission_id,
            user.student_id,
            file_key,
        )
    except Exception:
        await paper_upload.delete_storage_keys_async(
            storage_service, [file_key], context=f"submission {submission_id}"
        )
        raise

    if updated is None:
        await paper_upload.delete_storage_keys_async(
            storage_service, [file_key], context=f"submission {submission_id}"
        )
        if not exists:
            raise HTTPException(404, "Không tìm thấy bài tập.")
        raise HTTPException(409, "Bài đã nộp, không thể sửa.")

    grading_worker.wake()
    is_late = bool(
        row["due_at"] is not None
        and updated["submitted_at"] is not None
        and updated["submitted_at"] > row["due_at"]
    )
    return {
        "submission_id": updated["submission_id"],
        "status": _student_status(updated["status"]),
        "mode": updated["mode"],
        "has_file": True,
        "submitted_at": updated["submitted_at"],
        "is_late": is_late,
    }


@router.get("/submissions/{submission_id}/file")
def get_student_submission_file(
    submission_id: UUID,
    user: User = Depends(require_student),
):
    if user.student_id is None:
        raise HTTPException(404, "Không tìm thấy bài tập.")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT sub.file_key
            FROM public.submissions sub
            WHERE sub.id = %s AND sub.student_id = %s
            """,
            (submission_id, user.student_id),
        )
        row = cur.fetchone()

    if row is None:
        raise HTTPException(404, "Không tìm thấy tệp bài nộp.")
    return paper_upload.fetch_pdf_response(storage_service, row["file_key"])


@router.get("/submissions/{submission_id}/exam")
def get_student_submission_exam(
    submission_id: UUID,
    user: User = Depends(require_student),
):
    if user.student_id is None:
        raise HTTPException(404, "Không tìm thấy bài tập.")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.exam_key
            FROM public.submissions sub
            JOIN public.assignments a ON a.id = sub.assignment_id
            WHERE sub.id = %s AND sub.student_id = %s
            """,
            (submission_id, user.student_id),
        )
        row = cur.fetchone()

    if row is None:
        raise HTTPException(404, "Không tìm thấy tệp đề kiểm tra.")
    return paper_upload.fetch_pdf_response(
        storage_service,
        row["exam_key"],
        not_found_detail="Không tìm thấy tệp đề kiểm tra.",
        read_error_detail="Không thể đọc tệp đề kiểm tra.",
    )


def _numeric_score(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, Decimal)):
        return None
    value = float(raw)
    return value if math.isfinite(value) else None


@router.get("/progress")
def get_student_progress(
    response: Response,
    user: User = Depends(require_student),
):
    response.headers["Cache-Control"] = "no-store"
    if user.student_id is None:
        raise HTTPException(404, "Không tìm thấy thông tin học sinh.")

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT sp.id, sp.ability_tree_id
            FROM public.student_profiles sp
            WHERE sp.student_id = %s
            ORDER BY sp.created_at DESC, sp.id
            LIMIT 1
            """,
            (user.student_id,),
        )
        profile = cur.fetchone()

        dimensions: list[dict[str, str]] = []
        ability: list[dict[str, Any]] = []
        if profile is not None:
            cur.execute(
                """
                SELECT code, name_vi AS name
                FROM public.ability_dimensions
                WHERE ability_tree_id = %s
                ORDER BY display_order, id
                """,
                (profile["ability_tree_id"],),
            )
            dimensions = [{"code": row["code"], "name": row["name"]} for row in cur.fetchall()]
            valid_codes = [dim["code"] for dim in dimensions]

            cur.execute(
                """
                SELECT sub.created_at, sub.scores
                FROM (
                  SELECT id, created_at, scores
                  FROM public.ability_score_history
                  WHERE profile_id = %s
                  ORDER BY created_at DESC, id DESC
                  LIMIT 200
                ) sub
                ORDER BY sub.created_at ASC, sub.id ASC
                """,
                (profile["id"],),
            )
            for row in cur.fetchall():
                raw_scores = row["scores"] if isinstance(row["scores"], dict) else {}
                filtered_scores = {
                    code: num
                    for code in valid_codes
                    if (num := _numeric_score(raw_scores.get(code))) is not None
                }
                ability.append({"created_at": row["created_at"], "scores": filtered_scores})

        cur.execute(
            """
            SELECT sub.submission_id,
                   sub.title,
                   sub.kind,
                   sub.published_at,
                   sub.score
            FROM (
              SELECT s.id AS submission_id,
                     a.title,
                     a.kind,
                     s.published_at,
                     s.score
              FROM public.submissions s
              JOIN public.assignments a ON a.id = s.assignment_id
              WHERE s.student_id = %s
                AND s.status = 'published'
                AND s.score IS NOT NULL
              ORDER BY s.published_at DESC, s.id DESC
              LIMIT 100
            ) sub
            ORDER BY sub.published_at ASC, sub.submission_id ASC
            """,
            (user.student_id,),
        )
        results = [
            {
                "submission_id": row["submission_id"],
                "title": row["title"],
                "kind": row["kind"],
                "published_at": row["published_at"],
                "score": float(row["score"]),
            }
            for row in cur.fetchall()
        ]

    return {
        "dimensions": dimensions,
        "ability": ability,
        "results": results,
    }

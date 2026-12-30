import asyncio
import copy
import json
import logging
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
import httpx
import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError, model_validator

from app import ability_jobs, grading_worker, paper_upload
from app.access import require_assignment, require_classroom, require_profile, require_submission
from app.agents.assessment_baseline import (
    ASSESSMENT_TIMEOUT,
    AssessmentOutputError,
    recommend_and_plan,
    validate_assessment,
)
from app.agents.practice import PracticeConfig
from app.ai_usage import track_ai
from app.auth import User, require_staff
from app.config import configured_ai_key, get_settings
from app.db import get_conn
from app.learning_profile import build_learning_profile
from app.next_plan import planning_input
from app.papers import (
    assignment_questions,
    editable_exam_questions,
    exam_questions_state,
    option_fields,
    paper_questions,
    parse_mc_choice,
    text_field,
)
from app.routers.generator import run_until_disconnect
from app.routers.history import fetch_assessment_result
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


class AssignExamConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classroom_id: UUID
    title: StrictStr
    instructions: StrictStr | None = None
    due_at: datetime | None = None
    student_ids: list[UUID] | None = None
    document_ids: list[UUID] | None = None


class ExamOptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Literal["A", "B", "C", "D"]
    text: str = Field(max_length=2000)


class ExamQuestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=64)  # None: câu giáo viên thêm
    label: str = Field(max_length=200)
    question_type: Literal["multiple_choice", "fill_blank", "short_answer", "written"]
    text: str = Field(max_length=10000)
    options: list[ExamOptionInput] = Field(default_factory=list, max_length=4)
    diagram_description: str = Field(default="", max_length=5000)
    reference_answer: str | None = Field(default=None, max_length=10000)


class ExamQuestionsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questions: list[ExamQuestionInput] = Field(min_length=1, max_length=60)
    regrade: bool = False  # đồng ý chấm lại các bài đã chấm theo câu hỏi cũ


class QuestionReview(BaseModel):
    exercise_id: str
    correctness: Literal["correct", "partially_correct", "incorrect"]
    feedback: str | None = Field(default=None, max_length=2000)


class SubmissionReview(BaseModel):
    questions: list[QuestionReview] = Field(default_factory=list, max_length=100)
    score: float | None = Field(default=None, ge=0, le=10, allow_inf_nan=False)
    teacher_comment: str | None = Field(default=None, max_length=2000)


class NextPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    practice_config: PracticeConfig

    @model_validator(mode="after")
    def require_nonzero_total(self):
        if sum(self.practice_config.model_dump().values()) <= 0:
            raise ValueError("Hãy chọn ít nhất 1 câu hỏi cho đề luyện tiếp theo.")
        return self


UNKNOWN_RESULT = "Còn câu chưa rõ kết quả. Hãy quyết định đúng hay sai trước khi công bố."
MISSING_SCORE = "Bài chưa có điểm. Hãy nhập điểm trước khi công bố."
UNREVIEWED_EXAM = "Hãy kiểm tra và xác nhận câu hỏi máy đọc từ đề trước khi công bố."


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
        "pending_proposals": int(row.get("pending_proposals") or 0),
    }


def _serialize_assignment_detail(
    assignment: dict[str, Any],
    submissions: list[dict[str, Any]],
) -> dict[str, Any]:
    exam_key = assignment.get("exam_key")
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
        "has_exam_file": bool(exam_key and str(exam_key).strip()),
        "has_answer_key": bool(answer_key_key and str(answer_key_key).strip()),
        "questions_state": exam_questions_state(assignment),
        "questions_error": assignment.get("questions_error"),
        "questions_reviewed_at": assignment.get("questions_reviewed_at"),
        "exam_questions": editable_exam_questions(assignment.get("parsed_questions")),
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


def _parse_exam_config(raw: str) -> tuple[AssignExamConfig, str, str | None, datetime | None, list[UUID] | None, list[UUID]]:
    try:
        loaded = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, "Cấu hình giao đề không phải JSON hợp lệ.") from exc
    if not isinstance(loaded, dict):
        raise HTTPException(400, "Cấu hình giao đề phải là đối tượng JSON.")
    try:
        parsed = AssignExamConfig.model_validate(loaded)
    except ValidationError as exc:
        has_extra = any(err.get("type") == "extra_forbidden" for err in exc.errors())
        detail = (
            "Cấu hình giao đề chứa trường không hợp lệ."
            if has_extra
            else "Cấu hình giao đề không hợp lệ."
        )
        raise HTTPException(400, detail) from exc

    title = _clean_title(parsed.title)
    instructions = _clean_instructions(parsed.instructions)
    due_at = _validate_due_at(parsed.due_at)
    student_ids: list[UUID] | None = None
    if parsed.student_ids is not None:
        if len(parsed.student_ids) == 0:
            raise HTTPException(400, "Hãy chọn ít nhất một học sinh.")
        student_ids = list(dict.fromkeys(parsed.student_ids))
    doc_ids = list(dict.fromkeys(parsed.document_ids or []))
    return parsed, title, instructions, due_at, student_ids, doc_ids


def _validate_exam_targets(
    user: User,
    classroom_id: UUID,
    requested_student_ids: list[UUID] | None,
    doc_ids: list[UUID],
) -> dict[str, Any]:
    with get_conn() as conn, conn.cursor() as cur:
        classroom = require_classroom(cur, user, classroom_id)
        if requested_student_ids is None:
            cur.execute(
                """
                SELECT id
                FROM public.students
                WHERE classroom_id = %s AND is_active = true
                LIMIT 1
                """,
                (classroom_id,),
            )
            if cur.fetchone() is None:
                raise HTTPException(409, "Lớp chưa có học sinh đang theo học để giao đề.")
        else:
            cur.execute(
                """
                SELECT id, is_active
                FROM public.students
                WHERE classroom_id = %s AND id = ANY(%s)
                """,
                (classroom_id, requested_student_ids),
            )
            found = cur.fetchall()
            if len(found) != len(requested_student_ids):
                raise HTTPException(400, "Có học sinh không thuộc lớp đã chọn hoặc không tồn tại.")
            if any(not row["is_active"] for row in found):
                raise HTTPException(400, "Có học sinh đã nghỉ học, không thể giao đề.")

        if doc_ids:
            cur.execute(
                """
                SELECT id
                FROM public.documents
                WHERE id = ANY(%s)
                  AND COALESCE(metadata->>'library', 'materials') = 'materials'
                """,
                (doc_ids,),
            )
            if len(cur.fetchall()) != len(doc_ids):
                raise HTTPException(400, "Có học liệu không tồn tại hoặc không thuộc kho học liệu.")
            settings = get_settings()
            cur.execute(
                """
                SELECT document_id
                FROM public.document_indexes
                WHERE document_id = ANY(%s)
                  AND status = 'ready'
                  AND collection_name = %s
                  AND embedding_model = %s
                """,
                (doc_ids, settings.qdrant_materials_collection, settings.embedding_model),
            )
            if len(cur.fetchall()) != len(doc_ids):
                raise HTTPException(
                    400,
                    "Có học liệu chưa lập chỉ mục xong. Hãy lập chỉ mục trước khi giao đề.",
                )
    return classroom


def _insert_exam_assignment(
    assignment_id: UUID,
    user: User,
    classroom_id: UUID,
    title: str,
    instructions: str | None,
    due_at: datetime | None,
    exam_key: str,
    answer_key_key: str | None,
    doc_ids: list[UUID],
    requested_student_ids: list[UUID] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with get_conn() as conn, conn.cursor() as cur:
        classroom = require_classroom(cur, user, classroom_id)
        if requested_student_ids is None:
            cur.execute(
                """
                SELECT id, full_name
                FROM public.students
                WHERE classroom_id = %s AND is_active = true
                ORDER BY full_name ASC, id ASC
                FOR SHARE
                """,
                (classroom_id,),
            )
            students = cur.fetchall()
            if not students:
                raise HTTPException(409, "Lớp chưa có học sinh đang theo học để giao đề.")
        else:
            cur.execute(
                """
                SELECT id, full_name, is_active
                FROM public.students
                WHERE classroom_id = %s AND id = ANY(%s)
                ORDER BY full_name ASC, id ASC
                FOR SHARE
                """,
                (classroom_id, requested_student_ids),
            )
            students = cur.fetchall()
            if len(students) != len(requested_student_ids):
                raise HTTPException(400, "Có học sinh không thuộc lớp đã chọn hoặc không tồn tại.")
            if any(not row["is_active"] for row in students):
                raise HTTPException(400, "Có học sinh đã nghỉ học, không thể giao đề.")

        cur.execute(
            """
            INSERT INTO public.assignments
              (id, classroom_id, created_by, kind, title, instructions, due_at,
               exam_key, answer_key_key, document_ids)
            VALUES (%s, %s, %s, 'exam', %s, %s, %s, %s, %s, %s)
            RETURNING id, classroom_id, created_by, kind, title, instructions,
                      due_at, review_id, version_id, paper, exam_key, answer_key_key, created_at
            """,
            (
                assignment_id,
                classroom_id,
                user.id,
                title,
                instructions,
                due_at,
                exam_key,
                answer_key_key,
                doc_ids,
            ),
        )
        assignment = cur.fetchone()
        assignment["classroom_name"] = classroom["name"]

        submissions: list[dict[str, Any]] = []
        for student in students:
            cur.execute(
                """
                INSERT INTO public.submissions (assignment_id, student_id)
                VALUES (%s, %s)
                RETURNING id, student_id, status, mode, submitted_at, score
                """,
                (assignment["id"], student["id"]),
            )
            sub = cur.fetchone()
            submissions.append({
                **sub,
                "full_name": student["full_name"],
                "is_late": False,
                "has_file": False,
            })
        conn.commit()
    return assignment, submissions


@router.post("/exam", status_code=201)
async def assign_exam(
    config: str = Form(...),
    exam: UploadFile = File(...),
    answer_key: UploadFile | None = File(default=None),
    user: User = Depends(require_staff),
):
    try:
        parsed, title, instructions, due_at, student_ids, doc_ids = _parse_exam_config(config)
        classroom = await asyncio.to_thread(
            _validate_exam_targets,
            user,
            parsed.classroom_id,
            student_ids,
            doc_ids,
        )
    except BaseException:
        await paper_upload.close_uploads((exam, answer_key))
        raise

    try:
        exam_bytes = await paper_upload.read_upload_limited(exam, label="đề")
    except BaseException:
        await paper_upload.close_uploads((answer_key,))
        raise

    answer_key_bytes: bytes | None = None
    if answer_key is not None:
        answer_key_bytes = await paper_upload.read_upload_limited(answer_key, label="đáp án")

    try:
        await asyncio.to_thread(paper_upload.validate_pdf_document, exam_bytes, "đề")
        if answer_key_bytes is not None:
            await asyncio.to_thread(paper_upload.validate_pdf_document, answer_key_bytes, "đáp án")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    assignment_id = uuid4()
    exam_key = f"assignments/{assignment_id}/exam.pdf"
    answer_key_key = f"assignments/{assignment_id}/answer-key.pdf" if answer_key_bytes is not None else None
    uploaded_keys: list[str] = []

    try:
        await asyncio.to_thread(
            storage_service.put_object_bytes, exam_key, exam_bytes, "application/pdf"
        )
        uploaded_keys.append(exam_key)
        if answer_key_key is not None and answer_key_bytes is not None:
            await asyncio.to_thread(
                storage_service.put_object_bytes,
                answer_key_key,
                answer_key_bytes,
                "application/pdf",
            )
            uploaded_keys.append(answer_key_key)
    except Exception as exc:
        await paper_upload.delete_storage_keys_async(
            storage_service, uploaded_keys, context=f"exam upload {assignment_id}"
        )
        logger.exception("Không thể lưu tệp đề kiểm tra %s", assignment_id)
        raise HTTPException(503, "Không thể lưu tệp đề kiểm tra. Vui lòng thử lại.") from exc

    try:
        assignment, submissions = await asyncio.to_thread(
            _insert_exam_assignment,
            assignment_id,
            user,
            classroom["id"],
            title,
            instructions,
            due_at,
            exam_key,
            answer_key_key,
            doc_ids,
            student_ids,
        )
    # Không bắt CancelledError: lúc đó luồng database có thể vẫn ghi xong, xóa tệp sẽ làm bài giao mất đề.
    except Exception:
        await paper_upload.delete_storage_keys_async(
            storage_service, uploaded_keys, context=f"exam insert {assignment_id}"
        )
        raise

    grading_worker.wake()  # đọc đề ngay để giáo viên kiểm tra
    return _serialize_assignment_detail(assignment, submissions)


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
                   (a.exam_key IS NOT NULL AND btrim(a.exam_key) <> '') AS has_exam_file,
                   (a.answer_key_key IS NOT NULL AND btrim(a.answer_key_key) <> '') AS has_answer_key,
                   CASE WHEN a.kind <> 'exam' THEN NULL
                        WHEN a.parsed_questions IS NULL OR a.parsed_questions = '[]'::jsonb
                          THEN CASE WHEN a.questions_error IS NULL THEN 'reading' ELSE 'error' END
                        WHEN a.questions_reviewed_at IS NULL THEN 'needs_review'
                        ELSE 'reviewed'
                   END AS questions_state,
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


def _load_assignment_detail(cur: Any, user: User, assignment_id: UUID) -> dict[str, Any]:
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
               sub.score,
               CASE WHEN ap.id IS NOT NULL THEN 1 ELSE 0 END AS pending_proposals
        FROM public.submissions sub
        JOIN public.students st ON st.id = sub.student_id
        JOIN public.assignments a ON a.id = sub.assignment_id
        LEFT JOIN public.ability_proposals ap
          ON ap.submission_id = sub.id AND ap.status = 'pending'
        WHERE sub.assignment_id = %s
        ORDER BY st.full_name ASC, sub.id ASC
        """,
        (assignment_id,),
    )
    return _serialize_assignment_detail(assignment, cur.fetchall())


@router.get("/{assignment_id}")
def get_assignment(
    assignment_id: UUID,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        return _load_assignment_detail(cur, user, assignment_id)


def _clean_exam_questions(questions: list[ExamQuestionInput], current_ids: set[str]) -> list[dict[str, Any]]:
    """Kiểm tra câu hỏi giáo viên gửi lên và giữ mã câu cũ; câu mới nhận mã chưa dùng."""
    cleaned: list[dict[str, Any]] = []
    used = set(current_ids)
    seen: set[str] = set()
    for number, question in enumerate(questions, start=1):
        fields = {
            "label": question.label.strip() or f"Câu {number}",
            "text": question.text.strip(),
            "diagram_description": question.diagram_description.strip(),
            "reference_answer": (question.reference_answer or "").strip() or None,
        }
        label = fields["label"]
        options = [{"label": option.label, "text": option.text.strip()} for option in question.options]
        if any("\x00" in text for text in (*filter(None, fields.values()), *(option["text"] for option in options))):
            raise HTTPException(400, f"{label.replace(chr(0), '')}: nội dung chứa ký tự không hợp lệ.")
        if not fields["text"]:
            raise HTTPException(400, f"{label}: nội dung câu hỏi đang trống.")
        if question.question_type == "multiple_choice":
            labels = [option["label"] for option in options]
            if len(labels) < 2 or len(set(labels)) != len(labels):
                raise HTTPException(400, f"{label}: câu trắc nghiệm cần ít nhất 2 phương án khác nhau.")
            options.sort(key=lambda option: option["label"])
            if fields["reference_answer"]:
                fields["reference_answer"] = parse_mc_choice(fields["reference_answer"])
                if fields["reference_answer"] not in labels:
                    raise HTTPException(400, f"{label}: đáp án phải là một trong các phương án của câu.")
        elif options:
            raise HTTPException(400, f"{label}: chỉ câu trắc nghiệm mới có phương án.")

        question_id = question.id
        if question_id is None:
            index = 1
            while f"q{index}" in used:
                index += 1
            question_id = f"q{index}"
            used.add(question_id)
        elif question_id not in current_ids or question_id in seen:
            raise HTTPException(400, f"{label}: mã câu hỏi không hợp lệ.")
        seen.add(question_id)
        cleaned.append({"id": question_id, "question_type": question.question_type, "options": options, **fields})
    return cleaned


def _grading_content(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Phần ảnh hưởng tới việc chấm: mọi thứ trừ tên câu."""
    return [{key: value for key, value in question.items() if key != "label"} for question in questions]


@router.put("/{assignment_id}/questions")
def review_exam_questions(assignment_id: UUID, payload: ExamQuestionsUpdate, user: User = Depends(require_staff)):
    """Giáo viên xác nhận câu hỏi máy đọc từ đề, có thể kèm sửa. Sửa nội dung thì chấm lại bài đã chấm."""
    with get_conn() as conn, conn.cursor() as cur:
        require_assignment(cur, user, assignment_id)
        cur.execute("SELECT kind, parsed_questions FROM public.assignments WHERE id = %s FOR UPDATE", (assignment_id,))
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "Không tìm thấy bài giao.")
        if row["kind"] != "exam":
            raise HTTPException(409, "Chỉ đề kiểm tra mới cần xác nhận câu hỏi.")
        current = editable_exam_questions(row["parsed_questions"])
        if not current:
            raise HTTPException(409, "Máy chưa đọc xong đề. Hãy thử lại sau ít phút.")
        questions = _clean_exam_questions(payload.questions, {question["id"] for question in current})

        if _grading_content(questions) != _grading_content(current):
            cur.execute(
                "SELECT status FROM public.submissions WHERE assignment_id = %s ORDER BY id FOR UPDATE", (assignment_id,))
            statuses = [sub["status"] for sub in cur.fetchall()]
            if "published" in statuses:
                raise HTTPException(
                    409, f"Có {statuses.count('published')} bài đã công bố theo câu hỏi cũ. Hãy gỡ công bố trước khi sửa câu hỏi.")
            if "graded" in statuses and not payload.regrade:
                raise HTTPException(409, f"Có {statuses.count('graded')} bài đã chấm theo câu hỏi cũ, cần chấm lại sau khi sửa.")
            # Gồm cả bài đang chấm dở: lượt đó dùng câu hỏi cũ, đổi trạng thái thì kết quả của nó bị bỏ.
            cur.execute(
                """
                UPDATE public.submissions
                SET status = 'submitted', attempts = 0, result = NULL, score = NULL, error = NULL,
                    graded_at = NULL, updated_at = now()
                WHERE assignment_id = %s AND status IN ('graded', 'grading', 'failed')
                """,
                (assignment_id,),
            )
        cur.execute(
            """
            UPDATE public.assignments
            SET parsed_questions = %s, questions_reviewed_at = now(), questions_reviewed_by = %s
            WHERE id = %s
            """,
            (Jsonb(questions), user.id, assignment_id),
        )
        detail = _load_assignment_detail(cur, user, assignment_id)
        conn.commit()
    grading_worker.wake()
    return detail


@router.post("/{assignment_id}/read-questions")
def retry_exam_reading(assignment_id: UUID, user: User = Depends(require_staff)):
    """Cho máy đọc lại đề sau khi đọc lỗi."""
    with get_conn() as conn, conn.cursor() as cur:
        if exam_questions_state(require_assignment(cur, user, assignment_id)) != "error":
            raise HTTPException(409, "Chỉ đọc lại được khi máy đọc đề bị lỗi.")
        cur.execute("UPDATE public.assignments SET questions_error = NULL WHERE id = %s", (assignment_id,))
        detail = _load_assignment_detail(cur, user, assignment_id)
        conn.commit()
    grading_worker.wake()
    return detail


@router.delete("/{assignment_id}", status_code=204)
def delete_assignment(
    assignment_id: UUID,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        assignment = require_assignment(cur, user, assignment_id)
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

        file_keys = [
            assignment.get("exam_key"),
            assignment.get("answer_key_key"),
            *(row.get("file_key") for row in submissions),
        ]
        cur.execute(
            "DELETE FROM public.assignments WHERE id = %s RETURNING id",
            (assignment_id,),
        )
        if cur.fetchone() is None:
            conn.rollback()
            raise HTTPException(404, "Không tìm thấy bài giao.")
        conn.commit()
    paper_upload.delete_storage_keys(storage_service, file_keys, context=f"assignment {assignment_id}")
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
    is_paper = row.get("mode") == "paper"
    questions = []
    for exercise_id, number, question_type, exercise in assignment_questions(
        row.get("kind"), row.get("paper"), row.get("parsed_questions")
    ):
        item_result = results.get(exercise_id)
        if is_paper:
            answer = item_result.get("read_answer") if isinstance(item_result, dict) else ""
        else:
            answer = answers.get(exercise_id)
        questions.append({
            "exercise_id": exercise_id,
            "number": number,
            "label": text_field(exercise, "label") or f"Câu {number}",
            "question_type": question_type,
            "question": text_field(exercise, "question"),
            "options": option_fields(exercise) if question_type == "multiple_choice" else None,
            "answer": text_field(exercise, "answer"),
            "solution": text_field(exercise, "solution"),
            "student_answer": answer if isinstance(answer, str) else "",
            "result": item_result,
        })
    return {
        **{key: row[key] for key in (
            "id", "assignment_id", "title", "kind", "classroom_id", "classroom_name", "due_at", "student_id",
            "profile_id", "full_name", "status", "mode", "submitted_at", "is_late", "graded_at", "published_at",
            "teacher_comment", "error",
        )},
        "questions_state": exam_questions_state(row),
        "has_file": bool(row.get("file_key") and str(row["file_key"]).strip()),
        "has_answer_key": bool(row.get("answer_key_key") and str(row["answer_key_key"]).strip()),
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
    return paper_upload.fetch_pdf_response(storage_service, row.get("file_key"))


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
            if item.get("graded_by") != "teacher":
                # Bản sửa ghi đè, nên giữ kết quả gốc của máy để đo độ chính xác khi chấm.
                item["machine"] = {key: item.get(key) for key in ("correctness", "feedback", "errors", "graded_by")}
            if change.correctness == "correct":
                item["errors"] = []
            item.update(correctness=change.correctness, feedback=feedback, graded_by="teacher")
        result = {**(row["result"] if isinstance(row["result"], dict) else {}), "questions": questions}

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
        if exam_questions_state(row) not in (None, "reviewed"):
            raise HTTPException(409, UNREVIEWED_EXAM)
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
    ability_jobs.enqueue([submission_id], user.id)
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
        cur.execute(
            "DELETE FROM public.ability_proposals WHERE submission_id = %s AND status = 'pending'",
            (submission_id,),
        )
        conn.commit()
        return _serialize_review({**row, "status": "graded", "published_at": None})


@router.post("/submissions/{submission_id}/propose-abilities", status_code=202)
def propose_submission_abilities(submission_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        row = require_submission(cur, user, submission_id)
        if row["status"] != "published":
            raise HTTPException(409, "Hãy công bố kết quả trước khi đề xuất điểm năng lực.")
        if row.get("profile_id") is None:
            raise HTTPException(409, "Học sinh chưa có hồ sơ năng lực.")
        cur.execute(
            "SELECT status FROM public.ability_proposals WHERE submission_id = %s",
            (submission_id,),
        )
        existing = cur.fetchone()
        if existing is not None and existing["status"] != "pending":
            raise HTTPException(409, "Đề xuất của bài này đã được xử lý.")
    if not ability_jobs.enqueue([submission_id], user.id):
        raise HTTPException(503, "Hệ thống đề xuất điểm năng lực đang tạm dừng. Hãy thử lại sau.")
    return {"queued": True}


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


def _load_next_plan_context(submission_id: UUID, user: User) -> tuple[dict[str, Any], dict[str, Any]]:
    with get_conn() as conn, conn.cursor() as cur:
        submission = require_submission(cur, user, submission_id)
        if submission["status"] != "published":
            raise HTTPException(409, "Hãy công bố kết quả trước khi tạo đề tiếp theo.")
        profile_id = submission.get("profile_id")
        if profile_id is None:
            raise HTTPException(409, "Học sinh chưa có hồ sơ năng lực.")
        cur.execute(
            "SELECT * FROM public.v_student_assessment_context WHERE student_profile_id = %s",
            (profile_id,),
        )
        profile_row = cur.fetchone()
        if profile_row is None:
            raise HTTPException(409, "Học sinh chưa có hồ sơ năng lực.")
    return submission, profile_row


def _plan_matches_config(plan: Any, config: PracticeConfig) -> bool:
    if not isinstance(plan, dict):
        return False
    return all(
        isinstance(plan.get(kind), list) and len(plan[kind]) == count
        for kind, count in config.model_dump().items()
    )


def _submission_grading_mode(submission: dict[str, Any]) -> str:
    if submission.get("kind") == "practice":
        return "answer_key"
    key = submission.get("answer_key_key")
    return "answer_key" if (isinstance(key, str) and key.strip()) else "self"


def _save_next_plan_result(
    submission_id: UUID,
    user: User,
    expected_result: Any,
    *,
    profile_id: UUID,
    classroom_id: UUID | None,
    grading_mode: str,
    assessment: dict[str, Any],
    parsed_questions: list[dict[str, Any]],
    generation_plan: dict[str, Any],
    learning_profile: dict[str, Any],
    practice_config: dict[str, Any],
) -> dict[str, Any]:
    dumps = lambda value: json.dumps(value, ensure_ascii=False, default=str)
    with get_conn() as conn, conn.cursor() as cur:
        locked = require_submission(cur, user, submission_id, lock=True)
        if locked["status"] != "published" or locked["result"] != expected_result:
            conn.rollback()
            raise HTTPException(409, "Kết quả vừa thay đổi. Hãy thử lại.")
        cur.execute(
            """
            INSERT INTO public.assessment_results (
              run_id, submission_id, profile_id, classroom_id, created_by,
              source, grading_mode, error,
              assessment, parsed_questions, generation_plan,
              learning_profile, practice_config, materials
            )
            VALUES (%s, %s, %s, %s, %s, 'submission', %s, NULL, %s, %s, %s, %s, %s, NULL)
            ON CONFLICT (submission_id) DO UPDATE SET
              profile_id = EXCLUDED.profile_id,
              classroom_id = EXCLUDED.classroom_id,
              created_by = EXCLUDED.created_by,
              source = 'submission',
              grading_mode = EXCLUDED.grading_mode,
              error = NULL,
              assessment = EXCLUDED.assessment,
              parsed_questions = EXCLUDED.parsed_questions,
              generation_plan = EXCLUDED.generation_plan,
              learning_profile = EXCLUDED.learning_profile,
              practice_config = EXCLUDED.practice_config,
              materials = NULL,
              created_at = now()
            RETURNING id
            """,
            (
                uuid4(),
                submission_id,
                profile_id,
                classroom_id,
                user.id,
                grading_mode,
                Jsonb(assessment, dumps=dumps),
                Jsonb(parsed_questions, dumps=dumps),
                Jsonb(generation_plan, dumps=dumps),
                Jsonb(learning_profile, dumps=dumps),
                Jsonb(practice_config, dumps=dumps),
            ),
        )
        result_id = cur.fetchone()["id"]
        saved = fetch_assessment_result(cur, user, result_id)
        conn.commit()
    return saved


@router.post("/submissions/{submission_id}/next-plan")
async def create_next_plan(
    submission_id: UUID,
    payload: NextPlanRequest,
    request: Request,
    user: User = Depends(require_staff),
):
    submission, profile_row = await asyncio.to_thread(_load_next_plan_context, submission_id, user)
    questions, assessed, for_planning = planning_input(submission)
    if not any(row["performance"]["correctness"] == "incorrect" for row in for_planning):
        raise HTTPException(409, "Học sinh làm đúng hết, chưa có lỗi để luyện thêm.")

    settings = get_settings()
    if not configured_ai_key(settings):
        raise HTTPException(503, "Chưa cấu hình API key cho nhà cung cấp AI")
    profile_context = build_learning_profile(profile_row, settings)
    teacher_feedback = submission.get("teacher_comment") or None

    async def _plan():
        with track_ai(user.id, "planning"):
            async with httpx.AsyncClient(timeout=ASSESSMENT_TIMEOUT) as client:
                return await recommend_and_plan(
                    client,
                    settings,
                    questions=questions,
                    outputs=for_planning,
                    profile=profile_context,
                    teacher_feedback=teacher_feedback,
                    practice_config=payload.practice_config,
                    warnings=[],
                    debug=None,
                )

    grouped, plan = await run_until_disconnect(request, _plan(), "Đã hủy lập kế hoạch đề luyện.")
    if plan is None or not _plan_matches_config(plan, payload.practice_config):
        raise HTTPException(502, "AI chưa lập được kế hoạch. Hãy thử lại sau ít phút.")

    test_id = str(submission["assignment_id"])
    student_profile_id = str(submission["profile_id"])
    try:
        assessment = validate_assessment(
            {
                "test_id": test_id,
                "student_id": student_profile_id,
                "questions": assessed,
                "recommendations": grouped,
            },
            test_id,
            student_profile_id,
            [question["id"] for question in questions],
        )
    except (ValidationError, AssessmentOutputError) as exc:
        raise HTTPException(502, "AI chưa lập được kế hoạch. Hãy thử lại sau ít phút.") from exc

    return await asyncio.to_thread(
        _save_next_plan_result,
        submission_id,
        user,
        submission["result"],
        profile_id=submission["profile_id"],
        classroom_id=submission["classroom_id"],
        grading_mode=_submission_grading_mode(submission),
        assessment=assessment,
        parsed_questions=questions,
        generation_plan=plan,
        learning_profile=profile_context,
        practice_config=payload.practice_config.model_dump(),
    )


_NOT_GRADED_REASONS = {
    "submitted": "Đang chờ chấm.", "grading": "Đang chấm.", "failed": "Chấm bị lỗi. Hãy mở bài để chấm lại.",
}


@router.get("/{assignment_id}/exam")
def get_assignment_exam(assignment_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        assignment = require_assignment(cur, user, assignment_id)
    return paper_upload.fetch_pdf_response(
        storage_service,
        assignment.get("exam_key"),
        not_found_detail="Không tìm thấy tệp đề kiểm tra.",
        read_error_detail="Không thể đọc tệp đề kiểm tra.",
    )


@router.get("/{assignment_id}/answer-key")
def get_assignment_answer_key(assignment_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        assignment = require_assignment(cur, user, assignment_id)
    return paper_upload.fetch_pdf_response(
        storage_service,
        assignment.get("answer_key_key"),
        not_found_detail="Không tìm thấy tệp đáp án.",
        read_error_detail="Không thể đọc tệp đáp án.",
    )


@router.post("/{assignment_id}/publish")
def publish_assignment(assignment_id: UUID, user: User = Depends(require_staff)):
    """Công bố mọi bài đủ điều kiện; bài đã nộp mà chưa công bố được thì trả kèm lý do."""
    with get_conn() as conn, conn.cursor() as cur:
        assignment = require_assignment(cur, user, assignment_id)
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
        if ready and exam_questions_state(assignment) not in (None, "reviewed"):
            raise HTTPException(409, UNREVIEWED_EXAM)
        cur.execute(
            """
            UPDATE public.submissions SET status = 'published', published_at = now(), updated_at = now()
            WHERE id = ANY(%s)
            """,
            (ready,),
        )
        conn.commit()
    if ready:
        ability_jobs.enqueue(ready, user.id)
    return {"published": len(ready), "skipped": skipped}

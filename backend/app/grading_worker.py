"""Hàng chờ chấm bài nộp (bài online, bài giấy đề luyện và đề kiểm tra), dùng chính bảng submissions làm hàng chờ.

Chạy trong tiến trình backend, mỗi lần một bài vì Gemini giới hạn số lượt theo phút.
Giả định chỉ có MỘT tiến trình backend: `recover` coi mọi bài đang chấm lúc khởi động là bị bỏ dở.
"""

import asyncio
import logging
from decimal import Decimal
from typing import Any

import httpx
from psycopg.types.json import Jsonb
import pypdfium2 as pdfium

from app.agents.assessment_baseline import AnswerReaderError
from app.agents.exam_reader import read_exam
from app.agents.submission_grader import GradingOutputError
from app.ai_usage import track_ai
from app.config import get_settings
from app.db import get_conn
from app.observability import bind_log_context, event, log_step
from app.storage import storage_service
from app.submission_grading import (
    ANSWER_KEY_PDF_ERROR,
    EXAM_PDF_ERROR,
    PaperFileError,
    grade_online,
    grade_paper_exam,
    grade_paper_practice,
    pdf_parts,
    suggest_score,
)

MAX_ATTEMPTS = 3
IDLE_SECONDS = 5.0
DATABASE_RETRY_SECONDS = 10.0
RETRY_DELAYS = (15.0, 60.0)  # chờ sau lần lỗi thứ nhất, thứ hai
GEMINI_TIMEOUT = httpx.Timeout(connect=30, read=600, write=60, pool=30)

BUSY_MESSAGE = "Dịch vụ AI đang quá tải hoặc không phản hồi. Hãy bấm Chấm lại sau ít phút."
OUTPUT_MESSAGE = "AI chưa trả được kết quả chấm hợp lệ. Hãy bấm Chấm lại."
MISSING_FILE_MESSAGE = "Không tìm thấy tệp bài làm. Hãy kiểm tra lại với học sinh."
MISSING_EXAM_MESSAGE = "Không tìm thấy tệp đề kiểm tra. Hãy kiểm tra lại bài giao."
MISSING_ANSWER_KEY_MESSAGE = "Không tìm thấy tệp đáp án. Hãy kiểm tra lại bài giao."
EXAM_READ_MESSAGE = "Máy chưa đọc được đề. Hãy bấm Đọc lại đề."
STORAGE_MESSAGE = "Không thể đọc tệp bài làm lúc này. Hãy bấm Chấm lại sau ít phút."
PDF_ERROR_MESSAGE = "Không mở được tệp PDF bài làm. Hãy kiểm tra lại tệp với học sinh."
INTERRUPTED_MESSAGE = "Việc chấm bị gián đoạn nhiều lần. Hãy bấm Chấm lại."
UNEXPECTED_MESSAGE = "Không chấm được bài này do lỗi hệ thống. Hãy bấm Chấm lại hoặc báo quản trị viên."


class _StorageReadError(RuntimeError):
    """Lỗi tạm thời khi đọc tệp từ kho lưu trữ."""


class _MissingFileError(FileNotFoundError):
    """Thiếu tệp trong kho lưu trữ với thông báo tiếng Việt an toàn."""

_loop: asyncio.AbstractEventLoop | None = None
_wake: asyncio.Event | None = None


def wake() -> None:
    """Báo có bài mới. Gọi được từ thread bất kỳ; không có worker thì bỏ qua."""
    loop, signal = _loop, _wake
    if loop is None or signal is None:
        return
    try:
        loop.call_soon_threadsafe(signal.set)
    except RuntimeError:  # vòng lặp vừa đóng
        pass


# --- Database: mỗi hàm là một giao dịch ngắn, bên gọi commit ---------------------------------

def claim_next(conn: Any) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.submissions sub
            SET status = 'grading', attempts = sub.attempts + 1,
                grading_started_at = now(), updated_at = now()
            FROM public.assignments a
            JOIN public.classrooms c ON c.id = a.classroom_id
            WHERE a.id = sub.assignment_id
              AND sub.id = (
                SELECT s.id
                FROM public.submissions s
                JOIN public.assignments a2 ON a2.id = s.assignment_id
                WHERE s.status = 'submitted'
                  AND (
                    s.mode = 'online'
                    OR (
                      s.mode = 'paper'
                      AND s.file_key IS NOT NULL
                      AND btrim(s.file_key) <> ''
                      AND (
                        a2.kind = 'practice'
                        OR (
                          a2.kind = 'exam'
                          AND a2.exam_key IS NOT NULL
                          AND btrim(a2.exam_key) <> ''
                        )
                      )
                    )
                  )
                ORDER BY s.submitted_at, s.id
                LIMIT 1
                FOR UPDATE OF s SKIP LOCKED
              )
            RETURNING sub.id, sub.assignment_id, sub.attempts, sub.mode, sub.answers, sub.file_key,
                      a.kind, a.created_by, a.paper, a.exam_key, a.answer_key_key, a.parsed_questions,
                      c.grade_level
            """
        )
        return cur.fetchone()


def save_parsed_questions(conn: Any, assignment_id: Any, questions: list[dict[str, Any]]) -> Any:
    """Lưu danh sách câu hỏi đề kiểm tra nếu chưa có; nếu lượt khác đã lưu thì trả lại bản đã lưu."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.assignments
            SET parsed_questions = %s, questions_error = NULL
            WHERE id = %s
              AND (parsed_questions IS NULL OR parsed_questions = '[]'::jsonb)
            RETURNING parsed_questions
            """,
            (Jsonb(questions), assignment_id),
        )
        row = cur.fetchone()
        if row is not None:
            return row["parsed_questions"]
        cur.execute(
            "SELECT parsed_questions FROM public.assignments WHERE id = %s",
            (assignment_id,),
        )
        existing = cur.fetchone()
        return existing["parsed_questions"] if existing is not None else questions


def next_unread_exam(conn: Any) -> dict[str, Any] | None:
    """Đề kiểm tra máy chưa đọc. Đọc ngay sau khi giao để giáo viên kịp kiểm tra trước khi học sinh nộp."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id AS assignment_id, created_by, exam_key, answer_key_key
            FROM public.assignments
            WHERE kind = 'exam'
              AND btrim(exam_key) <> ''
              AND (parsed_questions IS NULL OR parsed_questions = '[]'::jsonb)
              AND questions_error IS NULL
            ORDER BY created_at, id
            LIMIT 1
            """
        )
        return cur.fetchone()


def fail_exam_reading(conn: Any, assignment_id: Any, message: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.assignments SET questions_error = %s
            WHERE id = %s AND (parsed_questions IS NULL OR parsed_questions = '[]'::jsonb)
            """,
            (message, assignment_id),
        )
        return cur.rowcount == 1


def recover(conn: Any) -> int:
    """Bài đang chấm dở khi app tắt đột ngột quay lại hàng chờ, trừ khi đã hết lượt."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.submissions
            SET status = CASE WHEN attempts >= %(max)s THEN 'failed' ELSE 'submitted' END,
                error = CASE WHEN attempts >= %(max)s THEN %(message)s ELSE NULL END,
                updated_at = now()
            WHERE status = 'grading'
            """,
            {"max": MAX_ATTEMPTS, "message": INTERRUPTED_MESSAGE},
        )
        return cur.rowcount


def _close_attempt(conn: Any, submission_id: Any, attempts: int, changes: str, params: tuple) -> bool:
    """Chỉ ghi khi bài vẫn thuộc lượt chấm này, để lượt cũ không đè lượt mới."""
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE public.submissions SET {changes}, updated_at = now() "
            "WHERE id = %s AND status = 'grading' AND attempts = %s",
            (*params, submission_id, attempts),
        )
        return cur.rowcount == 1


def finish(conn: Any, submission_id: Any, attempts: int, result: dict, score: Decimal | None) -> bool:
    return _close_attempt(conn, submission_id, attempts,
                          "status = 'graded', result = %s, score = %s, error = NULL, graded_at = now()",
                          (Jsonb(result), score))


def fail(conn: Any, submission_id: Any, attempts: int, message: str) -> bool:
    return _close_attempt(conn, submission_id, attempts, "status = 'failed', error = %s", (message,))


def retry_later(conn: Any, submission_id: Any, attempts: int) -> bool:
    return _close_attempt(conn, submission_id, attempts, "status = 'submitted'", ())


def release(conn: Any, submission_id: Any, attempts: int) -> bool:
    """App đang tắt: trả bài lại và không tính lượt này."""
    return _close_attempt(conn, submission_id, attempts, "status = 'submitted', attempts = attempts - 1", ())


# --- Vòng lặp --------------------------------------------------------------------------------

async def _in_database(operation, *args):
    def run():
        with get_conn() as conn:
            value = operation(conn, *args)
            conn.commit()
            return value
    return await asyncio.to_thread(run)


async def _claim() -> dict[str, Any] | None:
    claim = asyncio.ensure_future(_in_database(claim_next))
    try:
        return await asyncio.shield(claim)
    except asyncio.CancelledError:
        # Thread vẫn nhận xong bài sau khi bị hủy, nên phải trả bài lại.
        if job := await claim:
            await _in_database(release, job["id"], job["attempts"])
        raise


async def _save(operation, *args) -> bool:
    """Kết quả chấm tốn một lượt AI, nên thử ghi lại vài lần nếu database chập chờn."""
    for delay in (1.0, 3.0, None):
        try:
            return await _in_database(operation, *args)
        except Exception as exc:
            event("grading.database_error", level=logging.WARNING, error_type=type(exc).__name__)
            if delay is None:
                raise
            await asyncio.sleep(delay)
    return False


async def _wait(seconds: float, *signals: asyncio.Event) -> None:
    waiters = [asyncio.ensure_future(signal.wait()) for signal in signals]
    try:
        await asyncio.wait(waiters, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()


async def _load_file(file_key: str, *, missing_message: str = MISSING_FILE_MESSAGE) -> bytes:
    try:
        data, _ = await asyncio.to_thread(storage_service.get_object_bytes, file_key)
        return data
    except FileNotFoundError as exc:
        raise _MissingFileError(missing_message) from exc
    except Exception as exc:
        raise _StorageReadError("Không thể đọc tệp từ kho lưu trữ.") from exc


def _failure(exc: Exception) -> tuple[bool, str]:
    """(có nên thử lại, thông báo cho giáo viên không kèm chi tiết nội bộ)."""
    if isinstance(exc, (GradingOutputError, AnswerReaderError)):
        return True, OUTPUT_MESSAGE
    if isinstance(exc, _MissingFileError):
        return False, str(exc)
    if isinstance(exc, FileNotFoundError):
        return False, MISSING_FILE_MESSAGE
    if isinstance(exc, _StorageReadError):
        return True, STORAGE_MESSAGE
    if isinstance(exc, PaperFileError):
        return False, str(exc) or PDF_ERROR_MESSAGE
    if isinstance(exc, pdfium.PdfiumError):
        return False, PDF_ERROR_MESSAGE
    if isinstance(exc, httpx.HTTPStatusError):
        temporary = exc.response.status_code == 429 or exc.response.status_code >= 500
        return temporary, BUSY_MESSAGE if temporary else UNEXPECTED_MESSAGE
    if isinstance(exc, httpx.TransportError):
        return True, BUSY_MESSAGE
    return False, UNEXPECTED_MESSAGE


async def _read_exam_questions(job: dict[str, Any], exam_parts: list[dict], settings, client: httpx.AsyncClient) -> Any:
    """Tách câu hỏi từ đề (và đáp án nếu có) rồi lưu dùng chung cho cả lớp."""
    answer_key_parts = None
    if (job.get("answer_key_key") or "").strip():
        answer_key_bytes = await _load_file(job["answer_key_key"].strip(), missing_message=MISSING_ANSWER_KEY_MESSAGE)
        answer_key_parts = await pdf_parts(
            answer_key_bytes, "dap-an.pdf", "Đáp án giáo viên", error_message=ANSWER_KEY_PDF_ERROR)
    questions = await read_exam(client, settings, exam=exam_parts, answer_key=answer_key_parts)
    return await _save(save_parsed_questions, job["assignment_id"], questions)


async def _read_unread_exam(job: dict[str, Any], attempt: int, client: httpx.AsyncClient) -> float:
    """Đọc trước một đề. Trả số giây nên nghỉ trước việc tiếp theo."""
    try:
        with log_step("grading.exam_read", attempt=attempt), track_ai(job["created_by"], "grading"):
            exam_bytes = await _load_file(job["exam_key"], missing_message=MISSING_EXAM_MESSAGE)
            exam_parts = await pdf_parts(exam_bytes, "de-kiem-tra.pdf", "Đề kiểm tra", error_message=EXAM_PDF_ERROR)
            await _read_exam_questions(job, exam_parts, get_settings(), client)
        return 0.0
    except Exception as exc:
        temporary, _ = _failure(exc)
        if temporary and attempt < MAX_ATTEMPTS:
            return RETRY_DELAYS[min(attempt, len(RETRY_DELAYS)) - 1]
        # Hai lỗi này nói rõ tệp nào hỏng; các lỗi khác chỉ cần giáo viên cho đọc lại.
        message = str(exc) if isinstance(exc, (_MissingFileError, PaperFileError)) else EXAM_READ_MESSAGE
        await _save(fail_exam_reading, job["assignment_id"], message)
        return 0.0


async def _grade_exam_submission(job: dict[str, Any], settings, client: httpx.AsyncClient) -> dict[str, Any]:
    exam_bytes = await _load_file(job["exam_key"], missing_message=MISSING_EXAM_MESSAGE)
    parsed = job.get("parsed_questions")
    pdf_bytes = await _load_file(job["file_key"], missing_message=MISSING_FILE_MESSAGE)

    exam_parts = await pdf_parts(exam_bytes, "de-kiem-tra.pdf", "Đề kiểm tra", error_message=EXAM_PDF_ERROR)
    if not parsed:
        parsed = await _read_exam_questions(job, exam_parts, settings, client)

    assignment = {"parsed_questions": parsed, "grade_level": job["grade_level"]}
    return await grade_paper_exam(assignment, pdf_bytes, exam_bytes, settings, client, exam_parts=exam_parts)


async def _grade(job: dict[str, Any], client: httpx.AsyncClient) -> float:
    """Chấm một bài đã nhận. Trả số giây nên nghỉ trước bài tiếp theo."""
    submission_id, attempts = job["id"], job["attempts"]
    try:
        try:
            with log_step("grading.submission", attempt=attempts, mode=job.get("mode"), kind=job.get("kind")), track_ai(job["created_by"], "grading"):
                settings = get_settings()
                if job.get("mode") == "paper" and job.get("kind") == "exam":
                    result = await _grade_exam_submission(job, settings, client)
                elif job.get("mode") == "paper":
                    pdf_bytes = await _load_file(job["file_key"], missing_message=MISSING_FILE_MESSAGE)
                    assignment = {"paper": job["paper"], "grade_level": job["grade_level"]}
                    result = await grade_paper_practice(assignment, pdf_bytes, settings, client)
                else:
                    result = await grade_online(job, job, settings, client)
        except Exception as exc:
            temporary, message = _failure(exc)
            if temporary and attempts < MAX_ATTEMPTS:
                await _save(retry_later, submission_id, attempts)
                return RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]
            await _save(fail, submission_id, attempts, message)
            return 0.0
        # Giữ tên model để sau này so được độ chính xác giữa các model.
        result = {**result, "model": settings.assessment_model}
        saved = await _save(finish, submission_id, attempts, result, suggest_score(result))
        event("grading.saved", saved=saved)
        return 0.0
    except asyncio.CancelledError:
        await _in_database(release, submission_id, attempts)
        raise


async def run_worker(stop: asyncio.Event) -> None:
    global _loop, _wake
    signal = asyncio.Event()
    _loop, _wake = asyncio.get_running_loop(), signal
    recovered = False
    exam_attempts: dict[Any, int] = {}
    try:
        async with httpx.AsyncClient(timeout=GEMINI_TIMEOUT) as client:
            while not stop.is_set():
                signal.clear()  # xóa trước khi tìm bài, để không bỏ lỡ bài nộp trong lúc tìm
                try:
                    if not recovered:
                        event("grading.recovered", submissions=await _in_database(recover))
                        recovered = True
                    job = await _claim()
                    if job is None:
                        exam = await _in_database(next_unread_exam)
                        if exam is None:
                            exam_attempts.clear()
                            await _wait(IDLE_SECONDS, signal, stop)
                            continue
                        attempt = exam_attempts[exam["assignment_id"]] = exam_attempts.get(exam["assignment_id"], 0) + 1
                        with bind_log_context(assignment_id=str(exam["assignment_id"])):
                            delay = await _read_unread_exam(exam, attempt, client)
                        if delay:
                            await _wait(delay, signal, stop)  # có bài mới nộp thì chấm trước
                        continue
                    with bind_log_context(submission_id=str(job["id"])):
                        delay = await _grade(job, client)
                except Exception as exc:  # database lỗi: nghỉ rồi thử tiếp, không để worker chết
                    event("grading.worker_error", level=logging.ERROR, error_type=type(exc).__name__)
                    recovered = False  # bài đang giữ dở, nếu có, cần được trả về hàng chờ
                    delay = DATABASE_RETRY_SECONDS
                if delay:
                    await _wait(delay, stop)
    finally:
        if _wake is signal:
            _loop, _wake = None, None

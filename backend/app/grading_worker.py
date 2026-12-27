"""Hàng chờ chấm bài nộp (bài online và bài giấy của đề luyện), dùng chính bảng submissions làm hàng chờ.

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
from app.agents.submission_grader import GradingOutputError
from app.ai_usage import track_ai
from app.config import get_settings
from app.db import get_conn
from app.observability import bind_log_context, event, log_step
from app.storage import storage_service
from app.submission_grading import PaperFileError, grade_online, grade_paper_practice, suggest_score

MAX_ATTEMPTS = 3
IDLE_SECONDS = 5.0
DATABASE_RETRY_SECONDS = 10.0
RETRY_DELAYS = (15.0, 60.0)  # chờ sau lần lỗi thứ nhất, thứ hai
GEMINI_TIMEOUT = httpx.Timeout(connect=30, read=600, write=60, pool=30)

BUSY_MESSAGE = "Dịch vụ AI đang quá tải hoặc không phản hồi. Hãy bấm Chấm lại sau ít phút."
OUTPUT_MESSAGE = "AI chưa trả được kết quả chấm hợp lệ. Hãy bấm Chấm lại."
MISSING_FILE_MESSAGE = "Không tìm thấy tệp bài làm. Hãy kiểm tra lại với học sinh."
STORAGE_MESSAGE = "Không thể đọc tệp bài làm lúc này. Hãy bấm Chấm lại sau ít phút."
PDF_ERROR_MESSAGE = "Không mở được tệp PDF bài làm. Hãy kiểm tra lại tệp với học sinh."
INTERRUPTED_MESSAGE = "Việc chấm bị gián đoạn nhiều lần. Hãy bấm Chấm lại."
UNEXPECTED_MESSAGE = "Không chấm được bài này do lỗi hệ thống. Hãy bấm Chấm lại hoặc báo quản trị viên."


class _StorageReadError(RuntimeError):
    """Lỗi tạm thời khi đọc tệp từ kho lưu trữ."""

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
                      AND a2.kind = 'practice'
                      AND s.file_key IS NOT NULL
                      AND btrim(s.file_key) <> ''
                    )
                  )
                ORDER BY s.submitted_at, s.id
                LIMIT 1
                FOR UPDATE OF s SKIP LOCKED
              )
            RETURNING sub.id, sub.attempts, sub.mode, sub.answers, sub.file_key,
                      a.kind, a.created_by, a.paper, c.grade_level
            """
        )
        return cur.fetchone()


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


async def _load_paper_file(file_key: str) -> bytes:
    try:
        data, _ = await asyncio.to_thread(storage_service.get_object_bytes, file_key)
        return data
    except FileNotFoundError:
        raise
    except Exception as exc:
        raise _StorageReadError("Không thể đọc tệp bài làm.") from exc


def _failure(exc: Exception) -> tuple[bool, str]:
    """(có nên thử lại, thông báo cho giáo viên không kèm chi tiết nội bộ)."""
    if isinstance(exc, (GradingOutputError, AnswerReaderError)):
        return True, OUTPUT_MESSAGE
    if isinstance(exc, FileNotFoundError):
        return False, MISSING_FILE_MESSAGE
    if isinstance(exc, _StorageReadError):
        return True, STORAGE_MESSAGE
    if isinstance(exc, (PaperFileError, pdfium.PdfiumError)):
        return False, PDF_ERROR_MESSAGE
    if isinstance(exc, httpx.HTTPStatusError):
        temporary = exc.response.status_code == 429 or exc.response.status_code >= 500
        return temporary, BUSY_MESSAGE if temporary else UNEXPECTED_MESSAGE
    if isinstance(exc, httpx.TransportError):
        return True, BUSY_MESSAGE
    return False, UNEXPECTED_MESSAGE


async def _grade(job: dict[str, Any], client: httpx.AsyncClient) -> float:
    """Chấm một bài đã nhận. Trả số giây nên nghỉ trước bài tiếp theo."""
    submission_id, attempts = job["id"], job["attempts"]
    try:
        try:
            with log_step("grading.submission", attempt=attempts, mode=job.get("mode")), track_ai(job["created_by"], "grading"):
                if job.get("mode") == "paper":
                    pdf_bytes = await _load_paper_file(job["file_key"])
                    assignment = {"paper": job["paper"], "grade_level": job["grade_level"]}
                    result = await grade_paper_practice(assignment, pdf_bytes, get_settings(), client)
                else:
                    result = await grade_online(job, job, get_settings(), client)
        except Exception as exc:
            temporary, message = _failure(exc)
            if temporary and attempts < MAX_ATTEMPTS:
                await _save(retry_later, submission_id, attempts)
                return RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]
            await _save(fail, submission_id, attempts, message)
            return 0.0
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
                        await _wait(IDLE_SECONDS, signal, stop)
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

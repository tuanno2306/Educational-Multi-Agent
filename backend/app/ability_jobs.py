"""Hàng chờ trong bộ nhớ để đề xuất điều chỉnh điểm năng lực sau khi giáo viên công bố bài.

Chạy một việc một lúc trong tiến trình backend, luôn nhường hàng chờ chấm bài (`submissions`).
Vì hàng chờ nằm trong bộ nhớ, các việc chưa chạy sẽ mất khi tiến trình khởi động lại;
giáo viên có thể bấm chạy lại qua endpoint `POST /api/assignments/submissions/{id}/propose-abilities`.
"""

import asyncio
from collections import deque
from collections.abc import Iterable
from contextlib import suppress
from decimal import ROUND_HALF_UP, Decimal
import logging
import threading
import time
from typing import Any
from uuid import UUID

import httpx
import psycopg
from psycopg.types.json import Jsonb

from app.agents.ability_advisor import AbilityOutputError, AbilityProposal, propose_changes
from app.ai_usage import track_ai
from app.config import get_settings
from app.db import get_conn
from app.learning_profile import build_learning_profile
from app.next_plan import planning_input
from app.observability import bind_log_context, event, log_step

MAX_ATTEMPTS = 3
IDLE_SECONDS = 5.0
RETRY_DELAYS = (15.0, 60.0)
GRADING_WAIT_POLL_SECONDS = 3.0
GRADING_WAIT_MAX_SECONDS = 600.0
GEMINI_TIMEOUT = httpx.Timeout(connect=30, read=600, write=60, pool=30)
TWO_PLACES = Decimal("0.01")

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_wake: asyncio.Event | None = None
_queue: deque[tuple[UUID, UUID | None]] = deque()
_queued_ids: set[UUID] = set()


def _normalize_uuid(value: UUID | str | None) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    return UUID(str(value))


def is_running() -> bool:
    loop, signal = _loop, _wake
    return loop is not None and signal is not None and not loop.is_closed()


def enqueue(submission_ids: Iterable[UUID | str], requested_by: UUID | str | None) -> bool:
    """Xếp bài đã công bố vào hàng chờ. Gọi được từ thread bất kỳ; không bao giờ ném lỗi."""
    try:
        requester = _normalize_uuid(requested_by)
        with _lock:
            loop, signal = _loop, _wake
            if loop is None or signal is None or loop.is_closed():
                return False
            added = False
            for raw_id in submission_ids:
                sid = _normalize_uuid(raw_id)
                if sid is None or sid in _queued_ids:
                    continue
                _queue.append((sid, requester))
                _queued_ids.add(sid)
                added = True
        if added:
            try:
                loop.call_soon_threadsafe(signal.set)
            except RuntimeError:
                return False
        return True
    except Exception as exc:
        event("ability.enqueue_error", level=logging.WARNING, error_type=type(exc).__name__)
        return False


def _pop_next() -> tuple[UUID, UUID | None] | None:
    with _lock:
        if not _queue:
            return None
        sid, requester = _queue.popleft()
        _queued_ids.discard(sid)
        return sid, requester


# --- Database: mỗi hàm là một giao dịch ngắn -------------------------------------------------

def _round_score(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _read_scores(cur: Any, profile_id: UUID) -> dict[str, Decimal]:
    cur.execute(
        """
        SELECT ad.code, sas.score
        FROM public.student_ability_scores sas
        JOIN public.ability_dimensions ad ON ad.id = sas.dimension_id
        WHERE sas.student_profile_id = %s
        """,
        (profile_id,),
    )
    return {row["code"]: _round_score(row["score"]) for row in cur.fetchall()}


def _has_pending_grading(conn: Any) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT EXISTS (
              SELECT 1 FROM public.submissions
              WHERE status IN ('submitted', 'grading')
            ) AS busy
            """
        )
        return bool(cur.fetchone()["busy"])


def _load_job_context(conn: Any, submission_id: UUID) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT sub.id, sub.assignment_id, sub.student_id, sub.status, sub.result,
                   a.kind, a.paper, a.parsed_questions,
                   (SELECT sp.id FROM public.student_profiles sp
                    WHERE sp.student_id = st.id
                    ORDER BY sp.created_at DESC, sp.id LIMIT 1) AS profile_id
            FROM public.submissions sub
            JOIN public.assignments a ON a.id = sub.assignment_id
            JOIN public.students st ON st.id = sub.student_id
            WHERE sub.id = %s
            """,
            (submission_id,),
        )
        submission = cur.fetchone()
        if submission is None or submission["status"] != "published":
            return None
        profile_id = submission.get("profile_id")
        if profile_id is None:
            return None

        cur.execute(
            "SELECT status FROM public.ability_proposals WHERE submission_id = %s",
            (submission_id,),
        )
        existing = cur.fetchone()
        if existing is not None and existing["status"] != "pending":
            return None

        cur.execute(
            "SELECT * FROM public.v_student_assessment_context WHERE student_profile_id = %s",
            (profile_id,),
        )
        profile_row = cur.fetchone()
        if profile_row is None:
            return None

        scores_before = _read_scores(cur, profile_id)
        return {
            "submission": submission,
            "profile_id": profile_id,
            "profile_row": profile_row,
            "scores_before": scores_before,
        }


def _save_proposal(
    conn: Any,
    submission_id: UUID,
    profile_id: UUID,
    expected_result: Any,
    scores_before: dict[str, Decimal],
    proposal: AbilityProposal,
) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, status, result FROM public.submissions WHERE id = %s FOR UPDATE",
            (submission_id,),
        )
        locked = cur.fetchone()
        if locked is None or locked["status"] != "published" or locked["result"] != expected_result:
            return "stale_submission"

        cur.execute(
            "SELECT id FROM public.student_profiles WHERE id = %s FOR UPDATE",
            (profile_id,),
        )
        if cur.fetchone() is None:
            return "missing_profile"

        scores_now = _read_scores(cur, profile_id)
        if scores_now != scores_before:
            return "scores_changed"

        if not proposal.changes:
            cur.execute(
                "DELETE FROM public.ability_proposals WHERE submission_id = %s AND status = 'pending'",
                (submission_id,),
            )
            return "cleared"

        changes_payload: list[dict[str, Any]] = []
        for change in proposal.changes:
            db_score = scores_now.get(change.dimension_code)
            if db_score is None or db_score != _round_score(change.current_score):
                return "scores_changed"
            changes_payload.append(
                {
                    "dimension_code": change.dimension_code,
                    "current_score": float(db_score),
                    "proposed_score": change.proposed_score,
                    "reason": change.reason,
                    "evidence_question_ids": list(change.evidence_question_ids),
                }
            )

        cur.execute(
            """
            INSERT INTO public.ability_proposals
              (profile_id, submission_id, status, changes, summary)
            VALUES (%s, %s, 'pending', %s::jsonb, %s)
            ON CONFLICT (submission_id) DO UPDATE SET
              profile_id = EXCLUDED.profile_id,
              changes = EXCLUDED.changes,
              summary = EXCLUDED.summary,
              created_at = now()
            WHERE public.ability_proposals.status = 'pending'
            RETURNING id
            """,
            (profile_id, submission_id, Jsonb(changes_payload), proposal.summary),
        )
        return "saved" if cur.fetchone() is not None else "already_decided"


# --- Vòng lặp --------------------------------------------------------------------------------

async def _in_database(operation, *args):
    def run():
        with get_conn() as conn:
            value = operation(conn, *args)
            conn.commit()
            return value

    return await asyncio.to_thread(run)


async def _wait(seconds: float, *signals: asyncio.Event) -> None:
    waiters = [asyncio.ensure_future(signal.wait()) for signal in signals]
    try:
        await asyncio.wait(waiters, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()


async def _run_until_stop(coro, stop: asyncio.Event):
    task = asyncio.ensure_future(coro)
    stopper = asyncio.ensure_future(stop.wait())
    try:
        done, _ = await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return task.result()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        return None
    except asyncio.CancelledError:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        raise
    finally:
        stopper.cancel()


def _is_temporary_error(exc: Exception) -> bool:
    if isinstance(exc, AbilityOutputError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
        return True
    return False


async def _wait_for_grading(stop: asyncio.Event) -> None:
    deadline = time.monotonic() + GRADING_WAIT_MAX_SECONDS
    while not stop.is_set():
        if not await _in_database(_has_pending_grading):
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            event("ability.grading_wait_timeout")
            return
        await _wait(min(GRADING_WAIT_POLL_SECONDS, remaining), stop)


async def _process_submission(
    submission_id: UUID,
    requested_by: UUID | None,
    client: httpx.AsyncClient,
    stop: asyncio.Event,
) -> None:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if stop.is_set():
            return
        try:
            await _wait_for_grading(stop)
            if stop.is_set():
                return

            context = await _in_database(_load_job_context, submission_id)
            if context is None:
                event("ability.proposal_skipped", reason="not_eligible")
                return

            submission = context["submission"]
            settings = get_settings()
            profile_context = build_learning_profile(context["profile_row"], settings)
            questions, assessed, _ = planning_input(submission)

            with log_step("ability.propose", attempt=attempt), track_ai(requested_by, "ability"):
                proposal = await _run_until_stop(
                    propose_changes(
                        client,
                        settings,
                        profile_context=profile_context,
                        questions=questions,
                        assessed=assessed,
                    ),
                    stop,
                )
            if proposal is None or stop.is_set():
                return

            outcome = await _in_database(
                _save_proposal,
                submission_id,
                context["profile_id"],
                submission["result"],
                context["scores_before"],
                proposal,
            )
            if outcome in ("saved", "cleared"):
                event("ability.proposal_saved", outcome=outcome, changes=len(proposal.changes))
            else:
                event("ability.proposal_skipped", reason=outcome)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            temporary = _is_temporary_error(exc)
            will_retry = temporary and attempt < MAX_ATTEMPTS
            event(
                "ability.job_error",
                level=logging.WARNING if will_retry else logging.ERROR,
                attempt=attempt,
                error_type=type(exc).__name__,
                temporary=temporary,
                will_retry=will_retry,
            )
            if not will_retry:
                return
            delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS)) - 1]
            await _wait(delay, stop)


async def run_worker(stop: asyncio.Event) -> None:
    global _loop, _wake
    signal = asyncio.Event()
    loop = asyncio.get_running_loop()
    with _lock:
        _loop, _wake = loop, signal
    try:
        async with httpx.AsyncClient(timeout=GEMINI_TIMEOUT) as client:
            while not stop.is_set():
                signal.clear()
                job = _pop_next()
                if job is None:
                    await _wait(IDLE_SECONDS, signal, stop)
                    continue
                submission_id, requested_by = job
                with bind_log_context(submission_id=str(submission_id)):
                    await _process_submission(submission_id, requested_by, client, stop)
    finally:
        with _lock:
            if _wake is signal:
                _loop, _wake = None, None
                _queue.clear()
                _queued_ids.clear()

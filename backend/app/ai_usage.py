from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import threading
import time
from typing import Any, Iterator
from uuid import UUID

from app import db

logger = logging.getLogger("eduagent")

MAX_PENDING_WRITES = 1000

_DEFAULT_GET_CONN = db.get_conn
get_conn = db.get_conn

_usage_context: ContextVar[tuple[UUID | None, str]] = ContextVar(
    "ai_usage_context",
    default=(None, "unknown"),
)

_lock = threading.Lock()
_idle = threading.Condition(_lock)
_executor: ThreadPoolExecutor | None = None
_pending = 0


def _normalize_user_id(user_id: UUID | str | None) -> UUID | None:
    if user_id is None:
        return None
    if isinstance(user_id, UUID):
        return user_id
    try:
        return UUID(str(user_id))
    except (TypeError, ValueError):
        return None


def _non_neg_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed >= 0 else 0


def _is_db_ready() -> bool:
    return (
        db._pool is not None
        or get_conn is not _DEFAULT_GET_CONN
        or db.get_conn is not _DEFAULT_GET_CONN
    )


@contextmanager
def track_ai(user_id: UUID | str | None, feature: str) -> Iterator[None]:
    clean_feature = (feature or "").strip() or "unknown"
    token = _usage_context.set((_normalize_user_id(user_id), clean_feature))
    try:
        yield
    finally:
        _usage_context.reset(token)


def _write_row(row: tuple[Any, ...], conn_factory: Any) -> None:
    global _pending
    try:
        if conn_factory is _DEFAULT_GET_CONN and db._pool is None:
            return
        with conn_factory() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.ai_usage
                  (user_id, feature, model, status, prompt_tokens, completion_tokens, total_tokens, attempts)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                row,
            )
            conn.commit()
    except Exception as exc:
        logger.warning("Không thể ghi lượt dùng AI vào cơ sở dữ liệu: %s", type(exc).__name__)
    finally:
        with _idle:
            _pending -= 1
            if _pending == 0:
                _idle.notify_all()


def record_usage(
    model: str,
    status: str,
    usage: dict[str, Any] | None = None,
    attempts: int = 1,
) -> None:
    global _executor, _pending
    try:
        if not _is_db_ready():
            return

        user_id, feature = _usage_context.get()
        clean_model = str(model or "").strip() or "unknown"
        clean_status = "ok" if status == "ok" else "error"
        usage_map = usage if isinstance(usage, dict) else {}
        row = (
            user_id,
            feature,
            clean_model,
            clean_status,
            _non_neg_int(usage_map.get("prompt_tokens")),
            _non_neg_int(usage_map.get("completion_tokens")),
            _non_neg_int(usage_map.get("total_tokens")),
            max(1, _non_neg_int(attempts)),
        )
        conn_factory = get_conn if get_conn is not _DEFAULT_GET_CONN else db.get_conn

        dropped = False
        with _lock:
            if _pending >= MAX_PENDING_WRITES:
                dropped = True
            else:
                if _executor is None:
                    _executor = ThreadPoolExecutor(
                        max_workers=1,
                        thread_name_prefix="ai-usage",
                    )
                _pending += 1
                try:
                    _executor.submit(_write_row, row, conn_factory)
                except Exception as exc:
                    _pending -= 1
                    if _pending == 0:
                        _idle.notify_all()
                    logger.warning(
                        "Không thể xếp hàng ghi lượt dùng AI: %s", type(exc).__name__
                    )
                    return

        if dropped:
            logger.warning(
                "Hàng chờ ghi lượt dùng AI đã đầy (%s mục); bỏ qua bản ghi mới.",
                MAX_PENDING_WRITES,
            )
    except Exception as exc:
        logger.warning("Không thể ghi lượt dùng AI: %s", type(exc).__name__)


def flush(timeout: float | None = 5.0) -> bool:
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
    with _idle:
        while _pending > 0:
            if deadline is None:
                _idle.wait()
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                _idle.wait(remaining)
        return True

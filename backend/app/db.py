from contextlib import contextmanager
from typing import Any, Iterator

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

_pool: ConnectionPool | None = None


def init_pool() -> ConnectionPool:
    global _pool
    if _pool is not None:
        return _pool

    settings = get_settings()
    if not settings.supabase_db_url:
        raise RuntimeError("SUPABASE_DB_URL chưa được cấu hình trong file .env")

    _pool = ConnectionPool(
        conninfo=settings.supabase_db_url,
        min_size=1,
        max_size=10,
        open=True,
        kwargs={"row_factory": dict_row, "autocommit": False},
    )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def get_conn() -> Iterator[Any]:
    pool = init_pool()
    with pool.connection() as conn:
        yield conn


def check_db_health() -> tuple[bool, str]:
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                cur.fetchone()
        return True, "Kết nối Supabase PostgreSQL ổn định"
    except Exception as exc:
        return False, f"Lỗi kết nối Supabase DB: {exc}"

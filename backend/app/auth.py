from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import secrets
from typing import Any, Callable, Literal
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from fastapi import Depends, HTTPException, Request
from psycopg.rows import dict_row
from pydantic import BaseModel

from app.config import get_settings
from app.db import get_conn

COOKIE_NAME = "eduagent_session"
Role = Literal["admin", "teacher", "student"]
MIN_PASSWORD_LENGTH = 8

_hasher = PasswordHasher()


class User(BaseModel):
    id: UUID
    username: str
    full_name: str
    role: Role
    student_id: UUID | None = None
    must_change_password: bool


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    return _hasher.hash("eduagent-dummy-password-for-timing")


def _row_to_user(row: dict[str, Any]) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        full_name=row["full_name"],
        role=row["role"],
        student_id=row["student_id"],
        must_change_password=row["must_change_password"],
    )


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash or not isinstance(password_hash, str):
        return False
    try:
        return bool(_hasher.verify(password_hash, password))
    except (Argon2Error, TypeError, ValueError):
        return False


def authenticate(conn: Any, username: str, password: str) -> User | None:
    normalized = username.strip().lower()
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, username, full_name, role, student_id,
                   must_change_password, is_active, password_hash
            FROM public.users
            WHERE username = %s
            """,
            (normalized,),
        )
        row = cur.fetchone()

    if row is None or not row["is_active"]:
        verify_password(_dummy_password_hash(), password)
        return None

    if not verify_password(row["password_hash"], password):
        return None

    if _hasher.check_needs_rehash(row["password_hash"]):
        new_hash = hash_password(password)
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.users
                SET password_hash = %s, updated_at = now()
                WHERE id = %s
                """,
                (new_hash, row["id"]),
            )

    return _row_to_user(row)


def create_session(conn: Any, user_id: UUID) -> str:
    token = secrets.token_urlsafe(32)
    token_hash = _hash_token(token)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=get_settings().session_hours)
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM public.sessions
            WHERE user_id = %s AND expires_at <= now()
            """,
            (user_id,),
        )
        cur.execute(
            """
            INSERT INTO public.sessions (token_hash, user_id, expires_at)
            VALUES (%s, %s, %s)
            """,
            (token_hash, user_id, expires_at),
        )
    return token


def delete_session(conn: Any, token: str) -> None:
    if not token:
        return
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM public.sessions WHERE token_hash = %s",
            (_hash_token(token),),
        )


def delete_user_sessions(
    conn: Any,
    user_id: UUID,
    except_token: str | None = None,
) -> None:
    with conn.cursor() as cur:
        if except_token:
            cur.execute(
                """
                DELETE FROM public.sessions
                WHERE user_id = %s AND token_hash <> %s
                """,
                (user_id, _hash_token(except_token)),
            )
        else:
            cur.execute(
                "DELETE FROM public.sessions WHERE user_id = %s",
                (user_id,),
            )


def authenticated_user(request: Request) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Hãy đăng nhập để tiếp tục.")

    token_hash = _hash_token(token)
    with get_conn() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT u.id, u.username, u.full_name, u.role, u.student_id, u.must_change_password
            FROM public.sessions s
            JOIN public.users u ON u.id = s.user_id
            WHERE s.token_hash = %s
              AND s.expires_at > now()
              AND u.is_active = true
            """,
            (token_hash,),
        )
        row = cur.fetchone()

    if row is None:
        raise HTTPException(status_code=401, detail="Hãy đăng nhập để tiếp tục.")
    return _row_to_user(row)


def current_user(user: User = Depends(authenticated_user)) -> User:
    if user.must_change_password:
        raise HTTPException(status_code=403, detail="Hãy đổi mật khẩu trước khi tiếp tục.")
    return user


def require_role(*roles: Role) -> Callable[..., User]:
    allowed = frozenset(roles)

    def _check_role(user: User = Depends(current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(
                status_code=403,
                detail="Tài khoản không có quyền dùng chức năng này.",
            )
        return user

    return _check_role


require_staff = require_role("teacher", "admin")
require_admin = require_role("admin")
require_student = require_role("student")

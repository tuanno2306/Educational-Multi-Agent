from collections import deque
import threading
import time
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from app.auth import (
    COOKIE_NAME,
    MIN_PASSWORD_LENGTH,
    User,
    authenticate,
    authenticated_user,
    create_session,
    delete_session,
    delete_user_sessions,
    hash_password,
    verify_password,
)
from app.config import get_settings
from app.db import get_conn

WINDOW_SECONDS = 15 * 60
MAX_PAIR_FAILURES = 5
MAX_IP_FAILURES = 100
INVALID_CREDENTIALS_DETAIL = "Tên đăng nhập hoặc mật khẩu không đúng."
RATE_LIMIT_DETAIL = "Đăng nhập sai quá nhiều lần. Hãy thử lại sau 15 phút."

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(..., max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class LoginRateLimiter:
    def __init__(
        self,
        *,
        window_seconds: float = WINDOW_SECONDS,
        max_pair_failures: int = MAX_PAIR_FAILURES,
        max_ip_failures: int = MAX_IP_FAILURES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window = window_seconds
        self._max_pair = max_pair_failures
        self._max_ip = max_ip_failures
        self._clock = clock
        self._lock = threading.Lock()
        self._pair_failures: dict[tuple[str, str], deque[float]] = {}
        self._ip_failures: dict[str, deque[float]] = {}
        self._last_sweep = clock()

    @staticmethod
    def _prune_deque(entries: deque[float], cutoff: float) -> None:
        while entries and entries[0] <= cutoff:
            entries.popleft()

    def _sweep_if_needed(self, now: float, cutoff: float) -> None:
        if (
            now - self._last_sweep < 60
            and len(self._pair_failures) + len(self._ip_failures) <= 1024
        ):
            return
        self._last_sweep = now
        for store in (self._pair_failures, self._ip_failures):
            stale_keys = []
            for key, entries in store.items():
                self._prune_deque(entries, cutoff)
                if not entries:
                    stale_keys.append(key)
            for key in stale_keys:
                del store[key]

    def is_limited(self, username: str, ip: str) -> bool:
        with self._lock:
            now = self._clock()
            cutoff = now - self._window
            self._sweep_if_needed(now, cutoff)

            pair_key = (username, ip)
            pair_entries = self._pair_failures.get(pair_key)
            if pair_entries is not None:
                self._prune_deque(pair_entries, cutoff)
                if not pair_entries:
                    del self._pair_failures[pair_key]
                elif len(pair_entries) >= self._max_pair:
                    return True

            ip_entries = self._ip_failures.get(ip)
            if ip_entries is not None:
                self._prune_deque(ip_entries, cutoff)
                if not ip_entries:
                    del self._ip_failures[ip]
                elif len(ip_entries) >= self._max_ip:
                    return True

            return False

    def record_failure(self, username: str, ip: str) -> None:
        with self._lock:
            now = self._clock()
            cutoff = now - self._window
            self._sweep_if_needed(now, cutoff)

            pair_key = (username, ip)
            pair_entries = self._pair_failures.setdefault(pair_key, deque())
            self._prune_deque(pair_entries, cutoff)
            pair_entries.append(now)

            ip_entries = self._ip_failures.setdefault(ip, deque())
            self._prune_deque(ip_entries, cutoff)
            ip_entries.append(now)

    def clear_pair(self, username: str, ip: str) -> None:
        with self._lock:
            self._pair_failures.pop((username, ip), None)

    def reset(self) -> None:
        with self._lock:
            self._pair_failures.clear()
            self._ip_failures.clear()
            self._last_sweep = self._clock()


login_limiter = LoginRateLimiter()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


@router.post("/login", response_model=User)
def login(payload: LoginRequest, request: Request, response: Response) -> User:
    normalized = payload.username.strip().lower()
    ip = _client_ip(request)
    if login_limiter.is_limited(normalized, ip):
        raise HTTPException(status_code=429, detail=RATE_LIMIT_DETAIL)

    if "\x00" in payload.username or "\x00" in payload.password:
        login_limiter.record_failure(normalized, ip)
        raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS_DETAIL)

    with get_conn() as conn:
        user = authenticate(conn, normalized, payload.password)
        if user is None:
            login_limiter.record_failure(normalized, ip)
            raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS_DETAIL)
        token = create_session(conn, user.id)
        conn.commit()

    login_limiter.clear_pair(normalized, ip)
    settings = get_settings()
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
        max_age=settings.session_hours * 3600,
    )
    return user


@router.post("/logout", status_code=204)
def logout(request: Request) -> Response:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        with get_conn() as conn:
            delete_session(conn, token)
            conn.commit()

    settings = get_settings()
    response = Response(status_code=204)
    response.delete_cookie(
        key=COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return response


@router.get("/me", response_model=User)
def me(user: User = Depends(authenticated_user)) -> User:
    return user


@router.post("/password", response_model=User)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    user: User = Depends(authenticated_user),
) -> User:
    ip = _client_ip(request)
    if login_limiter.is_limited(user.username, ip):
        raise HTTPException(status_code=429, detail=RATE_LIMIT_DETAIL)

    if len(payload.new_password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Mật khẩu mới phải có ít nhất {MIN_PASSWORD_LENGTH} ký tự.",
        )
    if len(payload.new_password) > 256:
        raise HTTPException(
            status_code=400,
            detail="Mật khẩu mới không được vượt quá 256 ký tự.",
        )
    if "\x00" in payload.new_password:
        raise HTTPException(
            status_code=400,
            detail="Mật khẩu mới không được chứa ký tự không hợp lệ.",
        )

    if (
        not payload.current_password
        or len(payload.current_password) > 256
        or "\x00" in payload.current_password
    ):
        login_limiter.record_failure(user.username, ip)
        raise HTTPException(status_code=400, detail="Mật khẩu hiện tại không đúng.")

    with get_conn() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT password_hash FROM public.users WHERE id = %s",
            (user.id,),
        )
        row = cur.fetchone()
        if row is None or not verify_password(row["password_hash"], payload.current_password):
            login_limiter.record_failure(user.username, ip)
            raise HTTPException(status_code=400, detail="Mật khẩu hiện tại không đúng.")

        if payload.new_password == payload.current_password:
            raise HTTPException(
                status_code=400,
                detail="Mật khẩu mới phải khác mật khẩu hiện tại.",
            )

        new_hash = hash_password(payload.new_password)
        cur.execute(
            """
            UPDATE public.users
            SET password_hash = %s,
                must_change_password = false,
                updated_at = now()
            WHERE id = %s
            RETURNING id, username, full_name, role, student_id, must_change_password
            """,
            (new_hash, user.id),
        )
        updated = cur.fetchone()
        delete_user_sessions(conn, user.id, except_token=request.cookies.get(COOKIE_NAME))
        conn.commit()

    login_limiter.clear_pair(user.username, ip)
    return User(**updated)

import re
from typing import Any
import unicodedata
from uuid import UUID

from fastapi import HTTPException
from psycopg import errors
from psycopg.rows import dict_row

from app.access import require_classroom
from app.auth import User, hash_password
from app.db import get_conn
from app.passwords import USERNAME_RE, generate_password

MAX_BULK_CREATE = 200
MAX_USERNAME_RETRIES = 20
BULK_ACCOUNTS_LOCK_KEY = 735412092


def _strip_vietnamese(text: str) -> str:
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", replaced)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _clean_code(code: str | None) -> str:
    if not code:
        return ""
    ascii_text = _strip_vietnamese(code.strip())
    replaced = re.sub(r"[^a-z0-9._-]+", "-", ascii_text)
    return replaced.lstrip("._-").rstrip("-")


def _clean_name(full_name: str) -> str:
    ascii_text = _strip_vietnamese(full_name.strip())
    return re.sub(r"[^a-z0-9]+", "", ascii_text)


def student_username(code: str | None, full_name: str, taken: set[str]) -> str:
    base = _clean_code(code) or _clean_name(full_name)
    if not base:
        base = "hs-student"
    elif len(base) < 3:
        base = f"hs-{base}"
    base = base[:64]

    candidate = base
    suffix_num = 2
    while candidate in taken or not USERNAME_RE.match(candidate):
        suffix = str(suffix_num)
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        suffix_num += 1
    taken.add(candidate)
    return candidate


def create_classroom_student_accounts(
    classroom_id: UUID,
    user: User,
) -> dict[str, Any]:
    with get_conn() as conn, conn.cursor(row_factory=dict_row) as cur:
        require_classroom(cur, user, classroom_id)
        cur.execute(
            """
            SELECT s.id, s.student_code, s.full_name, u.id AS user_id
            FROM public.students s
            LEFT JOIN public.users u ON u.student_id = s.id
            WHERE s.classroom_id = %s AND s.is_active = true
            ORDER BY s.student_code NULLS LAST, s.full_name, s.id
            """,
            (classroom_id,),
        )
        rows = cur.fetchall()

    pending = [row for row in rows if row["user_id"] is None]
    skipped = len(rows) - len(pending)

    if len(pending) > MAX_BULK_CREATE:
        raise HTTPException(
            400,
            f"Lớp có quá {MAX_BULK_CREATE} học sinh chưa có tài khoản; hãy xử lý theo từng nhóm nhỏ hơn.",
        )

    if not pending:
        return {"created": [], "skipped": skipped}

    # Băm argon2 ngoài transaction DB để không giữ kết nối hoặc khóa dòng lâu.
    prepared = []
    for student in pending:
        temp_password = generate_password()
        prepared.append((student, temp_password, hash_password(temp_password)))

    created: list[dict[str, Any]] = []
    extra_skipped = 0

    with get_conn() as conn:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (BULK_ACCOUNTS_LOCK_KEY,))
                require_classroom(cur, user, classroom_id)
                cur.execute("SELECT username FROM public.users")
                taken = {row["username"] for row in cur.fetchall()}

            for student, temp_password, pw_hash in prepared:
                username = student_username(student["student_code"], student["full_name"], taken)
                for _ in range(MAX_USERNAME_RETRIES):
                    try:
                        with conn.transaction():
                            with conn.cursor(row_factory=dict_row) as cur:
                                cur.execute(
                                    """
                                    INSERT INTO public.users
                                      (username, password_hash, full_name, role, student_id, is_active, must_change_password)
                                    VALUES (%s, %s, %s, 'student', %s, true, true)
                                    ON CONFLICT (student_id) DO NOTHING
                                    RETURNING id, username
                                    """,
                                    (username, pw_hash, student["full_name"], student["id"]),
                                )
                                inserted = cur.fetchone()
                        if inserted is not None:
                            created.append(
                                {
                                    "student_id": student["id"],
                                    "full_name": student["full_name"],
                                    "username": inserted["username"],
                                    "temporary_password": temp_password,
                                }
                            )
                        else:
                            extra_skipped += 1
                        break
                    except errors.UniqueViolation as exc:
                        if exc.diag.constraint_name == "users_username_key":
                            taken.add(username)
                            username = student_username(
                                student["student_code"], student["full_name"], taken
                            )
                            continue
                        raise
                else:
                    raise HTTPException(
                        409,
                        "Không thể tạo tên đăng nhập duy nhất cho học sinh. Hãy thử lại.",
                    )

    return {"created": created, "skipped": skipped + extra_skipped}

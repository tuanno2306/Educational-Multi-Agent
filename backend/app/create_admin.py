import argparse
import getpass
import re
import sys
from typing import Any
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from app.auth import MIN_PASSWORD_LENGTH, hash_password
from app.config import get_settings
from app.db import close_pool, get_conn
from app.migrate import is_local

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")


def _validate_identity(username: str, full_name: str) -> tuple[str, str]:
    normalized = username.strip().lower()
    cleaned_name = full_name.strip()
    if "\x00" in normalized or not USERNAME_RE.match(normalized):
        raise ValueError(
            "Tên đăng nhập phải dài 3–64 ký tự, chỉ gồm chữ thường, số và . _ - "
            "(bắt đầu bằng chữ hoặc số)."
        )
    if "\x00" in cleaned_name or not (1 <= len(cleaned_name) <= 160):
        raise ValueError("Họ tên phải có từ 1 đến 160 ký tự.")
    return normalized, cleaned_name


def _validate_password(password: str) -> None:
    if "\x00" in password or len(password) < MIN_PASSWORD_LENGTH or len(password) > 256:
        raise ValueError(
            f"Mật khẩu phải có từ {MIN_PASSWORD_LENGTH} đến 256 ký tự "
            "và không chứa ký tự không hợp lệ."
        )


def _database_host(url: str) -> str:
    try:
        params = conninfo_to_dict(url)
    except Exception:
        return "(không xác định)"
    host = params.get("host")
    return str(host) if host else "(không xác định)"


def create_admin(conn: Any, username: str, full_name: str, password: str) -> UUID:
    normalized, cleaned_name = _validate_identity(username, full_name)
    _validate_password(password)
    password_hash = hash_password(password)

    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                INSERT INTO public.users
                  (username, password_hash, full_name, role, must_change_password)
                VALUES (%s, %s, %s, 'admin', false)
                RETURNING id
                """,
                (normalized, password_hash, cleaned_name),
            )
            return cur.fetchone()["id"]
    except psycopg.errors.UniqueViolation as exc:
        raise ValueError(f"Tên đăng nhập '{normalized}' đã tồn tại.") from exc
    except psycopg.errors.CheckViolation as exc:
        raise ValueError("Thông tin tài khoản quản trị không hợp lệ.") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tạo tài khoản quản trị viên đầu tiên.")
    parser.add_argument("--username", required=True)
    parser.add_argument("--full-name", required=True)
    args = parser.parse_args(argv)

    db_url = get_settings().supabase_db_url
    if not db_url:
        print("SUPABASE_DB_URL chưa được cấu hình.", file=sys.stderr)
        return 1

    host = _database_host(db_url)
    print(f"Cơ sở dữ liệu đích (host): {host}")

    if not is_local(db_url):
        try:
            answer = input(
                "Cảnh báo: đây KHÔNG phải cơ sở dữ liệu cục bộ. Gõ 'yes' để tiếp tục: "
            )
        except (EOFError, KeyboardInterrupt):
            print("Đã hủy thao tác.", file=sys.stderr)
            return 1
        if answer.strip() != "yes":
            print("Đã hủy thao tác.", file=sys.stderr)
            return 1

    try:
        normalized, _ = _validate_identity(args.username, args.full_name)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        password = getpass.getpass("Mật khẩu: ")
        confirm = getpass.getpass("Nhập lại mật khẩu: ")
    except (EOFError, KeyboardInterrupt):
        print("Đã hủy thao tác.", file=sys.stderr)
        return 1

    if password != confirm:
        print("Hai lần nhập mật khẩu không khớp.", file=sys.stderr)
        return 1

    try:
        _validate_password(password)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    try:
        with get_conn() as conn:
            user_id = create_admin(conn, args.username, args.full_name, password)
            conn.commit()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"Không thể ghi vào cơ sở dữ liệu ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        close_pool()

    print(f"Đã tạo tài khoản admin '{normalized}' (id: {user_id}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

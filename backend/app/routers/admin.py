from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
import psycopg
from pydantic import BaseModel

from app.auth import User, delete_user_sessions, hash_password, require_admin
from app.db import get_conn
from app.passwords import USERNAME_RE, generate_password
from app.school_year import VN_TZ

router = APIRouter(prefix="/api/admin", tags=["admin"])

_USER_SELECT = """
SELECT u.id,
       u.username,
       u.full_name,
       u.role,
       u.is_active,
       u.must_change_password,
       u.created_at,
       u.student_id,
       c.name AS classroom_name,
       CASE WHEN u.role = 'teacher'
            THEN (SELECT COUNT(*)::int FROM public.classrooms tc WHERE tc.teacher_id = u.id)
            ELSE NULL
       END AS classroom_count
FROM public.users u
LEFT JOIN public.students s ON s.id = u.student_id
LEFT JOIN public.classrooms c ON c.id = s.classroom_id
"""


class CreateUserRequest(BaseModel):
    username: str
    full_name: str
    role: str


class UpdateUserRequest(BaseModel):
    full_name: str | None = None
    is_active: bool | None = None


class AssignClassroomTeacherRequest(BaseModel):
    teacher_id: UUID | None


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _validate_username(username: str) -> str:
    normalized = username.strip().lower()
    if "\x00" in normalized or not USERNAME_RE.match(normalized):
        raise HTTPException(
            400,
            "Tên đăng nhập phải dài 3–64 ký tự, chỉ gồm chữ thường, số và ký tự . _ - "
            "(bắt đầu bằng chữ hoặc số).",
        )
    return normalized


def _validate_full_name(full_name: str | None) -> str:
    if full_name is None or "\x00" in full_name:
        raise HTTPException(400, "Họ tên phải có từ 1 đến 160 ký tự.")
    cleaned = full_name.strip()
    if not (1 <= len(cleaned) <= 160):
        raise HTTPException(400, "Họ tên phải có từ 1 đến 160 ký tự.")
    return cleaned


def _fetch_user_item(cur: Any, user_id: UUID) -> dict[str, Any] | None:
    cur.execute(f"{_USER_SELECT} WHERE u.id = %s", (user_id,))
    return cur.fetchone()


@router.get("/overview")
def admin_overview():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT
              u.active_users_by_role,
              c.classrooms_total,
              c.classrooms_unassigned,
              s.students_total,
              s.students_without_account,
              s.students_without_classroom,
              d.documents_by_index_status
            FROM (
              SELECT jsonb_build_object(
                'admin', COUNT(*) FILTER (WHERE role = 'admin')::int,
                'teacher', COUNT(*) FILTER (WHERE role = 'teacher')::int,
                'student', COUNT(*) FILTER (WHERE role = 'student')::int
              ) AS active_users_by_role
              FROM public.users
              WHERE is_active = true
            ) u
            CROSS JOIN (
              SELECT COUNT(*)::int AS classrooms_total,
                     COUNT(*) FILTER (WHERE teacher_id IS NULL)::int AS classrooms_unassigned
              FROM public.classrooms
            ) c
            CROSS JOIN (
              SELECT COUNT(*)::int AS students_total,
                     COUNT(*) FILTER (WHERE st.classroom_id IS NOT NULL AND usr.id IS NULL)::int AS students_without_account,
                     COUNT(*) FILTER (WHERE st.classroom_id IS NULL)::int AS students_without_classroom
              FROM public.students st
              LEFT JOIN public.users usr ON usr.student_id = st.id
              WHERE st.is_active = true
            ) s
            CROSS JOIN (
              SELECT jsonb_build_object(
                'pending', COUNT(*) FILTER (WHERE di.status = 'pending')::int,
                'indexing', COUNT(*) FILTER (WHERE di.status = 'indexing')::int,
                'ready', COUNT(*) FILTER (WHERE di.status = 'ready')::int,
                'failed', COUNT(*) FILTER (WHERE di.status = 'failed')::int,
                'none', COUNT(*) FILTER (WHERE di.document_id IS NULL)::int
              ) AS documents_by_index_status
              FROM public.documents doc
              LEFT JOIN public.document_indexes di ON di.document_id = doc.id
            ) d
            """
        )
        return cur.fetchone()


@router.get("/usage")
def admin_usage(days: int = Query(default=30)):
    if days not in (7, 30, 90):
        raise HTTPException(400, "Khoảng thời gian chỉ chấp nhận 7, 30 hoặc 90 ngày.")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AS today")
        end_date = cur.fetchone()["today"]
        start_date = end_date - timedelta(days=days - 1)
        since_ts = datetime(start_date.year, start_date.month, start_date.day, tzinfo=VN_TZ)
        until_ts = datetime(end_date.year, end_date.month, end_date.day, tzinfo=VN_TZ) + timedelta(days=1)

        cur.execute(
            """
            SELECT COUNT(*)::bigint AS requests,
                   COUNT(*) FILTER (WHERE status = 'error')::bigint AS error_count,
                   COALESCE(SUM(prompt_tokens)::bigint, 0) AS prompt_tokens,
                   COALESCE(SUM(completion_tokens)::bigint, 0) AS completion_tokens,
                   COALESCE(SUM(total_tokens)::bigint, 0) AS total_tokens
            FROM public.ai_usage
            WHERE created_at >= %s AND created_at < %s
            """,
            (since_ts, until_ts),
        )
        totals = cur.fetchone()

        cur.execute(
            """
            WITH days AS (
              SELECT gs::date AS day
              FROM generate_series(%s::date, %s::date, interval '1 day') AS gs
            ),
            agg AS (
              SELECT (created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AS day,
                     COUNT(*)::bigint AS requests,
                     COUNT(*) FILTER (WHERE status = 'error')::bigint AS error_count,
                     COALESCE(SUM(total_tokens)::bigint, 0) AS total_tokens
              FROM public.ai_usage
              WHERE created_at >= %s AND created_at < %s
              GROUP BY 1
            )
            SELECT days.day,
                   COALESCE(agg.requests, 0)::bigint AS requests,
                   COALESCE(agg.error_count, 0)::bigint AS error_count,
                   COALESCE(agg.total_tokens, 0)::bigint AS total_tokens
            FROM days
            LEFT JOIN agg ON agg.day = days.day
            ORDER BY days.day ASC
            """,
            (start_date, end_date, since_ts, until_ts),
        )
        by_day = cur.fetchall()

        cur.execute(
            """
            SELECT a.user_id,
                   CASE WHEN a.user_id IS NULL THEN 'Tài khoản đã xóa'
                        ELSE COALESCE(u.full_name, 'Tài khoản đã xóa')
                   END AS full_name,
                   u.username,
                   u.role,
                   COUNT(*)::bigint AS requests,
                   COUNT(*) FILTER (WHERE a.status = 'error')::bigint AS error_count,
                   COALESCE(SUM(a.total_tokens)::bigint, 0) AS total_tokens
            FROM public.ai_usage a
            LEFT JOIN public.users u ON u.id = a.user_id
            WHERE a.created_at >= %s AND a.created_at < %s
            GROUP BY a.user_id, u.full_name, u.username, u.role
            ORDER BY total_tokens DESC, requests DESC, full_name ASC
            """,
            (since_ts, until_ts),
        )
        by_user = cur.fetchall()

        cur.execute(
            """
            SELECT feature,
                   COUNT(*)::bigint AS requests,
                   COUNT(*) FILTER (WHERE status = 'error')::bigint AS error_count,
                   COALESCE(SUM(total_tokens)::bigint, 0) AS total_tokens
            FROM public.ai_usage
            WHERE created_at >= %s AND created_at < %s
            GROUP BY feature
            ORDER BY total_tokens DESC, requests DESC, feature ASC
            """,
            (since_ts, until_ts),
        )
        by_feature = cur.fetchall()

    return {
        "days": days,
        "totals": totals,
        "by_day": by_day,
        "by_user": by_user,
        "by_feature": by_feature,
    }


@router.get("/users")
def list_users(
    role: str | None = None,
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    conditions: list[str] = []
    params: list[Any] = []

    cleaned_role = (role or "").strip()
    if cleaned_role:
        if cleaned_role not in ("admin", "teacher", "student"):
            raise HTTPException(400, "Vai trò lọc không hợp lệ.")
        conditions.append("u.role = %s")
        params.append(cleaned_role)

    cleaned_q = (q or "").strip()
    if cleaned_q:
        if "\x00" in cleaned_q:
            return {"items": [], "total": 0}
        pattern = f"%{_escape_like(cleaned_q)}%"
        conditions.append(r"(u.username ILIKE %s ESCAPE '\' OR u.full_name ILIKE %s ESCAPE '\')")
        params.extend([pattern, pattern])

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*)::int AS total FROM public.users u {where_sql}", params)
        total = cur.fetchone()["total"]
        cur.execute(
            f"""
            {_USER_SELECT}
            {where_sql}
            ORDER BY u.created_at DESC, u.id DESC
            LIMIT %s OFFSET %s
            """,
            [*params, limit, offset],
        )
        items = cur.fetchall()
    return {"items": items, "total": total}


@router.post("/users", status_code=201)
def create_user(payload: CreateUserRequest, response: Response):
    username = _validate_username(payload.username)
    full_name = _validate_full_name(payload.full_name)
    if payload.role == "student":
        raise HTTPException(
            400,
            "Chỉ được tạo tài khoản giáo viên hoặc quản trị viên tại đây; "
            "tài khoản học sinh được tạo theo lớp.",
        )
    if payload.role not in ("teacher", "admin"):
        raise HTTPException(400, "Vai trò chỉ chấp nhận 'teacher' hoặc 'admin'.")

    temp_password = generate_password()
    pw_hash = hash_password(temp_password)

    with get_conn() as conn, conn.cursor() as cur:
        try:
            cur.execute(
                """
                INSERT INTO public.users
                  (username, password_hash, full_name, role, is_active, must_change_password)
                VALUES (%s, %s, %s, %s, true, true)
                RETURNING id
                """,
                (username, pw_hash, full_name, payload.role),
            )
            user_id = cur.fetchone()["id"]
            user_item = _fetch_user_item(cur, user_id)
            conn.commit()
        except psycopg.errors.UniqueViolation as exc:
            conn.rollback()
            raise HTTPException(409, "Tên đăng nhập đã tồn tại.") from exc
        except psycopg.errors.CheckViolation as exc:
            conn.rollback()
            raise HTTPException(400, "Thông tin tài khoản không hợp lệ.") from exc

    response.headers["Cache-Control"] = "no-store"
    return {"user": user_item, "temporary_password": temp_password}


@router.patch("/users/{user_id}")
def update_user(
    user_id: UUID,
    payload: UpdateUserRequest,
    admin: User = Depends(require_admin),
):
    fields = payload.model_fields_set
    if not fields:
        raise HTTPException(400, "Không có thông tin cần cập nhật.")

    updates: list[str] = []
    params: list[Any] = []
    deactivating = False

    if "full_name" in fields:
        updates.append("full_name = %s")
        params.append(_validate_full_name(payload.full_name))

    if "is_active" in fields:
        if payload.is_active is None:
            raise HTTPException(400, "Trạng thái hoạt động không hợp lệ.")
        if payload.is_active is False and user_id == admin.id:
            raise HTTPException(409, "Không thể tự khóa tài khoản đang đăng nhập.")
        deactivating = payload.is_active is False
        updates.append("is_active = %s")
        params.append(payload.is_active)

    with get_conn() as conn, conn.cursor() as cur:
        active_admin_ids: set[UUID] = set()
        if deactivating:
            cur.execute(
                """
                SELECT id
                FROM public.users
                WHERE role = 'admin' AND is_active = true
                ORDER BY id
                FOR UPDATE
                """
            )
            active_admin_ids = {row["id"] for row in cur.fetchall()}

        cur.execute(
            "SELECT id, role, is_active FROM public.users WHERE id = %s FOR UPDATE",
            (user_id,),
        )
        target = cur.fetchone()
        if target is None:
            raise HTTPException(404, "Không tìm thấy tài khoản.")

        if deactivating and target["id"] in active_admin_ids and len(active_admin_ids) <= 1:
            raise HTTPException(409, "Không thể khóa quản trị viên hoạt động cuối cùng.")

        updates.append("updated_at = now()")
        cur.execute(
            f"UPDATE public.users SET {', '.join(updates)} WHERE id = %s",
            [*params, user_id],
        )
        if deactivating:
            delete_user_sessions(conn, user_id)
        updated = _fetch_user_item(cur, user_id)
        conn.commit()
    return updated


@router.post("/users/{user_id}/reset-password")
def reset_user_password(
    user_id: UUID,
    response: Response,
    admin: User = Depends(require_admin),
):
    if user_id == admin.id:
        raise HTTPException(
            400,
            "Không thể tự đặt lại mật khẩu của chính mình. Hãy dùng trang Đổi mật khẩu.",
        )

    temp_password = generate_password()
    pw_hash = hash_password(temp_password)

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM public.users WHERE id = %s FOR UPDATE", (user_id,))
        if cur.fetchone() is None:
            raise HTTPException(404, "Không tìm thấy tài khoản.")

        cur.execute(
            """
            UPDATE public.users
            SET password_hash = %s, must_change_password = true, updated_at = now()
            WHERE id = %s
            """,
            (pw_hash, user_id),
        )
        delete_user_sessions(conn, user_id)
        user_item = _fetch_user_item(cur, user_id)
        conn.commit()

    response.headers["Cache-Control"] = "no-store"
    return {"user": user_item, "temporary_password": temp_password}


@router.patch("/classrooms/{classroom_id}")
def assign_classroom_teacher(
    classroom_id: UUID,
    payload: AssignClassroomTeacherRequest,
):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM public.classrooms WHERE id = %s FOR UPDATE",
            (classroom_id,),
        )
        if cur.fetchone() is None:
            raise HTTPException(404, "Không tìm thấy lớp học.")

        if payload.teacher_id is not None:
            cur.execute(
                """
                SELECT id, role, is_active
                FROM public.users
                WHERE id = %s
                FOR SHARE
                """,
                (payload.teacher_id,),
            )
            teacher = cur.fetchone()
            if teacher is None or teacher["role"] != "teacher" or not teacher["is_active"]:
                raise HTTPException(
                    400,
                    "Người được phân công phải là giáo viên đang hoạt động.",
                )

        cur.execute(
            "UPDATE public.classrooms SET teacher_id = %s WHERE id = %s",
            (payload.teacher_id, classroom_id),
        )
        cur.execute(
            """
            SELECT c.id, c.name, c.grade_level, c.school_level, c.academic_year, c.created_at,
                   c.teacher_id, u.full_name AS teacher_name,
                   COUNT(s.id)::int AS student_count,
                   COUNT(s.id) FILTER (WHERE su.id IS NULL)::int AS students_without_account
            FROM public.classrooms c
            LEFT JOIN public.users u ON u.id = c.teacher_id
            LEFT JOIN public.students s ON s.classroom_id = c.id AND s.is_active = true
            LEFT JOIN public.users su ON su.student_id = s.id
            WHERE c.id = %s
            GROUP BY c.id, u.full_name
            """,
            (classroom_id,),
        )
        updated = cur.fetchone()
        conn.commit()
    return updated

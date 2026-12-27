import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg import errors

from app.ability_scores import apply_scores
from app.access import require_classroom, require_profile
from app.auth import User, delete_user_sessions, hash_password, require_staff
from app.db import get_conn
from app.passwords import generate_password
from app.schemas import ClassroomCreate, StudentCreate, TeacherProfileUpdate
from app.student_accounts import create_classroom_student_accounts

router = APIRouter(prefix="/api", tags=["classrooms"])
logger = logging.getLogger("eduagent")


@router.get("/ability-tree")
def get_active_ability_tree():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, tree_code, name_vi, subject, curriculum_standard,
                   grade_min, grade_max, scale_min, scale_max, total_score,
                   differentiation_bands, version
            FROM public.ability_trees
            WHERE is_active = true
            ORDER BY created_at DESC
            LIMIT 1
            """
        )
        tree = cur.fetchone()
        if not tree:
            raise HTTPException(status_code=404, detail="Chưa có dữ liệu ability_tree trên Supabase")

        cur.execute(
            """
            SELECT d.id, d.code, d.name_vi, d.name_en, d.description_vi, d.weight, d.display_order,
                   coalesce(
                     jsonb_agg(
                       jsonb_build_object(
                         'score', l.score,
                         'tier_code', l.tier_code,
                         'label_vi', l.label_vi,
                         'description_vi', l.description_vi,
                         'typical_errors', l.typical_errors
                       ) ORDER BY l.score
                     ) FILTER (WHERE l.id IS NOT NULL),
                     '[]'::jsonb
                   ) AS levels
            FROM public.ability_dimensions d
            LEFT JOIN public.ability_levels l ON l.dimension_id = d.id
            WHERE d.ability_tree_id = %s
            GROUP BY d.id
            ORDER BY d.display_order
            """,
            (tree["id"],),
        )
        tree["dimensions"] = cur.fetchall()
        return tree


@router.get("/classrooms")
def list_classrooms(user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        if user.role == "admin":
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
                GROUP BY c.id, u.full_name
                ORDER BY c.created_at DESC
                """
            )
        else:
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
                WHERE c.teacher_id = %s
                GROUP BY c.id, u.full_name
                ORDER BY c.created_at DESC
                """,
                (user.id,),
            )
        return {"items": cur.fetchall()}


@router.post("/classrooms", status_code=201)
def create_classroom(payload: ClassroomCreate, user: User = Depends(require_staff)):
    teacher_id = user.id if user.role == "teacher" else None
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.classrooms (teacher_id, name, grade_level, academic_year)
            VALUES (%s, %s, %s, %s)
            RETURNING id, teacher_id, name, grade_level, school_level, academic_year, created_at
            """,
            (teacher_id, payload.name, payload.grade_level, payload.academic_year),
        )
        row = cur.fetchone()
        conn.commit()
        return row


@router.get("/classrooms/{classroom_id}/students")
def list_classroom_students(classroom_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        require_classroom(cur, user, classroom_id)
        cur.execute(
            """
            SELECT v.*,
                   s.is_active,
                   u.username,
                   u.is_active AS account_active,
                   COALESCE(pp.cnt, 0)::int AS pending_proposals
            FROM public.v_student_assessment_context v
            JOIN public.students s ON s.id = v.student_id
            LEFT JOIN public.users u ON u.student_id = v.student_id
            LEFT JOIN LATERAL (
              SELECT COUNT(*)::int AS cnt
              FROM public.ability_proposals ap
              WHERE ap.profile_id = v.student_profile_id AND ap.status = 'pending'
            ) pp ON true
            WHERE v.classroom_id = %s
            ORDER BY v.student_code NULLS LAST, v.full_name
            """,
            (classroom_id,),
        )
        return {"items": cur.fetchall()}


@router.post("/classrooms/{classroom_id}/student-accounts")
def create_student_accounts(
    classroom_id: UUID,
    response: Response,
    user: User = Depends(require_staff),
):
    result = create_classroom_student_accounts(classroom_id, user)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/students/{student_id}/reset-password")
def reset_student_password(
    student_id: UUID,
    response: Response,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        if user.role == "admin":
            cur.execute(
                "SELECT id, full_name FROM public.students WHERE id = %s",
                (student_id,),
            )
        elif user.role == "teacher":
            cur.execute(
                """
                SELECT s.id, s.full_name
                FROM public.students s
                JOIN public.classrooms c ON c.id = s.classroom_id
                WHERE s.id = %s AND c.teacher_id = %s
                """,
                (student_id, user.id),
            )
        else:
            raise HTTPException(404, "Không tìm thấy học sinh.")

        student = cur.fetchone()
        if student is None:
            raise HTTPException(404, "Không tìm thấy học sinh.")

        cur.execute(
            "SELECT id, username FROM public.users WHERE student_id = %s",
            (student_id,),
        )
        account = cur.fetchone()
        if account is None:
            raise HTTPException(404, "Học sinh chưa có tài khoản đăng nhập.")

    temp_password = generate_password()
    pw_hash = hash_password(temp_password)

    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT id, username FROM public.users WHERE student_id = %s FOR UPDATE",
            (student_id,),
        )
        account = cur.fetchone()
        if account is None:
            raise HTTPException(404, "Học sinh chưa có tài khoản đăng nhập.")

        cur.execute(
            """
            UPDATE public.users
            SET password_hash = %s, must_change_password = true, updated_at = now()
            WHERE id = %s
            """,
            (pw_hash, account["id"]),
        )
        delete_user_sessions(conn, account["id"])
        conn.commit()

    response.headers["Cache-Control"] = "no-store"
    return {
        "student_id": student["id"],
        "full_name": student["full_name"],
        "username": account["username"],
        "temporary_password": temp_password,
    }


@router.post("/students", status_code=201)
def create_student(payload: StudentCreate, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        require_classroom(cur, user, payload.classroom_id)
        cur.execute(
            "SELECT id FROM public.ability_trees WHERE is_active = true ORDER BY created_at DESC LIMIT 1"
        )
        tree = cur.fetchone()
        if not tree:
            raise HTTPException(status_code=400, detail="Chưa có ability_tree đang kích hoạt")

        try:
            cur.execute(
                """
                INSERT INTO public.students (classroom_id, student_code, full_name, grade_level)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (payload.classroom_id, payload.student_code, payload.full_name, payload.grade_level),
            )
            student_id = cur.fetchone()["id"]

            cur.execute(
                """
                INSERT INTO public.student_profiles (student_id, ability_tree_id, input_mode, plain_text_profile)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (student_id, tree["id"], payload.input_mode, payload.plain_text_profile),
            )
            profile_id = cur.fetchone()["id"]

            # Khởi tạo 5 thành tố năng lực (mặc định 5.0 nếu GV chưa nhập)
            cur.execute(
                "SELECT code FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                (tree["id"],),
            )
            scores: dict[str, float] = {r["code"]: 5.0 for r in cur.fetchall()}
            if payload.initial_scores:
                scores.update(payload.initial_scores)

            apply_scores(
                cur,
                profile_id,
                scores=scores,
                plain_text_profile=payload.plain_text_profile,
                input_mode=payload.input_mode,
                source="initial",
                changed_by=user.id,
            )

            cur.execute(
                "SELECT * FROM public.v_student_assessment_context WHERE student_profile_id = %s",
                (profile_id,),
            )
            created = cur.fetchone()
            conn.commit()
            return created
        except HTTPException:
            conn.rollback()
            raise
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except errors.UniqueViolation as exc:
            conn.rollback()
            if exc.diag.constraint_name == "students_student_code_key":
                raise HTTPException(status_code=409, detail="Mã học sinh đã tồn tại.") from exc
            logger.warning("Không thể tạo học sinh (%s)", type(exc).__name__)
            raise HTTPException(status_code=409, detail="Dữ liệu học sinh bị trùng lặp.") from exc
        except Exception as exc:
            conn.rollback()
            logger.warning("Không thể tạo học sinh (%s)", type(exc).__name__)
            raise HTTPException(status_code=400, detail="Không thể tạo học sinh.") from exc


@router.get("/profiles/{profile_id}")
def get_student_profile(profile_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        require_profile(cur, user, profile_id)
        cur.execute(
            "SELECT * FROM public.v_student_assessment_context WHERE student_profile_id = %s",
            (profile_id,),
        )
        profile = cur.fetchone()
        if not profile:
            raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học sinh.")
        return profile


@router.patch("/profiles/{profile_id}/teacher-update")
def teacher_update_profile(
    profile_id: UUID,
    payload: TeacherProfileUpdate,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        require_profile(cur, user, profile_id)
        try:
            apply_scores(
                cur,
                profile_id,
                scores=payload.ability_scores,
                plain_text_profile=payload.plain_text_profile,
                input_mode=payload.input_mode,
                source="teacher",
                changed_by=user.id,
            )
            cur.execute(
                "SELECT * FROM public.v_student_assessment_context WHERE student_profile_id = %s",
                (profile_id,),
            )
            updated = cur.fetchone()
            conn.commit()
            return updated
        except HTTPException:
            conn.rollback()
            raise
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            conn.rollback()
            logger.warning("Không thể cập nhật hồ sơ học sinh (%s)", type(exc).__name__)
            raise HTTPException(status_code=400, detail="Không thể cập nhật hồ sơ học sinh.") from exc

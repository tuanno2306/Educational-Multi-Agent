import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg import errors
from psycopg.types.json import Jsonb

from app.access import require_classroom, require_profile
from app.auth import User, require_staff
from app.db import get_conn
from app.schemas import ClassroomCreate, StudentCreate, TeacherProfileUpdate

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
                       COUNT(s.id) AS student_count
                FROM public.classrooms c
                LEFT JOIN public.users u ON u.id = c.teacher_id
                LEFT JOIN public.students s ON s.classroom_id = c.id AND s.is_active = true
                GROUP BY c.id, u.full_name
                ORDER BY c.created_at DESC
                """
            )
        else:
            cur.execute(
                """
                SELECT c.id, c.name, c.grade_level, c.school_level, c.academic_year, c.created_at,
                       c.teacher_id, u.full_name AS teacher_name,
                       COUNT(s.id) AS student_count
                FROM public.classrooms c
                LEFT JOIN public.users u ON u.id = c.teacher_id
                LEFT JOIN public.students s ON s.classroom_id = c.id AND s.is_active = true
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
            SELECT *
            FROM public.v_student_assessment_context
            WHERE classroom_id = %s
            ORDER BY student_code NULLS LAST, full_name
            """,
            (classroom_id,),
        )
        return {"items": cur.fetchall()}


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
            dim_codes = [r["code"] for r in cur.fetchall()]
            scores = {
                code: float(payload.initial_scores.get(code, 5.0)) if payload.initial_scores else 5.0
                for code in dim_codes
            }

            cur.execute(
                """
                SELECT public.teacher_update_student_profile(
                  %s, %s::jsonb, %s, %s, %s, NULL
                )
                """,
                (
                    profile_id,
                    Jsonb(scores),
                    payload.plain_text_profile,
                    payload.input_mode,
                    "Khởi tạo hồ sơ học sinh mới",
                ),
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
            cur.execute(
                """
                SELECT public.teacher_update_student_profile(
                  %s, %s::jsonb, %s, %s, %s, NULL
                )
                """,
                (
                    profile_id,
                    Jsonb(payload.ability_scores) if payload.ability_scores is not None else None,
                    payload.plain_text_profile,
                    payload.input_mode,
                    None,
                ),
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
        except Exception as exc:
            conn.rollback()
            logger.warning("Không thể cập nhật hồ sơ học sinh (%s)", type(exc).__name__)
            raise HTTPException(status_code=400, detail="Không thể cập nhật hồ sơ học sinh.") from exc

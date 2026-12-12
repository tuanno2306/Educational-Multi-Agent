from uuid import UUID

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb

from app.db import get_conn
from app.schemas import ClassroomCreate, ExamRecordCreate, StudentCreate, TeacherProfileUpdate

router = APIRouter(prefix="/api", tags=["classrooms"])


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
                         'simulator_behavior', l.simulator_behavior,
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
def list_classrooms():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.id, c.name, c.grade_level, c.school_level, c.academic_year, c.created_at,
                   COUNT(s.id) AS student_count
            FROM public.classrooms c
            LEFT JOIN public.students s ON s.classroom_id = c.id AND s.is_active = true
            GROUP BY c.id
            ORDER BY c.created_at DESC
            """
        )
        return {"items": cur.fetchall()}


@router.post("/classrooms", status_code=201)
def create_classroom(payload: ClassroomCreate):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.classrooms (name, grade_level, academic_year)
            VALUES (%s, %s, %s)
            RETURNING id, name, grade_level, school_level, academic_year, created_at
            """,
            (payload.name, payload.grade_level, payload.academic_year),
        )
        row = cur.fetchone()
        conn.commit()
        return row


@router.get("/classrooms/{classroom_id}/students")
def list_classroom_students(classroom_id: UUID):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT *
            FROM public.v_student_simulator_context
            WHERE classroom_id = %s
            ORDER BY student_code NULLS LAST, full_name
            """,
            (classroom_id,),
        )
        return {"items": cur.fetchall()}


@router.post("/students", status_code=201)
def create_student(payload: StudentCreate):
    with get_conn() as conn, conn.cursor() as cur:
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
                "SELECT * FROM public.v_student_simulator_context WHERE student_profile_id = %s",
                (profile_id,),
            )
            created = cur.fetchone()
            conn.commit()
            return created
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=f"Không thể tạo học sinh: {exc}") from exc


@router.get("/profiles/{profile_id}")
def get_student_profile(profile_id: UUID):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM public.v_student_simulator_context WHERE student_profile_id = %s",
            (profile_id,),
        )
        profile = cur.fetchone()
        if not profile:
            raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học sinh")
        return profile


@router.patch("/profiles/{profile_id}/teacher-update")
def teacher_update_profile(profile_id: UUID, payload: TeacherProfileUpdate):
    with get_conn() as conn, conn.cursor() as cur:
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
                    payload.note,
                ),
            )
            cur.execute(
                "SELECT * FROM public.v_student_simulator_context WHERE student_profile_id = %s",
                (profile_id,),
            )
            updated = cur.fetchone()
            conn.commit()
            return updated
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=f"Lỗi cập nhật hồ sơ: {exc}") from exc


@router.get("/profiles/{profile_id}/history")
def get_profile_history(profile_id: UUID):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT student_id FROM public.student_profiles WHERE id = %s",
            (profile_id,),
        )
        sp = cur.fetchone()
        if not sp:
            raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học sinh")

        cur.execute(
            """
            SELECT id, trigger_source, exam_record_id, previous_scores, new_scores,
                   previous_plain_text, new_plain_text, note, created_at
            FROM public.student_profile_history
            WHERE student_profile_id = %s
            ORDER BY created_at DESC
            LIMIT 30
            """,
            (profile_id,),
        )
        history = cur.fetchall()

        cur.execute(
            """
            SELECT id, exam_title, grade_level, topic_name, overall_score, ability_scores, taken_at, created_at
            FROM public.student_exam_records
            WHERE student_id = %s
            ORDER BY taken_at DESC, created_at DESC
            LIMIT 20
            """,
            (sp["student_id"],),
        )
        exams = cur.fetchall()
        return {"history": history, "exams": exams}


@router.post("/students/{student_id}/exams", status_code=201)
def add_exam_record(student_id: UUID, payload: ExamRecordCreate):
    with get_conn() as conn, conn.cursor() as cur:
        try:
            cur.execute(
                """
                INSERT INTO public.student_exam_records (
                  student_id, exam_title, grade_level, topic_name, overall_score, ability_scores, taken_at
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, COALESCE(%s, now()))
                RETURNING id, exam_title, grade_level, topic_name, overall_score, ability_scores, taken_at
                """,
                (
                    student_id,
                    payload.exam_title,
                    payload.grade_level,
                    payload.topic_name,
                    payload.overall_score,
                    Jsonb(payload.ability_scores),
                    payload.taken_at,
                ),
            )
            exam = cur.fetchone()

            cur.execute(
                "SELECT * FROM public.v_student_simulator_context WHERE student_id = %s LIMIT 1",
                (student_id,),
            )
            profile = cur.fetchone()
            conn.commit()
            return {"exam": exam, "updated_profile": profile}
        except Exception as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=f"Không thể thêm bài kiểm tra: {exc}") from exc

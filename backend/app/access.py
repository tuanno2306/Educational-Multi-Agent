from typing import Any
from uuid import UUID

from fastapi import HTTPException

from app.auth import User


def require_classroom(cur: Any, user: User, classroom_id: UUID) -> dict[str, Any]:
    if user.role == "admin":
        cur.execute(
            """
            SELECT id, teacher_id, name, grade_level, school_level, academic_year, created_at
            FROM public.classrooms
            WHERE id = %s
            """,
            (classroom_id,),
        )
    elif user.role == "teacher":
        cur.execute(
            """
            SELECT id, teacher_id, name, grade_level, school_level, academic_year, created_at
            FROM public.classrooms
            WHERE id = %s AND teacher_id = %s
            """,
            (classroom_id, user.id),
        )
    else:
        raise HTTPException(status_code=404, detail="Không tìm thấy lớp học.")

    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy lớp học.")
    return row


def require_profile(cur: Any, user: User, profile_id: UUID) -> dict[str, Any]:
    if user.role == "admin":
        cur.execute(
            """
            SELECT sp.id AS student_profile_id,
                   s.id AS student_id,
                   s.classroom_id,
                   s.full_name,
                   s.grade_level
            FROM public.student_profiles sp
            JOIN public.students s ON s.id = sp.student_id
            WHERE sp.id = %s
            """,
            (profile_id,),
        )
    elif user.role == "teacher":
        cur.execute(
            """
            SELECT sp.id AS student_profile_id,
                   s.id AS student_id,
                   s.classroom_id,
                   s.full_name,
                   s.grade_level
            FROM public.student_profiles sp
            JOIN public.students s ON s.id = sp.student_id
            JOIN public.classrooms c ON c.id = s.classroom_id
            WHERE sp.id = %s AND c.teacher_id = %s
            """,
            (profile_id, user.id),
        )
    else:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học sinh.")

    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ học sinh.")
    return row

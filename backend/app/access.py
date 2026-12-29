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


def require_assignment(cur: Any, user: User, assignment_id: UUID) -> dict[str, Any]:
    if user.role == "admin":
        cur.execute(
            """
            SELECT a.id,
                   a.classroom_id,
                   c.name AS classroom_name,
                   a.created_by,
                   a.kind,
                   a.title,
                   a.instructions,
                   a.due_at,
                   a.review_id,
                   a.version_id,
                   a.paper,
                   a.exam_key,
                   a.answer_key_key,
                   a.document_ids,
                   a.parsed_questions,
                   a.questions_reviewed_at,
                   a.questions_error,
                   a.created_at
            FROM public.assignments a
            JOIN public.classrooms c ON c.id = a.classroom_id
            WHERE a.id = %s
            """,
            (assignment_id,),
        )
    elif user.role == "teacher":
        cur.execute(
            """
            SELECT a.id,
                   a.classroom_id,
                   c.name AS classroom_name,
                   a.created_by,
                   a.kind,
                   a.title,
                   a.instructions,
                   a.due_at,
                   a.review_id,
                   a.version_id,
                   a.paper,
                   a.exam_key,
                   a.answer_key_key,
                   a.document_ids,
                   a.parsed_questions,
                   a.questions_reviewed_at,
                   a.questions_error,
                   a.created_at
            FROM public.assignments a
            JOIN public.classrooms c ON c.id = a.classroom_id
            WHERE a.id = %s AND c.teacher_id = %s
            """,
            (assignment_id, user.id),
        )
    else:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài giao.")

    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài giao.")
    return row


def require_submission(cur: Any, user: User, submission_id: UUID, *, lock: bool = False) -> dict[str, Any]:
    """Bài nộp kèm bài giao. Giáo viên chỉ mở được bài của lớp mình phụ trách."""
    if user.role not in ("admin", "teacher"):
        raise HTTPException(status_code=404, detail="Không tìm thấy bài làm.")
    cur.execute(
        f"""
        SELECT sub.id, sub.assignment_id, sub.student_id, sub.status, sub.mode, sub.answers,
               sub.file_key, sub.result, sub.score, sub.teacher_comment, sub.error, sub.submitted_at,
               sub.graded_at, sub.published_at,
               (a.due_at IS NOT NULL AND sub.submitted_at IS NOT NULL AND sub.submitted_at > a.due_at) AS is_late,
               a.title, a.kind, a.due_at, a.paper, a.parsed_questions, a.answer_key_key,
               a.questions_reviewed_at,
               a.classroom_id, c.name AS classroom_name,
               st.full_name,
               (SELECT sp.id FROM public.student_profiles sp WHERE sp.student_id = st.id
                ORDER BY sp.created_at DESC, sp.id LIMIT 1) AS profile_id
        FROM public.submissions sub
        JOIN public.assignments a ON a.id = sub.assignment_id
        JOIN public.classrooms c ON c.id = a.classroom_id
        JOIN public.students st ON st.id = sub.student_id
        WHERE sub.id = %s AND (%s OR c.teacher_id = %s)
        {"FOR UPDATE OF sub" if lock else ""}
        """,
        (submission_id, user.role == "admin", user.id),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bài làm.")
    return row

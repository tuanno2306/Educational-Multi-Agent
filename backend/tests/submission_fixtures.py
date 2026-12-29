from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tests.database import DatabaseTestCase

PAPER = {"sections": [
    {"question_type": "multiple_choice", "exercises": [{
        "exercise_id": "multiple_choice:1", "question": "2 + 2 = ?", "options": {"A": "3", "B": "4", "C": "5", "D": "6"},
        "answer": "B", "solution": "2 + 2 = 4", "hints": [], "difficulty_reason": "LY_DO_NOI_BO"}]},
    {"question_type": "short_answer", "exercises": [{
        "exercise_id": "short_answer:1", "question": "Chu vi hình vuông cạnh 4 cm?", "answer": "16 cm",
        "solution": "4 × 4 = 16", "hints": []}]},
]}
ERROR = {"error_type": "Lỗi chuyển đổi đơn vị", "description": "MO_TA_NOI_BO", "possible_cause": "GIA_THUYET_NOI_BO",
         "evidence": "16 dm", "severity": "low"}


def graded(first="correct", second="partially_correct"):
    return {"questions": [
        {"exercise_id": "multiple_choice:1", "number": 1, "correctness": first, "completion": "complete",
         "errors": [], "feedback": "", "graded_by": "code"},
        {"exercise_id": "short_answer:1", "number": 2, "correctness": second, "completion": "complete",
         "errors": [ERROR], "feedback": "Em xem lại đơn vị.", "graded_by": "ai"},
    ]}


class SubmissionTestCase(DatabaseTestCase):
    """Hai giáo viên, mỗi người một lớp; `add` tạo học sinh kèm một bài nộp."""

    patched_modules: tuple = ()

    def setUp(self) -> None:
        @contextmanager
        def test_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        self.test_conn = test_conn
        for module in self.patched_modules:
            patcher = patch.object(module, "get_conn", test_conn)
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.connect() as conn:
            conn.execute("TRUNCATE public.users, public.classrooms, public.students CASCADE")
            self.teacher, self.other_teacher = (
                conn.execute("INSERT INTO public.users (username, password_hash, full_name, role) "
                             "VALUES (%s, 'x', %s, 'teacher') RETURNING id", (name, name)).fetchone()["id"]
                for name in ("gv.mot", "gv.hai"))
            self.classroom = conn.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, '5A', 5) RETURNING id",
                (self.teacher,)).fetchone()["id"]
        self.count = 0

    def add_assignment(self) -> UUID:
        with self.connect() as conn:
            return conn.execute(
                "INSERT INTO public.assignments (classroom_id, created_by, kind, title, paper) "
                "VALUES (%s, %s, 'practice', 'Đề luyện', %s) RETURNING id",
                (self.classroom, self.teacher, Jsonb(PAPER))).fetchone()["id"]

    def add(self, status="submitted", *, assignment=None, name=None, **values) -> UUID:
        self.count += 1
        done = status not in ("assigned", "in_progress")
        row = {"status": status, "mode": "online" if done else None,
               # bài tạo sau nộp sau
               "submitted_at": datetime.now(timezone.utc) - timedelta(hours=1) + timedelta(minutes=self.count) if done else None,
               "published_at": datetime.now(timezone.utc) if status == "published" else None, **values}
        for key in ("result", "answers"):
            if row.get(key) is not None:
                row[key] = Jsonb(row[key])
        with self.connect() as conn:
            row["student_id"] = conn.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, %s, 5) RETURNING id",
                (self.classroom, name or f"Học sinh {self.count}")).fetchone()["id"]
            row["assignment_id"] = assignment or self.add_assignment()
            return conn.execute(
                f"INSERT INTO public.submissions ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
                tuple(row.values())).fetchone()["id"]

    def row(self, submission_id) -> dict:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM public.submissions WHERE id = %s", (submission_id,)).fetchone()

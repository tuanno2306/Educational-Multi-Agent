from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import auth
from app.main import create_app
from app.routers import overview
from tests.auth_helpers import signed_in
from tests.submission_fixtures import PAPER, SubmissionTestCase

NOW = datetime.now(timezone.utc)


def result(*questions):
    """Mỗi câu: (correctness, [loại lỗi])."""
    return {"questions": [
        {"exercise_id": str(i), "correctness": correctness, "errors": [{"error_type": name} for name in names]}
        for i, (correctness, names) in enumerate(questions)
    ]}


class ClassOverviewTests(SubmissionTestCase):
    patched_modules = (auth, overview)

    def setUp(self) -> None:
        super().setUp()
        self.app = create_app()
        self.client = TestClient(self.app)

    def get(self, days=None, *, classroom=None, role="teacher", user_id=None, status=200):
        with signed_in(self.app, role=role, user_id=user_id or self.teacher):
            response = self.client.get(
                f"/api/classrooms/{classroom or self.classroom}/overview",
                params={} if days is None else {"days": days},
            )
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def student(self, name, *, classroom=None, active=True, profile=False):
        with self.connect() as conn:
            student_id = conn.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level, is_active) "
                "VALUES (%s, %s, 5, %s) RETURNING id",
                (classroom or self.classroom, name, active)).fetchone()["id"]
            if profile:
                conn.execute(
                    "INSERT INTO public.student_profiles (student_id, ability_tree_id) "
                    "SELECT %s, id FROM public.ability_trees WHERE is_active LIMIT 1", (student_id,))
        return student_id

    def assignment(self, title="Đề", *, classroom=None, age_days=1, due_in_hours=None):
        with self.connect() as conn:
            return conn.execute(
                "INSERT INTO public.assignments (classroom_id, created_by, kind, title, paper, created_at, due_at) "
                "VALUES (%s, %s, 'practice', %s, %s, %s, %s) RETURNING id",
                (classroom or self.classroom, self.teacher, title, Jsonb(PAPER), NOW - timedelta(days=age_days),
                 None if due_in_hours is None else NOW + timedelta(hours=due_in_hours))).fetchone()["id"]

    def submission(self, assignment, student, status="assigned", *, score=None, hours_ago=1.0, data=None):
        done = status not in ("assigned", "in_progress")
        at = NOW - timedelta(hours=hours_ago)
        with self.connect() as conn:
            return conn.execute(
                "INSERT INTO public.submissions "
                "(assignment_id, student_id, status, mode, submitted_at, published_at, result, score) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (assignment, student, status, "online" if done else None, at if done else None,
                 at if status == "published" else None,
                 Jsonb(result() if data is None else data) if done else None, score)).fetchone()["id"]

    def scores(self, student, *values):
        """Các bài đã công bố, cũ trước mới sau."""
        for i, value in enumerate(values):
            self.submission(self.assignment(), student, "published", score=value, hours_ago=len(values) - i)

    def reasons(self, body, student):
        return {r["code"]: r["text"] for item in body["attention"] if item["student_id"] == str(student)
                for r in item["reasons"]}

    def test_empty_class_and_student_without_work(self):
        empty = {
            "classroom": {"id": str(self.classroom), "name": "5A", "grade_level": 5},
            "days": 30, "student_count": 0, "assignment_count": 0,
            "submissions": {"assigned": 0, "submitted": 0, "on_time": 0, "late": 0, "overdue_missing": 0},
            "waiting_review": 0, "failed": 0, "pending_proposals": 0,
            "draft_reviews": [], "score_by_assignment": [], "common_errors": [], "attention": [],
        }
        self.assertEqual(self.get(), empty)
        self.student("Chưa có bài")
        self.assertEqual(self.get(), {**empty, "student_count": 1})

    def test_counts_and_averages(self):
        an, binh, chi = self.student("An", profile=True), self.student("Bình"), self.student("Chi")
        old = self.assignment("Cũ", age_days=5, due_in_hours=-10)
        new = self.assignment("Mới", age_days=2)
        self.submission(old, an, "published", score=8, hours_ago=12)
        pending = self.submission(old, binh, "published", score="6.55", hours_ago=2)  # nộp sau hạn
        self.submission(old, chi)  # quá hạn chưa nộp
        self.submission(new, an, "graded", score=9)
        self.submission(new, binh, "failed")
        self.submission(new, chi, "in_progress")  # không có hạn nên không quá hạn
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO public.ability_proposals (profile_id, submission_id, status, changes, summary) "
                "SELECT sp.id, %s, 'pending', %s, 'x' FROM public.student_profiles sp WHERE sp.student_id = %s",
                (pending, Jsonb([{"dimension_code": "x"}]), an))
        body = self.get()
        self.assertEqual((body["student_count"], body["assignment_count"]), (3, 2))
        self.assertEqual(body["submissions"],
                         {"assigned": 6, "submitted": 4, "on_time": 3, "late": 1, "overdue_missing": 1})
        self.assertEqual((body["waiting_review"], body["failed"], body["pending_proposals"]), (1, 1, 1))
        self.assertEqual([(s["title"], s["published_count"], s["average"]) for s in body["score_by_assignment"]],
                         [("Cũ", 2, 7.28)])
        self.assertEqual(body["attention"], [])

    def test_only_last_twelve_scored_assignments_oldest_first(self):
        an = self.student("An")
        for i in range(14):
            self.submission(self.assignment(f"Bài {i}", age_days=20 - i), an, "published", score=7)
        self.assertEqual([s["title"] for s in self.get()["score_by_assignment"]], [f"Bài {i}" for i in range(2, 14)])

    def test_attention_boundaries(self):
        cases = {
            "one_missing": self.student("A"), "two_missing": self.student("B", profile=True),
            "exactly_five": self.student("C"), "below_five": self.student("D"), "one_low": self.student("E"),
            "drop_two": self.student("F"), "drop_less": self.student("G"), "old_low_ignored": self.student("H"),
            "both": self.student("I"),
        }
        for name, count in (("one_missing", 1), ("two_missing", 2)):
            for _ in range(count):
                self.submission(self.assignment(due_in_hours=-1), cases[name])
        self.scores(cases["exactly_five"], 5, 5, 5)
        self.scores(cases["below_five"], 4, "4.4", "4.2")
        self.scores(cases["one_low"], 1)
        self.scores(cases["drop_two"], "7.5", "5.5")
        self.scores(cases["drop_less"], "7.5", "5.51")
        self.scores(cases["old_low_ignored"], 0, 5, 5, 5)
        self.scores(cases["both"], 8, "1.5")
        body = self.get()
        found = {name: self.reasons(body, student) for name, student in cases.items()}
        self.assertEqual(found, {
            "one_missing": {}, "two_missing": {"missing": "Quá hạn chưa nộp 2 bài."},
            "exactly_five": {}, "below_five": {"low": "Điểm trung bình 3 bài gần nhất là 4,2."}, "one_low": {},
            "drop_two": {"drop": "Điểm giảm từ 7,5 xuống 5,5."}, "drop_less": {}, "old_low_ignored": {},
            "both": {"low": "Điểm trung bình 2 bài gần nhất là 4,75.", "drop": "Điểm giảm từ 8 xuống 1,5."},
        })
        self.assertEqual([item["full_name"] for item in body["attention"]], ["I", "B", "D", "F"])
        self.assertEqual([item["profile_id"] is None for item in body["attention"]], [True, False, True, True])

    def test_common_errors_group_and_ignore_corrected_or_broken_data(self):
        an, binh = self.student("An"), self.student("Bình")
        self.submission(self.assignment(), an, "published", score=5, data=result(
            ("incorrect", ["Đổi đơn vị", "Tính sai", "Tính sai"]), ("correct", ["Đã sửa thành đúng"])))
        self.submission(self.assignment(), binh, "published", score=5, data=result(
            ("partially_correct", [" đổi đơn vị "]), ("unknown", ["  "])))
        self.submission(self.assignment(), an, "graded", data=result(("incorrect", ["Chưa công bố"])))
        for broken in ({}, {"questions": "x"}, {"questions": [1, None, {"errors": 3}, {"errors": [None, "x", {"error_type": 5}]}]}, []):
            self.submission(self.assignment(), an, "published", data=broken)
        errors = self.get()["common_errors"]
        self.assertEqual([(e["error_type"].lower(), e["count"], e["student_count"]) for e in errors],
                         [("đổi đơn vị", 2, 2), ("tính sai", 2, 1)])

        many = self.student("Nhiều lỗi")
        self.submission(self.assignment(), many, "published", data=result(("incorrect", [f"Lỗi {i}" for i in range(9)])))
        self.assertEqual(len(self.get()["common_errors"]), 7)

    def test_excludes_inactive_moved_other_class_and_old_work(self):
        with self.connect() as conn:
            other = conn.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, '5B', 5) RETURNING id",
                (self.other_teacher,)).fetchone()["id"]
        shared = self.assignment(due_in_hours=-1)
        bad = result(("incorrect", ["Không được tính"]))
        for student in (self.student("Nghỉ", active=False), self.student("Đã chuyển", classroom=other)):
            self.submission(shared, student, "published", score=1, data=bad)
        self.submission(self.assignment(classroom=other), self.student("Lớp khác", classroom=other),
                        "published", score=1, data=bad)
        stay = self.student("Ở lại")
        self.submission(self.assignment("Bài cũ", age_days=40), stay, "published", score=3, data=bad)
        body = self.get()
        self.assertEqual((body["student_count"], body["assignment_count"], body["submissions"]["assigned"]), (1, 1, 0))
        self.assertEqual((body["score_by_assignment"], body["common_errors"], body["attention"]), ([], [], []))
        self.assertEqual([s["title"] for s in self.get(90)["score_by_assignment"]], ["Bài cũ"])

    def test_unpublished_work_leaves_the_statistics(self):
        an = self.student("An")
        submission = self.submission(self.assignment(), an, "published", score=2, data=result(("incorrect", ["Lỗi"])))
        self.assertEqual(len(self.get()["common_errors"]), 1)
        with self.connect() as conn:
            conn.execute("UPDATE public.submissions SET status = 'graded', published_at = NULL WHERE id = %s", (submission,))
        body = self.get()
        self.assertEqual((body["score_by_assignment"], body["common_errors"], body["waiting_review"]), ([], [], 1))

    def test_draft_reviews_only_latest_unapproved_per_student(self):
        def review(student, *, approved=None, age_days=1):
            with self.connect() as conn:
                return str(conn.execute(
                    "INSERT INTO public.practice_reviews (id, profile_id, approved_version_id, data, created_at) "
                    "SELECT gen_random_uuid(), sp.id, %s, '{}'::jsonb, %s FROM public.student_profiles sp "
                    "WHERE sp.student_id = %s RETURNING id",
                    (approved, NOW - timedelta(days=age_days), student)).fetchone()["id"])

        an, binh, chi = (self.student(name, profile=True) for name in ("An", "Bình", "Chi"))
        nghi = self.student("Đã nghỉ", active=False, profile=True)
        review(an, age_days=3)
        latest = review(an)
        review(binh, age_days=3)
        review(binh, approved="v1")
        review(chi, age_days=60)
        review(nghi)
        self.assertEqual([(r["id"], r["full_name"]) for r in self.get()["draft_reviews"]], [(latest, "An")])

    def test_access_and_days_validation(self):
        missing = self.get(classroom=uuid4(), status=404)
        self.assertEqual(self.get(user_id=self.other_teacher, status=404), missing)
        self.get(role="student", status=403)
        self.get(role="admin", user_id=uuid4())
        for days in (6, 366, "abc"):
            self.get(days, status=422)
        for days in (7, 365):
            self.assertEqual(self.get(days)["days"], days)

    def test_query_count_does_not_grow_with_class_size(self):
        def count_queries():
            executed = []

            class CountingCursor(psycopg.Cursor):
                def execute(self, query, *args, **kwargs):
                    executed.append(query)
                    return super().execute(query, *args, **kwargs)

            @contextmanager
            def counting():
                with self.test_conn() as conn:
                    conn.cursor_factory = CountingCursor
                    yield conn

            with patch.object(overview, "get_conn", counting):
                body = self.get()
            return len(executed), body["student_count"], len(body["attention"])

        for i in range(2):
            self.scores(self.student(f"HS {i}"), 3, 1)
        small = count_queries()
        shared = [self.assignment(), self.assignment()]
        for i in range(28):
            student = self.student(f"Thêm {i}")
            for n, assignment in enumerate(shared):
                self.submission(assignment, student, "published", score=2, hours_ago=n + 1)
        large = count_queries()
        self.assertEqual((small, large), ((6, 2, 2), (6, 30, 30)))

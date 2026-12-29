from contextlib import contextmanager
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth
from app.main import create_app
from app.routers import generator as generator_router
from app.routers import practice_review as practice_review_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


def _generator_payload(student_profile_id: str | None) -> dict:
    slot = {
        "target_question_ids": ["q1"],
        "learning_objective": "Củng cố q1",
        "difficulty": "foundation",
        "difficulty_reason": "Theo hồ sơ năng lực",
        "support": "Gợi ý từng bước",
    }
    body = {
        "grade_level": 6,
        "learning_profile": {"abilities": [{"score": 4}]},
        "practice_config": {"multiple_choice": 1, "fill_blank": 0, "short_answer": 0, "written": 0},
        "generation_plan": {"multiple_choice": [slot], "fill_blank": [], "short_answer": [], "written": []},
        "groups": [
            {
                "group_id": "g1",
                "source_question_ids": ["q1"],
                "query": "Củng cố quy đổi đơn vị",
                "recommend_type": "knowledge_focus",
                "recommendation": "Ôn quy đổi",
            }
        ],
    }
    if student_profile_id is not None:
        body["student_profile_id"] = student_profile_id
    return body


class GeneratorAccessTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, generator_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_data()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.student_ability_scores")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_data(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            tree_id = cur.fetchone()["id"]

            def add_user(username: str, full_name: str, role: str) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                    VALUES (%s, %s, %s, %s, false)
                    RETURNING id
                    """,
                    (username, pw_hash, full_name, role),
                )
                return cur.fetchone()["id"]

            def add_classroom(teacher_id: UUID | None, name: str) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.classrooms (teacher_id, name, grade_level)
                    VALUES (%s, %s, 6)
                    RETURNING id
                    """,
                    (teacher_id, name),
                )
                return cur.fetchone()["id"]

            def add_profile(classroom_id: UUID | None, name: str) -> UUID:
                cur.execute(
                    "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, %s, 6) RETURNING id",
                    (classroom_id, name),
                )
                sid = cur.fetchone()["id"]
                cur.execute(
                    "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                    (sid, tree_id),
                )
                return cur.fetchone()["id"]

            self.teacher1 = add_user("gv.gen1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.gen2", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.gen", "Quản trị viên", "admin")

            self.class1 = add_classroom(self.teacher1, "Lớp 6A")
            self.class2 = add_classroom(self.teacher2, "Lớp 6B")
            self.class_unassigned = add_classroom(None, "Lớp chưa gán")

            self.profile1 = add_profile(self.class1, "Học sinh 1")
            self.profile2 = add_profile(self.class2, "Học sinh 2")
            self.profile_unassigned = add_profile(self.class_unassigned, "Học sinh Chưa Gán")
            conn.commit()

    def test_generator_run_checks_profile_before_generating(self):
        fake_paper = {"sections": [], "warnings": [], "complete": True}
        with patch.object(
            generator_router, "generate_paper", new=AsyncMock(return_value=fake_paper)
        ) as gen_mock:
            with signed_in(self.app, role="teacher", user_id=self.teacher1):
                for bad_profile in (None, "", "   ", "khong-phai-uuid"):
                    r_bad = self.client.post("/api/generator/run", json=_generator_payload(bad_profile))
                    self.assertEqual(r_bad.status_code, 400)
                    self.assertEqual(r_bad.json()["detail"], "Thiếu hồ sơ học sinh cho đề luyện.")

                for forbidden_profile in (str(self.profile2), str(self.profile_unassigned), str(uuid4())):
                    r_404 = self.client.post("/api/generator/run", json=_generator_payload(forbidden_profile))
                    self.assertEqual(r_404.status_code, 404)
                gen_mock.assert_not_called()

                r_ok = self.client.post("/api/generator/run", json=_generator_payload(str(self.profile1)))
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(gen_mock.await_count, 1)

            with signed_in(self.app, role="admin", user_id=self.admin):
                r_admin = self.client.post(
                    "/api/generator/run", json=_generator_payload(str(self.profile_unassigned))
                )
                self.assertEqual(r_admin.status_code, 200)
                self.assertEqual(gen_mock.await_count, 2)

    def test_practice_review_create_checks_profile_before_reading_or_generating(self):
        fake_materials = ({"node_ids_by_question": {}, "nodes_by_id": {}}, None)
        fake_paper = {"sections": [], "warnings": [], "complete": True}
        with patch.object(
            practice_review_router, "read_assessment_materials", new=AsyncMock(return_value=fake_materials)
        ) as read_mock, patch.object(
            practice_review_router, "generate_paper", new=AsyncMock(return_value=fake_paper)
        ) as gen_mock:
            with signed_in(self.app, role="teacher", user_id=self.teacher1):
                for bad_profile in (None, "", "khong-phai-uuid"):
                    r_bad = self.client.post("/api/practice-reviews", json=_generator_payload(bad_profile))
                    self.assertEqual(r_bad.status_code, 400)
                    self.assertEqual(r_bad.json()["detail"], "Thiếu hồ sơ học sinh cho đề luyện.")

                for forbidden_profile in (str(self.profile2), str(self.profile_unassigned), str(uuid4())):
                    r_404 = self.client.post("/api/practice-reviews", json=_generator_payload(forbidden_profile))
                    self.assertEqual(r_404.status_code, 404)

                read_mock.assert_not_called()
                gen_mock.assert_not_called()

                r_ok = self.client.post("/api/practice-reviews", json=_generator_payload(str(self.profile1)))
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(read_mock.await_count, 1)
                self.assertEqual(gen_mock.await_count, 1)

            with signed_in(self.app, role="admin", user_id=self.admin):
                r_admin = self.client.post(
                    "/api/practice-reviews", json=_generator_payload(str(self.profile_unassigned))
                )
                self.assertEqual(r_admin.status_code, 200)
                self.assertEqual(read_mock.await_count, 2)
                self.assertEqual(gen_mock.await_count, 2)

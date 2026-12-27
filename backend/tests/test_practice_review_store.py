from contextlib import contextmanager
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth, practice_reviews
from app.agents.exercise_generator import GeneratorRequest
from app.main import create_app
from app.routers import generator as generator_router
from app.routers import practice_review as practice_review_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


def _sample_payload(profile_id: UUID) -> dict:
    slot = {
        "target_question_ids": ["q1"],
        "learning_objective": "Củng cố công thức tính diện tích hình thang",
        "difficulty": "foundation",
        "difficulty_reason": "Theo hồ sơ năng lực",
        "support": "Gợi ý từng bước",
    }
    return {
        "student_profile_id": str(profile_id),
        "grade_level": 6,
        "learning_profile": {"abilities": [{"score": 7.5}]},
        "practice_config": {"multiple_choice": 0, "fill_blank": 0, "short_answer": 1, "written": 0},
        "generation_plan": {"multiple_choice": [], "fill_blank": [], "short_answer": [slot], "written": []},
        "groups": [
            {
                "group_id": "g1",
                "source_question_ids": ["q1"],
                "query": "Tính diện tích hình thang",
                "recommend_type": "knowledge_focus",
                "recommendation": "Ôn công thức",
            }
        ],
    }


def _sample_paper() -> dict:
    return {
        "sections": [
            {
                "question_type": "short_answer",
                "reference_count": 1,
                "exercises": [
                    {
                        "question": "Tính diện tích hình thang có đáy lớn 8,5 cm, đáy nhỏ 4,5 cm, chiều cao 3 cm.",
                        "hints": ["Áp dụng công thức (a + b) × h / 2"],
                        "answer": "19.5",
                        "solution": "(8.5 + 4.5) × 3 / 2 = 19.5",
                        "source_question_ids": ["q1"],
                        "difficulty": "foundation",
                    }
                ],
            }
        ],
        "warnings": [],
        "complete": True,
        "latency_seconds": 1.25,
    }


class PracticeReviewStoreTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, practice_reviews, generator_router, practice_review_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_data()

    def _clean_data(self) -> None:
        practice_review_router.active_reviews.clear()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.practice_reviews")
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
                    "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, %s, 6) RETURNING id",
                    (teacher_id, name),
                )
                return cur.fetchone()["id"]

            def add_profile(classroom_id: UUID, name: str) -> UUID:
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

            self.teacher1 = add_user("gv.rev1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.rev2", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.rev", "Quản trị viên", "admin")

            self.class1 = add_classroom(self.teacher1, "Lớp 6A")
            self.class2 = add_classroom(self.teacher2, "Lớp 6B")

            self.profile1 = add_profile(self.class1, "Học sinh 1")
            self.profile2 = add_profile(self.class2, "Học sinh 2")
            conn.commit()

    def test_save_load_roundtrip_timestamps_and_approved_version_sync(self):
        payload = GeneratorRequest.model_validate(_sample_payload(self.profile1))
        materials = {"node_ids_by_question": {"q1": ["n1"]}, "nodes_by_id": {"n1": "Công thức hình thang"}}
        review = practice_reviews.start_review(
            payload, _sample_paper(), materials, created_by=str(self.teacher1)
        )
        rid = UUID(review["review_id"])

        loaded = practice_reviews.load_review(rid)
        self.assertEqual(loaded, review)
        self.assertEqual(loaded["versions"][0]["paper"]["latency_seconds"], 1.25)
        self.assertIn("hình thang", loaded["versions"][0]["paper"]["sections"][0]["exercises"][0]["question"])

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE public.practice_reviews
                SET created_at = now() - interval '2 minutes',
                    updated_at = now() - interval '2 minutes'
                WHERE id = %s
                RETURNING created_at, updated_at, profile_id, created_by, approved_version_id
                """,
                (rid,),
            )
            before = cur.fetchone()
            conn.commit()

        self.assertEqual(before["profile_id"], self.profile1)
        self.assertEqual(before["created_by"], self.teacher1)
        self.assertIsNone(before["approved_version_id"])

        version_id = loaded["versions"][0]["version_id"]
        loaded["approved_version_id"] = version_id
        loaded["created_by"] = str(self.teacher2)
        practice_reviews.save_review(loaded)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT created_at, updated_at, profile_id, created_by, approved_version_id
                FROM public.practice_reviews
                WHERE id = %s
                """,
                (rid,),
            )
            after = cur.fetchone()

        self.assertEqual(after["created_at"], before["created_at"])
        self.assertGreater(after["updated_at"], before["updated_at"])
        self.assertEqual(after["approved_version_id"], version_id)
        self.assertEqual(after["profile_id"], self.profile1)
        self.assertEqual(after["created_by"], self.teacher1)

        with self.assertRaises(FileNotFoundError):
            practice_reviews.load_review(uuid4())

    def test_ownership_enforced_across_all_5_endpoints_and_private_fields_hidden(self):
        payload = GeneratorRequest.model_validate(_sample_payload(self.profile1))
        materials = {"node_ids_by_question": {"q1": ["n1"]}, "nodes_by_id": {"n1": "Nội dung học liệu"}}
        review = practice_reviews.start_review(
            payload, _sample_paper(), materials, created_by=str(self.teacher1)
        )
        rid = review["review_id"]
        vid = review["versions"][0]["version_id"]
        missing = uuid4().hex

        def five_calls(target_rid: str):
            return [
                ("GET", f"/api/practice-reviews/{target_rid}", None),
                ("POST", f"/api/practice-reviews/{target_rid}/versions/{vid}/evaluate", None),
                ("POST", f"/api/practice-reviews/{target_rid}/versions/{vid}/proposal", {"instruction": "Sửa câu 1"}),
                ("POST", f"/api/practice-reviews/{target_rid}/versions/{vid}/revise", {"proposal_id": "p1"}),
                ("POST", f"/api/practice-reviews/{target_rid}/versions/{vid}/approve", None),
            ]

        with patch.object(practice_review_router, "_run_evaluator", new=AsyncMock()) as eval_mock, \
             patch.object(practice_review_router, "_generate_practice", new=AsyncMock()) as gen_mock:

            with signed_in(self.app, role="teacher", user_id=self.teacher1):
                for method, path, body in five_calls(missing):
                    r = self.client.request(method, path, json=body)
                    self.assertEqual(r.status_code, 404, f"{method} {path}: {r.text}")

            practice_review_router.active_reviews.add(UUID(rid))
            try:
                with signed_in(self.app, role="teacher", user_id=self.teacher2):
                    for method, path, body in five_calls(rid):
                        r = self.client.request(method, path, json=body)
                        self.assertEqual(r.status_code, 404, f"{method} {path}: {r.text}")
                        self.assertEqual(r.json()["detail"], "Không tìm thấy phiên duyệt đề.")
            finally:
                practice_review_router.active_reviews.discard(UUID(rid))

            eval_mock.assert_not_called()
            gen_mock.assert_not_called()

        for role, uid in (("teacher", self.teacher1), ("admin", self.admin)):
            with signed_in(self.app, role=role, user_id=uid):
                resp = self.client.get(f"/api/practice-reviews/{rid}")
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertEqual(body["review_id"], rid)
            for secret_key in ("created_by", "generator_input", "materials"):
                self.assertNotIn(secret_key, body)

    def test_create_review_endpoint_records_created_by_and_returns_public_view(self):
        fake_materials = ({"node_ids_by_question": {}, "nodes_by_id": {}}, None)
        with patch.object(
            practice_review_router, "read_assessment_materials", new=AsyncMock(return_value=fake_materials)
        ), patch.object(
            practice_review_router, "generate_paper", new=AsyncMock(return_value=_sample_paper())
        ), signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self.client.post("/api/practice-reviews", json=_sample_payload(self.profile1))

        self.assertEqual(resp.status_code, 200, resp.text)
        review = resp.json()["review"]
        self.assertIsNotNone(review)
        for secret_key in ("created_by", "generator_input", "materials"):
            self.assertNotIn(secret_key, review)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT profile_id, created_by FROM public.practice_reviews WHERE id = %s",
                (UUID(review["review_id"]),),
            )
            row = cur.fetchone()
        self.assertEqual(row["profile_id"], self.profile1)
        self.assertEqual(row["created_by"], self.teacher1)

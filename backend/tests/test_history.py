from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import auth
from app.main import create_app
from app.routers import history as history_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class HistoryApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, history_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_fixtures()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.practice_reviews")
            cur.execute("DELETE FROM public.assessment_results")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_fixtures(self) -> None:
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

            self.teacher1 = add_user("gv.hist1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.hist2", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.hist", "Quản trị viên", "admin")

            self.class1 = add_classroom(self.teacher1, "Lớp 6A")
            self.class2 = add_classroom(self.teacher2, "Lớp 6B")
            self.class_unassigned = add_classroom(None, "Lớp chưa gán")

            self.profile1 = add_profile(self.class1, "Học sinh Một")
            self.profile_empty = add_profile(self.class1, "Học sinh Chưa Có Dữ Liệu")
            self.profile2 = add_profile(self.class2, "Học sinh Hai")
            self.profile_unassigned = add_profile(self.class_unassigned, "Học sinh Chưa Gán")
            conn.commit()

    def _insert_assessment(
        self,
        *,
        profile_id: UUID,
        classroom_id: UUID | None,
        created_by: UUID | None,
        created_at: datetime,
        source: str = "upload",
        grading_mode: str = "self",
        error: str | None = None,
        assessment: dict | None = None,
        parsed_questions: list | None = None,
        generation_plan: dict | None = None,
        learning_profile: dict | None = None,
        practice_config: dict | None = None,
        materials: dict | None = None,
    ) -> UUID:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assessment_results (
                  run_id, profile_id, classroom_id, created_by,
                  source, grading_mode, error,
                  assessment, parsed_questions, generation_plan,
                  learning_profile, practice_config, materials, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    uuid4(),
                    profile_id,
                    classroom_id,
                    created_by,
                    source,
                    grading_mode,
                    error,
                    Jsonb(assessment) if assessment is not None else None,
                    Jsonb(parsed_questions) if parsed_questions is not None else None,
                    Jsonb(generation_plan) if generation_plan is not None else None,
                    Jsonb(learning_profile) if learning_profile is not None else None,
                    Jsonb(practice_config) if practice_config is not None else None,
                    Jsonb(materials) if materials is not None else None,
                    created_at,
                ),
            )
            rid = cur.fetchone()["id"]
            conn.commit()
            return rid

    def _insert_review(
        self,
        *,
        profile_id: UUID,
        created_by: UUID | None,
        versions: list[dict],
        approved_version_id: str | None,
        created_at: datetime,
        updated_at: datetime,
    ) -> UUID:
        rid = uuid4()
        data = {
            "review_id": rid.hex,
            "created_by": str(created_by) if created_by else None,
            "generator_input": {"student_profile_id": str(profile_id)},
            "materials": {"nodes_by_id": {"n1": "Nội dung bí mật"}},
            "versions": versions,
            "approved_version_id": approved_version_id,
            "pending_proposal": None,
        }
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.practice_reviews
                  (id, profile_id, created_by, approved_version_id, data, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (rid, profile_id, created_by, approved_version_id, Jsonb(data), created_at, updated_at),
            )
            conn.commit()
        return rid

    def test_empty_student_history_returns_empty_items(self):
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_assess = self.client.get(f"/api/profiles/{self.profile_empty}/assessments")
            r_reviews = self.client.get(f"/api/profiles/{self.profile_empty}/practice-reviews")
        self.assertEqual(r_assess.status_code, 200)
        self.assertEqual(r_assess.json(), {"items": []})
        self.assertEqual(r_reviews.status_code, 200)
        self.assertEqual(r_reviews.json(), {"items": []})

    def test_list_assessments_order_counts_and_has_plan(self):
        base = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
        oldest_id = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=base,
            source="upload",
            grading_mode="answer_key",
            assessment={
                "test_id": "t1",
                "questions": [
                    {"question_id": "q1", "performance": {"correctness": "correct"}},
                    {"question_id": "q2", "performance": {"correctness": "correct"}},
                    {"question_id": "q3", "performance": {"correctness": "partially_correct"}},
                    {"question_id": "q4", "performance": {"correctness": "incorrect"}},
                    {"question_id": "q5", "performance": {"correctness": "unknown"}},
                ],
            },
            generation_plan={
                "multiple_choice": [],
                "fill_blank": [],
                "short_answer": [{"target_question_ids": ["q4"]}],
                "written": [],
            },
            materials={"nodes_by_id": {"n1": "Không trả trong danh sách"}},
        )
        middle_id = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=base + timedelta(hours=1),
            source="submission",
            grading_mode="self",
            assessment={
                "test_id": "t2",
                "questions": [
                    {"question_id": "q1", "performance": {"correctness": "correct"}},
                    {"question_id": "q2", "performance": {"correctness": "correct"}},
                ],
            },
            generation_plan={"multiple_choice": [], "fill_blank": [], "short_answer": [], "written": []},
        )
        newest_id = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=base + timedelta(hours=2),
            error="Hết thời gian chờ model.",
            assessment=None,
            generation_plan=None,
        )
        self._insert_assessment(
            profile_id=self.profile2,
            classroom_id=self.class2,
            created_by=self.teacher2,
            created_at=base + timedelta(hours=3),
            error="Của học sinh khác",
        )

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self.client.get(f"/api/profiles/{self.profile1}/assessments")
        self.assertEqual(resp.status_code, 200, resp.text)
        items = resp.json()["items"]
        self.assertEqual([item["id"] for item in items], [str(newest_id), str(middle_id), str(oldest_id)])

        expected_keys = {
            "id", "run_id", "created_at", "source", "grading_mode",
            "error", "question_count", "correctness_counts", "has_plan",
        }
        for item in items:
            self.assertEqual(set(item.keys()), expected_keys)
            self.assertNotIn("assessment", item)
            self.assertNotIn("materials", item)

        newest, middle, oldest = items
        self.assertEqual(newest["error"], "Hết thời gian chờ model.")
        self.assertEqual(newest["question_count"], 0)
        self.assertEqual(
            newest["correctness_counts"],
            {"correct": 0, "partially_correct": 0, "incorrect": 0, "unknown": 0},
        )
        self.assertFalse(newest["has_plan"])

        self.assertEqual(middle["source"], "submission")
        self.assertEqual(middle["grading_mode"], "self")
        self.assertEqual(middle["question_count"], 2)
        self.assertEqual(
            middle["correctness_counts"],
            {"correct": 2, "partially_correct": 0, "incorrect": 0, "unknown": 0},
        )
        self.assertFalse(middle["has_plan"])

        self.assertEqual(oldest["source"], "upload")
        self.assertEqual(oldest["grading_mode"], "answer_key")
        self.assertEqual(oldest["question_count"], 5)
        self.assertEqual(
            oldest["correctness_counts"],
            {"correct": 2, "partially_correct": 1, "incorrect": 1, "unknown": 1},
        )
        self.assertTrue(oldest["has_plan"])

    def test_get_assessment_detail_matches_frontend_result_shape_without_materials(self):
        created_at = datetime(2026, 6, 2, 10, 0, tzinfo=timezone.utc)
        assessment_data = {
            "test_id": "t-detail",
            "questions": [{"question_id": "q1", "performance": {"correctness": "incorrect"}}],
            "recommendations": [],
        }
        parsed = [{"id": "q1", "text": "Tính diện tích tam giác", "diagram_description": "", "references": []}]
        plan = {"multiple_choice": [], "fill_blank": [], "short_answer": [{"target_question_ids": ["q1"]}], "written": []}
        learning_profile = {"grade_level": 6, "plain_text_profile": "Khá tốt"}
        practice_config = {"multiple_choice": 0, "fill_blank": 0, "short_answer": 1, "written": 0}
        result_id = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=created_at,
            grading_mode="answer_key",
            assessment=assessment_data,
            parsed_questions=parsed,
            generation_plan=plan,
            learning_profile=learning_profile,
            practice_config=practice_config,
            materials={"nodes_by_id": {"n1": "Bí mật học liệu"}},
        )

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self.client.get(f"/api/assessments/{result_id}")
            missing = self.client.get(f"/api/assessments/{uuid4()}")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(missing.status_code, 404)

        body = resp.json()
        self.assertNotIn("materials", body)
        self.assertEqual(body["profile_id"], str(self.profile1))
        self.assertEqual(body["student_name"], "Học sinh Một")
        self.assertTrue(body["run_id"])
        self.assertEqual(body["assessment"], assessment_data)
        self.assertEqual(body["parsed_questions"], parsed)
        self.assertEqual(body["generation_plan"], plan)
        self.assertEqual(body["learning_profile"], learning_profile)
        self.assertEqual(body["practice_config"], practice_config)
        self.assertEqual(body["grading_mode"], "answer_key")
        self.assertIsNone(body["error"])
        self.assertTrue(body["created_at"])

    def test_list_practice_reviews_order_counts_and_status(self):
        base = datetime(2026, 6, 3, 9, 0, tzinfo=timezone.utc)
        draft_id = self._insert_review(
            profile_id=self.profile1,
            created_by=self.teacher1,
            versions=[
                {
                    "version_id": "v1",
                    "paper": {
                        "sections": [
                            {"question_type": "short_answer", "exercises": [{"q": 1}, {"q": 2}, {"q": 3}]}
                        ]
                    },
                }
            ],
            approved_version_id=None,
            created_at=base,
            updated_at=base + timedelta(minutes=5),
        )
        approved_id = self._insert_review(
            profile_id=self.profile1,
            created_by=self.teacher1,
            versions=[
                {
                    "version_id": "v1",
                    "paper": {"sections": [{"question_type": "multiple_choice", "exercises": [{"q": 1}, {"q": 2}]}]},
                },
                {
                    "version_id": "v2",
                    "paper": {
                        "sections": [
                            {"question_type": "multiple_choice", "exercises": [{"q": 1}, {"q": 2}, {"q": 3}]},
                            {"question_type": "written", "exercises": [{"q": 4}, {"q": 5}, {"q": 6}, {"q": 7}]},
                        ]
                    },
                },
            ],
            approved_version_id="v2",
            created_at=base + timedelta(hours=1),
            updated_at=base + timedelta(hours=1, minutes=10),
        )

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self.client.get(f"/api/profiles/{self.profile1}/practice-reviews")
        self.assertEqual(resp.status_code, 200, resp.text)
        items = resp.json()["items"]
        self.assertEqual([item["id"] for item in items], [str(approved_id), str(draft_id)])

        expected_keys = {"id", "created_at", "updated_at", "version_count", "question_count", "status"}
        for item in items:
            self.assertEqual(set(item.keys()), expected_keys)
            self.assertNotIn("data", item)
            self.assertNotIn("materials", item)

        self.assertEqual(items[0]["version_count"], 2)
        self.assertEqual(items[0]["question_count"], 7)
        self.assertEqual(items[0]["status"], "approved")

        self.assertEqual(items[1]["version_count"], 1)
        self.assertEqual(items[1]["question_count"], 3)
        self.assertEqual(items[1]["status"], "draft")

    def test_other_teacher_gets_404_on_all_3_endpoints_and_admin_succeeds(self):
        now = datetime(2026, 6, 4, 8, 0, tzinfo=timezone.utc)
        result_id = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=now,
            assessment={"questions": [{"question_id": "q1", "performance": {"correctness": "correct"}}]},
        )
        self._insert_review(
            profile_id=self.profile1,
            created_by=self.teacher1,
            versions=[{"version_id": "v1", "paper": {"sections": []}}],
            approved_version_id=None,
            created_at=now,
            updated_at=now,
        )
        unassigned_result = self._insert_assessment(
            profile_id=self.profile_unassigned,
            classroom_id=self.class_unassigned,
            created_by=self.admin,
            created_at=now,
            error="Chưa gán lớp",
        )

        endpoints = [
            f"/api/profiles/{self.profile1}/assessments",
            f"/api/assessments/{result_id}",
            f"/api/profiles/{self.profile1}/practice-reviews",
        ]

        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            for path in endpoints:
                r = self.client.get(path)
                self.assertEqual(r.status_code, 404, f"{path}: {r.text}")

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            self.assertEqual(self.client.get(f"/api/assessments/{unassigned_result}").status_code, 404)
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile_unassigned}/assessments").status_code, 404)
            self.assertEqual(
                self.client.get(f"/api/profiles/{self.profile_unassigned}/practice-reviews").status_code, 404
            )

        with signed_in(self.app, role="admin", user_id=self.admin):
            for path in (*endpoints, f"/api/assessments/{unassigned_result}"):
                r = self.client.get(path)
                self.assertEqual(r.status_code, 200, f"{path}: {r.text}")

        with signed_in(self.app, role="student", user_id=uuid4(), student_id=uuid4()):
            for path in endpoints:
                r = self.client.get(path)
                self.assertEqual(r.status_code, 403, f"{path}: {r.text}")

    def test_malformed_jsonb_values_do_not_break_history_listings(self):
        base = datetime(2026, 6, 5, 8, 0, tzinfo=timezone.utc)
        id_scalars = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=base,
            assessment={"questions": "x"},
            generation_plan={"a": "text", "b": {"c": 1}, "n": 3, "z": None},
        )
        id_empty_arr = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=base + timedelta(minutes=1),
            assessment={},
            generation_plan={"multiple_choice": [], "written": []},
        )
        id_mixed_plan = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=base + timedelta(minutes=2),
            assessment={"questions": "x"},
            generation_plan={"note": "text", "short_answer": [{"target_question_ids": ["q1"]}]},
        )
        id_null_plan = self._insert_assessment(
            profile_id=self.profile1,
            classroom_id=self.class1,
            created_by=self.teacher1,
            created_at=base + timedelta(minutes=3),
            assessment={},
            generation_plan=None,
        )

        raw_reviews = [
            ({}, 0),
            ({"versions": "x"}, 0),
            ({"versions": []}, 0),
            ({"versions": [{"paper": {"sections": "x"}}]}, 1),
        ]
        review_ids = []
        with self.connect() as conn, conn.cursor() as cur:
            for offset, (raw_data, _expected_versions) in enumerate(raw_reviews):
                rid = uuid4()
                ts = base + timedelta(minutes=offset)
                cur.execute(
                    """
                    INSERT INTO public.practice_reviews
                      (id, profile_id, created_by, approved_version_id, data, created_at, updated_at)
                    VALUES (%s, %s, %s, NULL, %s, %s, %s)
                    """,
                    (rid, self.profile1, self.teacher1, Jsonb(raw_data), ts, ts),
                )
                review_ids.append(str(rid))
            conn.commit()

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_assess = self.client.get(f"/api/profiles/{self.profile1}/assessments")
            r_reviews = self.client.get(f"/api/profiles/{self.profile1}/practice-reviews")

        self.assertEqual(r_assess.status_code, 200, r_assess.text)
        by_id = {item["id"]: item for item in r_assess.json()["items"]}
        self.assertEqual(
            set(by_id.keys()),
            {str(id_scalars), str(id_empty_arr), str(id_mixed_plan), str(id_null_plan)},
        )
        for item in by_id.values():
            self.assertEqual(item["question_count"], 0)
            self.assertEqual(
                item["correctness_counts"],
                {"correct": 0, "partially_correct": 0, "incorrect": 0, "unknown": 0},
            )
        self.assertFalse(by_id[str(id_scalars)]["has_plan"])
        self.assertFalse(by_id[str(id_empty_arr)]["has_plan"])
        self.assertTrue(by_id[str(id_mixed_plan)]["has_plan"])
        self.assertFalse(by_id[str(id_null_plan)]["has_plan"])

        self.assertEqual(r_reviews.status_code, 200, r_reviews.text)
        rev_by_id = {item["id"]: item for item in r_reviews.json()["items"]}
        self.assertEqual(set(rev_by_id.keys()), set(review_ids))
        for rid, (_raw_data, expected_versions) in zip(review_ids, raw_reviews, strict=True):
            self.assertEqual(rev_by_id[rid]["version_count"], expected_versions)
            self.assertEqual(rev_by_id[rid]["question_count"], 0)
            self.assertEqual(rev_by_id[rid]["status"], "draft")

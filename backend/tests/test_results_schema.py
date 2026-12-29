import uuid

from psycopg import errors
from psycopg.types.json import Jsonb

from tests.database import DatabaseTestCase


class ResultsSchemaTests(DatabaseTestCase):
    def setUp(self) -> None:
        self.conn = self.connect()
        self.addCleanup(self._cleanup_conn)
        with self.conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            self.tree_id = cur.fetchone()["id"]

    def _cleanup_conn(self) -> None:
        try:
            self.conn.rollback()
        finally:
            self.conn.close()

    def _create_teacher(self, username: str) -> uuid.UUID:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES (%s, 'hash', 'Giáo viên thử nghiệm', 'teacher', false)
                RETURNING id
                """,
                (username,),
            )
            return cur.fetchone()["id"]

    def _create_classroom(self, teacher_id: uuid.UUID | None) -> uuid.UUID:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.classrooms (teacher_id, name, grade_level)
                VALUES (%s, 'Lớp 6A', 6)
                RETURNING id
                """,
                (teacher_id,),
            )
            return cur.fetchone()["id"]

    def _create_student_and_profile(
        self, classroom_id: uuid.UUID | None, full_name: str = "Học sinh A"
    ) -> tuple[uuid.UUID, uuid.UUID]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.students (classroom_id, full_name, grade_level)
                VALUES (%s, %s, 6)
                RETURNING id
                """,
                (classroom_id, full_name),
            )
            student_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.student_profiles (student_id, ability_tree_id)
                VALUES (%s, %s)
                RETURNING id
                """,
                (student_id, self.tree_id),
            )
            profile_id = cur.fetchone()["id"]
            return student_id, profile_id

    def test_practice_reviews_data_check_requires_json_object(self):
        _, profile_id = self._create_student_and_profile(None)
        for bad_data in ([], "text", 123, True, None):
            with self.assertRaises(errors.CheckViolation):
                with self.conn.transaction():
                    with self.conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO public.practice_reviews (id, profile_id, data)
                            VALUES (%s, %s, %s::jsonb)
                            """,
                            (uuid.uuid4(), profile_id, Jsonb(bad_data)),
                        )

        review_id = uuid.uuid4()
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.practice_reviews (id, profile_id, data)
                VALUES (%s, %s, %s::jsonb)
                RETURNING id
                """,
                (review_id, profile_id, Jsonb({"versions": []})),
            )
            self.assertEqual(cur.fetchone()["id"], review_id)

    def test_assessment_results_checks_and_unique_run_profile(self):
        _, profile_a = self._create_student_and_profile(None, "HS A")
        _, profile_b = self._create_student_and_profile(None, "HS B")
        run_id = uuid.uuid4()

        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assessment_results (run_id, profile_id, source, error)
                        VALUES (%s, %s, 'manual', 'lỗi')
                        """,
                        (run_id, profile_a),
                    )

        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assessment_results (run_id, profile_id, grading_mode, error)
                        VALUES (%s, %s, 'rubric', 'lỗi')
                        """,
                        (run_id, profile_a),
                    )

        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assessment_results (run_id, profile_id, assessment, error)
                        VALUES (%s, %s, NULL, NULL)
                        """,
                        (run_id, profile_a),
                    )

        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assessment_results
                  (run_id, profile_id, source, grading_mode, assessment)
                VALUES (%s, %s, 'upload', 'self', %s::jsonb)
                RETURNING id
                """,
                (run_id, profile_a, Jsonb({"questions": []})),
            )
            self.assertIsNotNone(cur.fetchone()["id"])

            cur.execute(
                """
                INSERT INTO public.assessment_results
                  (run_id, profile_id, source, grading_mode, error)
                VALUES (%s, %s, 'submission', 'answer_key', 'Hết thời gian chờ')
                RETURNING id
                """,
                (run_id, profile_b),
            )
            self.assertIsNotNone(cur.fetchone()["id"])

        with self.assertRaises(errors.UniqueViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assessment_results (run_id, profile_id, error)
                        VALUES (%s, %s, 'Trùng lượt chấm')
                        """,
                        (run_id, profile_a),
                    )

    def test_delete_student_cascades_reviews_and_assessment_results(self):
        student_id, profile_id = self._create_student_and_profile(None)
        review_id = uuid.uuid4()
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.practice_reviews (id, profile_id, data)
                VALUES (%s, %s, %s::jsonb)
                """,
                (review_id, profile_id, Jsonb({"versions": []})),
            )
            cur.execute(
                """
                INSERT INTO public.assessment_results (run_id, profile_id, error)
                VALUES (%s, %s, 'Lỗi tạm')
                """,
                (uuid.uuid4(), profile_id),
            )
            cur.execute("DELETE FROM public.students WHERE id = %s", (student_id,))

            cur.execute("SELECT count(*) AS cnt FROM public.practice_reviews WHERE id = %s", (review_id,))
            self.assertEqual(cur.fetchone()["cnt"], 0)
            cur.execute("SELECT count(*) AS cnt FROM public.assessment_results WHERE profile_id = %s", (profile_id,))
            self.assertEqual(cur.fetchone()["cnt"], 0)

    def test_delete_user_and_classroom_set_null_and_preserve_rows(self):
        teacher_id = self._create_teacher("gv.c1_01")
        classroom_id = self._create_classroom(teacher_id)
        _, profile_id = self._create_student_and_profile(classroom_id)
        review_id = uuid.uuid4()

        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.practice_reviews (id, profile_id, created_by, data)
                VALUES (%s, %s, %s, %s::jsonb)
                """,
                (review_id, profile_id, teacher_id, Jsonb({"versions": []})),
            )
            cur.execute(
                """
                INSERT INTO public.assessment_results
                  (run_id, profile_id, classroom_id, created_by, assessment)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                RETURNING id
                """,
                (uuid.uuid4(), profile_id, classroom_id, teacher_id, Jsonb({"questions": []})),
            )
            result_id = cur.fetchone()["id"]

            cur.execute("DELETE FROM public.users WHERE id = %s", (teacher_id,))
            cur.execute("DELETE FROM public.classrooms WHERE id = %s", (classroom_id,))

            cur.execute(
                "SELECT id, created_by FROM public.practice_reviews WHERE id = %s",
                (review_id,),
            )
            rev = cur.fetchone()
            self.assertIsNotNone(rev)
            self.assertIsNone(rev["created_by"])

            cur.execute(
                "SELECT id, classroom_id, created_by FROM public.assessment_results WHERE id = %s",
                (result_id,),
            )
            res = cur.fetchone()
            self.assertIsNotNone(res)
            self.assertIsNone(res["classroom_id"])
            self.assertIsNone(res["created_by"])

    def test_rls_enabled_without_policies_and_indexes_created(self):
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname IN ('practice_reviews', 'assessment_results')
                """
            )
            rls = {row["relname"]: row["relrowsecurity"] for row in cur.fetchall()}
            self.assertEqual(rls, {"practice_reviews": True, "assessment_results": True})

            cur.execute(
                """
                SELECT count(*) AS cnt
                FROM pg_policies
                WHERE schemaname = 'public'
                  AND tablename IN ('practice_reviews', 'assessment_results')
                """
            )
            self.assertEqual(cur.fetchone()["cnt"], 0)

            cur.execute(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename IN ('practice_reviews', 'assessment_results')
                """
            )
            indexes = {row["indexname"] for row in cur.fetchall()}
            for expected in (
                "idx_practice_reviews_profile_created",
                "idx_practice_reviews_created_by",
                "idx_assessment_results_profile_created",
                "idx_assessment_results_classroom_id",
                "idx_assessment_results_created_by",
            ):
                self.assertIn(expected, indexes)

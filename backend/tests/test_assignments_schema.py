from datetime import datetime, timezone
from decimal import Decimal
import uuid

from psycopg import errors
from psycopg.types.json import Jsonb

from tests.database import DatabaseTestCase


class AssignmentsSchemaTests(DatabaseTestCase):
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

    def _create_classroom(self, teacher_id: uuid.UUID | None, name: str = "Lớp 6A") -> uuid.UUID:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.classrooms (teacher_id, name, grade_level)
                VALUES (%s, %s, 6)
                RETURNING id
                """,
                (teacher_id, name),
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

    def _create_review(self, profile_id: uuid.UUID) -> uuid.UUID:
        review_id = uuid.uuid4()
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.practice_reviews (id, profile_id, data)
                VALUES (%s, %s, %s::jsonb)
                """,
                (review_id, profile_id, Jsonb({"versions": []})),
            )
        return review_id

    def _create_practice_assignment(
        self,
        classroom_id: uuid.UUID,
        *,
        created_by: uuid.UUID | None = None,
        review_id: uuid.UUID | None = None,
        version_id: str | None = None,
        title: str = "Bài luyện tập 1",
    ) -> uuid.UUID:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assignments
                  (classroom_id, created_by, kind, title, review_id, version_id, paper)
                VALUES (%s, %s, 'practice', %s, %s, %s, %s::jsonb)
                RETURNING id
                """,
                (classroom_id, created_by, title, review_id, version_id, Jsonb({"sections": []})),
            )
            return cur.fetchone()["id"]

    def test_assignments_checks_and_partial_unique_review_version(self):
        teacher_id = self._create_teacher("gv.e1_chk")
        classroom_id = self._create_classroom(teacher_id)
        _, profile_id = self._create_student_and_profile(classroom_id)
        review_id = self._create_review(profile_id)

        # Invalid kind
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assignments (classroom_id, kind, title, paper)
                        VALUES (%s, 'homework', 'Bài 1', %s::jsonb)
                        """,
                        (classroom_id, Jsonb({"sections": []})),
                    )

        # Invalid title (blank / whitespace / > 200 chars)
        for bad_title in ("", "   ", "A" * 201):
            with self.assertRaises(errors.CheckViolation):
                with self.conn.transaction():
                    with self.conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO public.assignments (classroom_id, kind, title, paper)
                            VALUES (%s, 'practice', %s, %s::jsonb)
                            """,
                            (classroom_id, bad_title, Jsonb({"sections": []})),
                        )

        # assignments_content_check: practice without paper, exam without exam_key
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assignments (classroom_id, kind, title, paper)
                        VALUES (%s, 'practice', 'Thiếu đề', NULL)
                        """,
                        (classroom_id,),
                    )

        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assignments (classroom_id, kind, title, exam_key)
                        VALUES (%s, 'exam', 'Thiếu file đề', NULL)
                        """,
                        (classroom_id,),
                    )

        # Valid exam assignment + default document_ids = '{}'
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assignments (classroom_id, kind, title, exam_key)
                VALUES (%s, 'exam', 'Đề kiểm tra 15 phút', 'exams/de1.pdf')
                RETURNING id, document_ids
                """,
                (classroom_id,),
            )
            exam_row = cur.fetchone()
            self.assertIsNotNone(exam_row["id"])
            self.assertEqual(exam_row["document_ids"], [])

        # Partial UNIQUE index on (review_id, version_id) for practice with non-null review_id
        self._create_practice_assignment(classroom_id, review_id=review_id, version_id="v1")
        with self.assertRaises(errors.UniqueViolation):
            with self.conn.transaction():
                self._create_practice_assignment(classroom_id, review_id=review_id, version_id="v1")

        # Different version_id on same review is allowed
        self._create_practice_assignment(classroom_id, review_id=review_id, version_id="v2")

        # Multiple practice assignments with review_id IS NULL are allowed
        self._create_practice_assignment(classroom_id, review_id=None, version_id=None, title="Tự do 1")
        self._create_practice_assignment(classroom_id, review_id=None, version_id=None, title="Tự do 2")

    def test_submissions_checks_and_unique_assignment_student(self):
        classroom_id = self._create_classroom(None)
        student_a, _ = self._create_student_and_profile(classroom_id, "HS A")
        student_b, _ = self._create_student_and_profile(classroom_id, "HS B")
        assignment_id = self._create_practice_assignment(classroom_id)
        now = datetime.now(timezone.utc)

        # Invalid status
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO public.submissions (assignment_id, student_id, status) VALUES (%s, %s, 'done')",
                        (assignment_id, student_a),
                    )

        # Invalid mode
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO public.submissions (assignment_id, student_id, mode) VALUES (%s, %s, 'hybrid')",
                        (assignment_id, student_a),
                    )

        # answers must be a JSON object
        for bad_answers in ([], "abc", 123, True):
            with self.assertRaises(errors.CheckViolation):
                with self.conn.transaction():
                    with self.conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO public.submissions (assignment_id, student_id, answers) VALUES (%s, %s, %s::jsonb)",
                            (assignment_id, student_a, Jsonb(bad_answers)),
                        )

        # score must be in [0, 10]
        for bad_score in (Decimal("-0.01"), Decimal("10.01")):
            with self.assertRaises(errors.CheckViolation):
                with self.conn.transaction():
                    with self.conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO public.submissions (assignment_id, student_id, score) VALUES (%s, %s, %s)",
                            (assignment_id, student_a, bad_score),
                        )

        # attempts >= 0
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO public.submissions (assignment_id, student_id, attempts) VALUES (%s, %s, -1)",
                        (assignment_id, student_a),
                    )

        # Submitted+ statuses require BOTH mode AND submitted_at
        for status in ("submitted", "grading", "graded", "published", "failed"):
            for mode, sub_at in ((None, now), ("online", None)):
                with self.assertRaises(errors.CheckViolation, msg=f"{status} {mode} {sub_at}"):
                    with self.conn.transaction():
                        with self.conn.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO public.submissions
                                  (assignment_id, student_id, status, mode, submitted_at, published_at, result)
                                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                                """,
                                (assignment_id, student_a, status, mode, sub_at, now, Jsonb({"ok": True})),
                            )

        # Published requires BOTH published_at AND result
        for pub_at, res in ((None, Jsonb({"ok": True})), (now, None)):
            with self.assertRaises(errors.CheckViolation):
                with self.conn.transaction():
                    with self.conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO public.submissions
                              (assignment_id, student_id, status, mode, submitted_at, published_at, result)
                            VALUES (%s, %s, 'published', 'online', %s, %s, %s)
                            """,
                            (assignment_id, student_a, now, pub_at, res),
                        )

        # Valid default assigned row + valid published row with boundary score
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.submissions (assignment_id, student_id)
                VALUES (%s, %s)
                RETURNING status, answers, attempts
                """,
                (assignment_id, student_a),
            )
            row_a = cur.fetchone()
            self.assertEqual(row_a["status"], "assigned")
            self.assertEqual(row_a["answers"], {})
            self.assertEqual(row_a["attempts"], 0)

            cur.execute(
                """
                INSERT INTO public.submissions
                  (assignment_id, student_id, status, mode, submitted_at, published_at, result, score)
                VALUES (%s, %s, 'published', 'paper', %s, %s, %s::jsonb, 10.00)
                RETURNING score
                """,
                (assignment_id, student_b, now, now, Jsonb({"questions": []})),
            )
            self.assertEqual(cur.fetchone()["score"], Decimal("10.00"))

        # UNIQUE (assignment_id, student_id)
        with self.assertRaises(errors.UniqueViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO public.submissions (assignment_id, student_id) VALUES (%s, %s)",
                        (assignment_id, student_a),
                    )

    def test_assessment_results_submission_id_unique_and_cascades(self):
        teacher_id = self._create_teacher("gv.e1_cas")
        classroom_id = self._create_classroom(teacher_id, "Lớp 7A")
        student_a, profile_a = self._create_student_and_profile(classroom_id, "HS A")
        student_b, profile_b = self._create_student_and_profile(classroom_id, "HS B")
        review_id = self._create_review(profile_a)
        assignment_id = self._create_practice_assignment(
            classroom_id, created_by=teacher_id, review_id=review_id, version_id="v1"
        )

        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public.submissions (assignment_id, student_id) VALUES (%s, %s) RETURNING id",
                (assignment_id, student_a),
            )
            sub_a = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.submissions (assignment_id, student_id) VALUES (%s, %s) RETURNING id",
                (assignment_id, student_b),
            )
            sub_b = cur.fetchone()["id"]

            # Multiple NULL submission_id allowed in assessment_results
            cur.execute(
                "INSERT INTO public.assessment_results (run_id, profile_id, error) VALUES (%s, %s, 'e1')",
                (uuid.uuid4(), profile_a),
            )
            cur.execute(
                "INSERT INTO public.assessment_results (run_id, profile_id, error) VALUES (%s, %s, 'e2')",
                (uuid.uuid4(), profile_b),
            )

            # Non-null submission_id is UNIQUE
            cur.execute(
                """
                INSERT INTO public.assessment_results (run_id, profile_id, submission_id, source, assessment)
                VALUES (%s, %s, %s, 'submission', %s::jsonb)
                RETURNING id
                """,
                (uuid.uuid4(), profile_a, sub_a, Jsonb({"questions": []})),
            )
            result_id = cur.fetchone()["id"]

        with self.assertRaises(errors.UniqueViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.assessment_results (run_id, profile_id, submission_id, source, error)
                        VALUES (%s, %s, %s, 'submission', 'trùng')
                        """,
                        (uuid.uuid4(), profile_b, sub_a),
                    )

        with self.conn.cursor() as cur:
            # Deleting user and practice_review sets NULL and preserves assignment snapshot
            cur.execute("DELETE FROM public.users WHERE id = %s", (teacher_id,))
            cur.execute("DELETE FROM public.practice_reviews WHERE id = %s", (review_id,))
            cur.execute(
                "SELECT created_by, review_id, paper FROM public.assignments WHERE id = %s",
                (assignment_id,),
            )
            asg = cur.fetchone()
            self.assertIsNone(asg["created_by"])
            self.assertIsNone(asg["review_id"])
            self.assertEqual(asg["paper"], {"sections": []})

            # Deleting student_b cascades to sub_b
            cur.execute("DELETE FROM public.students WHERE id = %s", (student_b,))
            cur.execute("SELECT count(*) AS cnt FROM public.submissions WHERE id = %s", (sub_b,))
            self.assertEqual(cur.fetchone()["cnt"], 0)

            # Deleting classroom cascades to assignment & sub_a, while assessment_results.submission_id -> NULL
            cur.execute("DELETE FROM public.classrooms WHERE id = %s", (classroom_id,))
            cur.execute("SELECT count(*) AS cnt FROM public.assignments WHERE id = %s", (assignment_id,))
            self.assertEqual(cur.fetchone()["cnt"], 0)
            cur.execute("SELECT count(*) AS cnt FROM public.submissions WHERE id = %s", (sub_a,))
            self.assertEqual(cur.fetchone()["cnt"], 0)
            cur.execute(
                "SELECT id, submission_id FROM public.assessment_results WHERE id = %s",
                (result_id,),
            )
            res_row = cur.fetchone()
            self.assertIsNotNone(res_row)
            self.assertIsNone(res_row["submission_id"])

    def test_rls_enabled_without_policies_and_indexes_created(self):
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname IN ('assignments', 'submissions')
                """
            )
            rls = {row["relname"]: row["relrowsecurity"] for row in cur.fetchall()}
            self.assertEqual(rls, {"assignments": True, "submissions": True})

            cur.execute(
                """
                SELECT count(*) AS cnt
                FROM pg_policies
                WHERE schemaname = 'public'
                  AND tablename IN ('assignments', 'submissions')
                """
            )
            self.assertEqual(cur.fetchone()["cnt"], 0)

            cur.execute(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename IN ('assignments', 'submissions')
                """
            )
            indexes = {row["indexname"]: row["indexdef"] for row in cur.fetchall()}
            for expected in (
                "idx_assignments_classroom_created",
                "idx_assignments_created_by",
                "uq_assignments_practice_review_version",
                "idx_submissions_student_id",
                "idx_submissions_submitted_at",
            ):
                self.assertIn(expected, indexes)
            self.assertIn("WHERE", indexes["uq_assignments_practice_review_version"])
            self.assertIn("WHERE", indexes["idx_submissions_submitted_at"])

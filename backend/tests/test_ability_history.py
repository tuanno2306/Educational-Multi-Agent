from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import errors, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import auth
from app.ability_scores import apply_scores
from app.main import create_app
from app.migrate import DEFAULT_MIGRATIONS_DIR, migrate
from app.routers import classrooms as classrooms_router
from app.routers import history as history_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase, _replace_dbname


class AbilityHistoryMigrationAndSchemaTests(DatabaseTestCase):
    def _create_empty_database(self) -> str:
        db_name = f"eduagent_test_{secrets.token_hex(6)}"
        admin_url = self._admin_database_url

        def _drop() -> None:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(db_name)
                    )
                )

        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        self.addCleanup(_drop)
        return _replace_dbname(admin_url, db_name)

    def test_migration_006_backfills_existing_profiles_without_touching_existing_tables(self):
        db_url = self._create_empty_database()
        with tempfile.TemporaryDirectory() as pre_dir:
            for path in sorted(DEFAULT_MIGRATIONS_DIR.iterdir()):
                if path.is_file() and path.name < "006_":
                    shutil.copy2(path, Path(pre_dir) / path.name)
            applied_pre = migrate(db_url, migrations_dir=pre_dir)
            self.assertEqual(applied_pre, ["001", "002", "003", "004", "005"])

        historical_ts = datetime(2026, 2, 10, 9, 30, 0, tzinfo=timezone.utc)
        with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            tree_id = cur.fetchone()["id"]
            cur.execute(
                "SELECT code FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                (tree_id,),
            )
            dims = [r["code"] for r in cur.fetchall()]
            self.assertEqual(len(dims), 5)

            cur.execute(
                "INSERT INTO public.classrooms (name, grade_level) VALUES ('Lớp 6A', 6) RETURNING id"
            )
            classroom_id = cur.fetchone()["id"]

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS Có Điểm', 6) RETURNING id",
                (classroom_id,),
            )
            s1 = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                (s1, tree_id),
            )
            p1 = cur.fetchone()["id"]

            initial_map = {
                dims[0]: 7.5,
                dims[1]: 6.25,
                dims[2]: 5.0,
                dims[3]: 8.0,
                dims[4]: 4.75,
            }
            cur.execute(
                "SELECT public.teacher_update_student_profile(%s, %s::jsonb, NULL, NULL, NULL, NULL)",
                (p1, Jsonb(initial_map)),
            )
            cur.execute(
                "UPDATE public.student_profiles SET updated_at = %s WHERE id = %s",
                (historical_ts, p1),
            )

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS Chưa Có Điểm', 6) RETURNING id",
                (classroom_id,),
            )
            s2 = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                (s2, tree_id),
            )
            p2 = cur.fetchone()["id"]
            conn.commit()

            def snapshot():
                cur.execute("SELECT * FROM public.students ORDER BY id")
                students_rows = cur.fetchall()
                cur.execute("SELECT * FROM public.student_profiles ORDER BY id")
                profiles_rows = cur.fetchall()
                cur.execute("SELECT * FROM public.student_ability_scores ORDER BY id")
                scores_rows = cur.fetchall()
                return students_rows, profiles_rows, scores_rows

            before = snapshot()

        self.assertEqual(migrate(db_url)[0], "006")
        self.assertEqual(migrate(db_url), [])

        with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM public.students ORDER BY id")
            after_students = cur.fetchall()
            cur.execute("SELECT * FROM public.student_profiles ORDER BY id")
            after_profiles = cur.fetchall()
            cur.execute("SELECT * FROM public.student_ability_scores ORDER BY id")
            after_scores = cur.fetchall()
            self.assertEqual((after_students, after_profiles, after_scores), before)

            cur.execute("SELECT * FROM public.ability_score_history ORDER BY id")
            rows = cur.fetchall()
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["profile_id"], p1)
            self.assertEqual(row["source"], "initial")
            self.assertIsNone(row["changed_by"])
            self.assertIsNone(row["proposal_id"])
            self.assertEqual(row["created_at"], historical_ts)
            self.assertEqual(row["total_score"], Decimal("31.50"))
            self.assertEqual(set(row["scores"].keys()), set(dims))
            for code, expected in initial_map.items():
                val = row["scores"][code]
                self.assertIsInstance(val, (int, float))
                self.assertNotIsInstance(val, bool)
                self.assertEqual(val, expected)

            cur.execute("SELECT count(*) AS cnt FROM public.ability_score_history WHERE profile_id = %s", (p2,))
            self.assertEqual(cur.fetchone()["cnt"], 0)

    def test_constraints_cascades_rls_and_indexes(self):
        now = datetime.now(timezone.utc)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            tree_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES ('gv.schema_h1', 'hash', 'GV Schema', 'teacher', false)
                RETURNING id
                """
            )
            teacher_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 7A', 7) RETURNING id",
                (teacher_id,),
            )
            class_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS A', 7) RETURNING id",
                (class_id,),
            )
            student_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                (student_id, tree_id),
            )
            profile_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.assignments (classroom_id, created_by, kind, title, paper)
                VALUES (%s, %s, 'practice', 'Đề kiểm tra 1', %s::jsonb)
                RETURNING id
                """,
                (class_id, teacher_id, Jsonb({"sections": []})),
            )
            assignment_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.submissions (assignment_id, student_id) VALUES (%s, %s) RETURNING id",
                (assignment_id, student_id),
            )
            sub_id = cur.fetchone()["id"]

            # ability_score_history CHECKs
            with self.assertRaises(errors.CheckViolation):
                with conn.transaction():
                    cur.execute(
                        "INSERT INTO public.ability_score_history (profile_id, scores, source) VALUES (%s, '{}'::jsonb, 'invalid')",
                        (profile_id,),
                    )
            for bad_scores in ([], "abc", 123):
                with self.assertRaises(errors.CheckViolation):
                    with conn.transaction():
                        cur.execute(
                            "INSERT INTO public.ability_score_history (profile_id, scores, source) VALUES (%s, %s::jsonb, 'teacher')",
                            (profile_id, Jsonb(bad_scores)),
                        )

            # ability_proposals CHECKs: status, changes array, (status='pending') = (decided_at IS NULL)
            with self.assertRaises(errors.CheckViolation):
                with conn.transaction():
                    cur.execute(
                        "INSERT INTO public.ability_proposals (profile_id, submission_id, status, changes) VALUES (%s, %s, 'unknown', '[]'::jsonb)",
                        (profile_id, sub_id),
                    )
            for bad_changes in ({}, "abc", 1):
                with self.assertRaises(errors.CheckViolation):
                    with conn.transaction():
                        cur.execute(
                            "INSERT INTO public.ability_proposals (profile_id, submission_id, status, changes) VALUES (%s, %s, 'pending', %s::jsonb)",
                            (profile_id, sub_id, Jsonb(bad_changes)),
                        )
            for status, decided_at in (
                ("pending", now),
                ("accepted", None),
                ("dismissed", None),
            ):
                with self.assertRaises(errors.CheckViolation, msg=f"{status} {decided_at}"):
                    with conn.transaction():
                        cur.execute(
                            """
                            INSERT INTO public.ability_proposals (profile_id, submission_id, status, changes, decided_at)
                            VALUES (%s, %s, %s, '[]'::jsonb, %s)
                            """,
                            (profile_id, sub_id, status, decided_at),
                        )

            # Valid accepted proposal + UNIQUE submission_id
            cur.execute(
                """
                INSERT INTO public.ability_proposals
                  (profile_id, submission_id, status, changes, summary, decided_by, decided_at)
                VALUES (%s, %s, 'accepted', %s::jsonb, 'Tăng điểm', %s, %s)
                RETURNING id
                """,
                (profile_id, sub_id, Jsonb([]), teacher_id, now),
            )
            proposal_id = cur.fetchone()["id"]
            with self.assertRaises(errors.UniqueViolation):
                with conn.transaction():
                    cur.execute(
                        """
                        INSERT INTO public.ability_proposals (profile_id, submission_id, status, changes)
                        VALUES (%s, %s, 'pending', '[]'::jsonb)
                        """,
                        (profile_id, sub_id),
                    )

            # Link history to proposal and user
            cur.execute(
                """
                INSERT INTO public.ability_score_history
                  (profile_id, scores, total_score, source, changed_by, proposal_id)
                VALUES (%s, %s::jsonb, 30.00, 'proposal', %s, %s)
                RETURNING id
                """,
                (profile_id, Jsonb({"a": 6.0}), teacher_id, proposal_id),
            )
            hist_id = cur.fetchone()["id"]

            # Delete user -> SET NULL on changed_by and decided_by
            cur.execute("DELETE FROM public.users WHERE id = %s", (teacher_id,))
            cur.execute("SELECT changed_by FROM public.ability_score_history WHERE id = %s", (hist_id,))
            self.assertIsNone(cur.fetchone()["changed_by"])
            cur.execute("SELECT decided_by FROM public.ability_proposals WHERE id = %s", (proposal_id,))
            self.assertIsNone(cur.fetchone()["decided_by"])

            # Delete submission -> CASCADE deletes proposal -> SET NULL on history.proposal_id (history kept)
            cur.execute("DELETE FROM public.submissions WHERE id = %s", (sub_id,))
            cur.execute("SELECT count(*) AS cnt FROM public.ability_proposals WHERE id = %s", (proposal_id,))
            self.assertEqual(cur.fetchone()["cnt"], 0)
            cur.execute("SELECT id, proposal_id FROM public.ability_score_history WHERE id = %s", (hist_id,))
            kept = cur.fetchone()
            self.assertIsNotNone(kept)
            self.assertIsNone(kept["proposal_id"])

            # Delete profile -> CASCADE deletes history
            cur.execute("DELETE FROM public.student_profiles WHERE id = %s", (profile_id,))
            cur.execute("SELECT count(*) AS cnt FROM public.ability_score_history WHERE id = %s", (hist_id,))
            self.assertEqual(cur.fetchone()["cnt"], 0)

            # RLS enabled without policies
            cur.execute(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname IN ('ability_proposals', 'ability_score_history')
                """
            )
            self.assertEqual(
                {r["relname"]: r["relrowsecurity"] for r in cur.fetchall()},
                {"ability_proposals": True, "ability_score_history": True},
            )
            cur.execute(
                """
                SELECT count(*) AS cnt
                FROM pg_policies
                WHERE schemaname = 'public'
                  AND tablename IN ('ability_proposals', 'ability_score_history')
                """
            )
            self.assertEqual(cur.fetchone()["cnt"], 0)

            # Required indexes
            cur.execute(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename IN ('ability_proposals', 'ability_score_history')
                """
            )
            idx_names = {r["indexname"] for r in cur.fetchall()}
            for expected in (
                "idx_ability_proposals_profile_status",
                "idx_ability_proposals_decided_by",
                "ability_proposals_submission_id_key",
                "idx_ability_score_history_profile_created",
                "idx_ability_score_history_changed_by",
                "idx_ability_score_history_proposal_id",
            ):
                self.assertIn(expected, idx_names)

            conn.rollback()


class AbilityScoresAndApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, classrooms_router, history_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_fixtures()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.ability_score_history")
            cur.execute("DELETE FROM public.ability_proposals")
            cur.execute("DELETE FROM public.submissions")
            cur.execute("DELETE FROM public.assignments")
            cur.execute("DELETE FROM public.student_ability_scores")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            cur.execute("DELETE FROM public.ability_trees WHERE tree_code = 'test_other_tree'")
            conn.commit()

    def _seed_fixtures(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            self.tree_id = cur.fetchone()["id"]
            cur.execute(
                "SELECT code, name_vi FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                (self.tree_id,),
            )
            self.dims = cur.fetchall()
            self.dim_codes = [d["code"] for d in self.dims]

            def add_user(username: str, full_name: str, role: str, student_id: UUID | None = None) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.users (username, password_hash, full_name, role, student_id, must_change_password)
                    VALUES (%s, %s, %s, %s, %s, false)
                    RETURNING id
                    """,
                    (username, pw_hash, full_name, role, student_id),
                )
                return cur.fetchone()["id"]

            self.teacher1 = add_user("gv.h1_one", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.h1_two", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.h1", "Quản trị H1", "admin")

            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 6A', 6) RETURNING id",
                (self.teacher1,),
            )
            self.class1 = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 6B', 6) RETURNING id",
                (self.teacher2,),
            )
            self.class2 = cur.fetchone()["id"]

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS Một', 6) RETURNING id",
                (self.class1,),
            )
            self.student1 = cur.fetchone()["id"]
            self.student1_user = add_user("hs.h1_one", "HS Một", "student", self.student1)

            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id, plain_text_profile) VALUES (%s, %s, 'Ban đầu') RETURNING id",
                (self.student1, self.tree_id),
            )
            self.profile1 = cur.fetchone()["id"]

            # Seed initial scores via apply_scores
            init_scores = {
                self.dim_codes[0]: 7.0,
                self.dim_codes[1]: 5.0,
                self.dim_codes[2]: 6.0,
                self.dim_codes[3]: 5.0,
                self.dim_codes[4]: 5.0,
            }
            changed = apply_scores(
                cur,
                self.profile1,
                scores=init_scores,
                plain_text_profile="Ban đầu",
                input_mode="hybrid",
                source="initial",
                changed_by=self.teacher1,
            )
            self.assertTrue(changed)
            conn.commit()

    def test_apply_scores_validation_unchanged_and_rollback(self):
        with self.connect() as conn, conn.cursor() as cur:
            # Create another ability tree with its own dimension code
            cur.execute(
                """
                INSERT INTO public.ability_trees (tree_code, name_vi, is_active)
                VALUES ('test_other_tree', 'Cây khác', false)
                RETURNING id
                """
            )
            other_tree_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.ability_dimensions (ability_tree_id, code, name_vi, description_vi, display_order)
                VALUES (%s, 'other_tree_dim', 'Năng lực khác', 'Mô tả', 1)
                """,
                (other_tree_id,),
            )
            conn.commit()

            # scores=None updates note without writing history
            self.assertFalse(
                apply_scores(
                    cur,
                    self.profile1,
                    scores=None,
                    plain_text_profile="Chỉ sửa ghi chú",
                    input_mode=None,
                    source="teacher",
                    changed_by=self.teacher1,
                )
            )
            cur.execute("SELECT plain_text_profile FROM public.student_profiles WHERE id = %s", (self.profile1,))
            self.assertEqual(cur.fetchone()["plain_text_profile"], "Chỉ sửa ghi chú")

            # 7 vs 7.00 vs 7.004 -> unchanged, no new history
            for same_val in (7, 7.0, Decimal("7.00"), 7.004):
                self.assertFalse(
                    apply_scores(
                        cur,
                        self.profile1,
                        scores={self.dim_codes[0]: same_val},
                        plain_text_profile=None,
                        input_mode=None,
                        source="teacher",
                        changed_by=self.teacher1,
                    )
                )
            # Empty dict -> unchanged
            self.assertFalse(
                apply_scores(
                    cur,
                    self.profile1,
                    scores={},
                    plain_text_profile=None,
                    input_mode=None,
                    source="teacher",
                    changed_by=self.teacher1,
                )
            )
            conn.commit()

            cur.execute("SELECT count(*) AS cnt FROM public.ability_score_history WHERE profile_id = %s", (self.profile1,))
            self.assertEqual(cur.fetchone()["cnt"], 1)

            # Invalid inputs -> ValueError
            bad_cases = [
                {"ma_la": 5.0},
                {"other_tree_dim": 5.0},
                {self.dim_codes[0]: True},
                {self.dim_codes[0]: False},
                {self.dim_codes[0]: float("nan")},
                {self.dim_codes[0]: float("inf")},
                {self.dim_codes[0]: float("-inf")},
                {self.dim_codes[0]: Decimal("NaN")},
                {self.dim_codes[0]: Decimal("Infinity")},
                {self.dim_codes[0]: 0},
                {self.dim_codes[0]: 0.999},
                {self.dim_codes[0]: -1},
                {self.dim_codes[0]: 10.001},
                {self.dim_codes[0]: 11},
                {self.dim_codes[0]: "7"},
                {self.dim_codes[0]: None},
            ]
            for bad in bad_cases:
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        apply_scores(
                            cur,
                            self.profile1,
                            scores=bad,
                            plain_text_profile=None,
                            input_mode=None,
                            source="teacher",
                            changed_by=self.teacher1,
                        )
            conn.rollback()

            # Rollback discards both score change and history row
            self.assertTrue(
                apply_scores(
                    cur,
                    self.profile1,
                    scores={self.dim_codes[0]: 9.5},
                    plain_text_profile=None,
                    input_mode=None,
                    source="teacher",
                    changed_by=self.teacher1,
                )
            )
            conn.rollback()

            cur.execute(
                """
                SELECT sas.score
                FROM public.student_ability_scores sas
                JOIN public.ability_dimensions ad ON ad.id = sas.dimension_id
                WHERE sas.student_profile_id = %s AND ad.code = %s
                """,
                (self.profile1, self.dim_codes[0]),
            )
            self.assertEqual(cur.fetchone()["score"], Decimal("7.00"))
            cur.execute("SELECT count(*) AS cnt FROM public.ability_score_history WHERE profile_id = %s", (self.profile1,))
            self.assertEqual(cur.fetchone()["cnt"], 1)

    def test_concurrent_updates_from_two_connections_preserve_order_without_loss(self):
        locked_event = threading.Event()
        errors_caught: list[BaseException] = []
        results: dict[str, bool] = {}

        def worker_first():
            try:
                with self.connect() as conn, conn.cursor() as cur:
                    changed = apply_scores(
                        cur,
                        self.profile1,
                        scores={self.dim_codes[0]: 8.0},
                        plain_text_profile=None,
                        input_mode=None,
                        source="teacher",
                        changed_by=self.teacher1,
                    )
                    results["first"] = changed
                    locked_event.set()
                    time.sleep(0.15)
                    conn.commit()
            except BaseException as exc:
                locked_event.set()
                errors_caught.append(exc)

        def worker_second():
            try:
                locked_event.wait(timeout=5)
                with self.connect() as conn, conn.cursor() as cur:
                    changed = apply_scores(
                        cur,
                        self.profile1,
                        scores={self.dim_codes[0]: 9.0},
                        plain_text_profile=None,
                        input_mode=None,
                        source="teacher",
                        changed_by=self.teacher1,
                    )
                    results["second"] = changed
                    conn.commit()
            except BaseException as exc:
                errors_caught.append(exc)

        t1 = threading.Thread(target=worker_first)
        t2 = threading.Thread(target=worker_second)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        self.assertEqual(errors_caught, [])
        self.assertEqual(results, {"first": True, "second": True})

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, source, scores, total_score, created_at
                FROM public.ability_score_history
                WHERE profile_id = %s
                ORDER BY created_at ASC, id ASC
                """,
                (self.profile1,),
            )
            rows = cur.fetchall()
            self.assertEqual(len(rows), 3)
            self.assertEqual([r["scores"][self.dim_codes[0]] for r in rows], [7.0, 8.0, 9.0])
            self.assertLess(rows[1]["id"], rows[2]["id"])
            self.assertLessEqual(rows[1]["created_at"], rows[2]["created_at"])

            # Second concurrent test: second connection sends the exact same score first just committed
            locked_event.clear()
            results.clear()

            def worker_same_first():
                try:
                    with self.connect() as conn, conn.cursor() as cur:
                        results["same_first"] = apply_scores(
                            cur,
                            self.profile1,
                            scores={self.dim_codes[0]: 9.5},
                            plain_text_profile=None,
                            input_mode=None,
                            source="teacher",
                            changed_by=self.teacher1,
                        )
                        locked_event.set()
                        time.sleep(0.15)
                        conn.commit()
                except BaseException as exc:
                    locked_event.set()
                    errors_caught.append(exc)

            def worker_same_second():
                try:
                    locked_event.wait(timeout=5)
                    with self.connect() as conn, conn.cursor() as cur:
                        results["same_second"] = apply_scores(
                            cur,
                            self.profile1,
                            scores={self.dim_codes[0]: 9.5},
                            plain_text_profile=None,
                            input_mode=None,
                            source="teacher",
                            changed_by=self.teacher1,
                        )
                        conn.commit()
                except BaseException as exc:
                    errors_caught.append(exc)

            t3 = threading.Thread(target=worker_same_first)
            t4 = threading.Thread(target=worker_same_second)
            t3.start()
            t4.start()
            t3.join(timeout=10)
            t4.join(timeout=10)

            self.assertEqual(errors_caught, [])
            self.assertEqual(results, {"same_first": True, "same_second": False})
            cur.execute(
                "SELECT count(*) AS cnt FROM public.ability_score_history WHERE profile_id = %s",
                (self.profile1,),
            )
            self.assertEqual(cur.fetchone()["cnt"], 4)

    def test_classrooms_endpoints_history_and_400_validation(self):
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            # Reject unknown dimension code on create_student (and rollback)
            bad_create_code = self.client.post(
                "/api/students",
                json={
                    "classroom_id": str(self.class1),
                    "full_name": "HS Lỗi Mã",
                    "grade_level": 6,
                    "initial_scores": {"khong_co_ma_nay": 6.0},
                },
            )
            self.assertEqual(bad_create_code.status_code, 400)

            bad_create_range = self.client.post(
                "/api/students",
                json={
                    "classroom_id": str(self.class1),
                    "full_name": "HS Lỗi Điểm",
                    "grade_level": 6,
                    "initial_scores": {self.dim_codes[0]: 10.5},
                },
            )
            self.assertEqual(bad_create_range.status_code, 400)

            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT count(*) AS cnt FROM public.students WHERE classroom_id = %s", (self.class1,))
                self.assertEqual(cur.fetchone()["cnt"], 1)

            # Valid create_student writes initial history with changed_by = teacher1
            created = self.client.post(
                "/api/students",
                json={
                    "classroom_id": str(self.class1),
                    "full_name": "HS Hợp Lệ",
                    "grade_level": 6,
                    "initial_scores": {self.dim_codes[0]: 7.0},
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            new_profile_id = created.json()["student_profile_id"]

            # Note-only update does not add history
            note_resp = self.client.patch(
                f"/api/profiles/{new_profile_id}/teacher-update",
                json={"plain_text_profile": "Ghi chú mới"},
            )
            self.assertEqual(note_resp.status_code, 200, note_resp.text)

            # Same score (7 vs 7.00) does not add history
            same_resp = self.client.patch(
                f"/api/profiles/{new_profile_id}/teacher-update",
                json={"ability_scores": {self.dim_codes[0]: 7}},
            )
            self.assertEqual(same_resp.status_code, 200, same_resp.text)

            # Invalid dimension / out-of-range score -> 400
            for bad_scores in (
                {"ma_la": 5.0},
                {self.dim_codes[0]: 0},
                {self.dim_codes[0]: 10.1},
            ):
                bad_patch = self.client.patch(
                    f"/api/profiles/{new_profile_id}/teacher-update",
                    json={"ability_scores": bad_scores},
                )
                self.assertEqual(bad_patch.status_code, 400, bad_patch.text)

            # Actual score change -> writes teacher history
            ok_patch = self.client.patch(
                f"/api/profiles/{new_profile_id}/teacher-update",
                json={"ability_scores": {self.dim_codes[0]: 8.5}},
            )
            self.assertEqual(ok_patch.status_code, 200, ok_patch.text)

            hist = self.client.get(f"/api/profiles/{new_profile_id}/ability-history")
            self.assertEqual(hist.status_code, 200, hist.text)
            body = hist.json()
            self.assertEqual(len(body["items"]), 2)
            self.assertEqual([i["source"] for i in body["items"]], ["initial", "teacher"])
            self.assertEqual(body["items"][0]["scores"][self.dim_codes[0]], 7.0)
            self.assertEqual(body["items"][1]["scores"][self.dim_codes[0]], 8.5)
            self.assertEqual(body["items"][0]["changed_by_name"], "Giáo viên Một")
            self.assertEqual(body["items"][1]["changed_by_name"], "Giáo viên Một")
            self.assertEqual(len(body["items"][1]["scores"]), 5)

    def test_ability_history_api_shape_submission_title_limit_200_and_auth(self):
        base = datetime(2026, 5, 1, 8, 0, tzinfo=timezone.utc)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assignments (classroom_id, created_by, kind, title, paper)
                VALUES (%s, %s, 'practice', 'Bài kiểm tra giữa kỳ', %s::jsonb)
                RETURNING id
                """,
                (self.class1, self.teacher1, Jsonb({"sections": []})),
            )
            asg_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.submissions (assignment_id, student_id) VALUES (%s, %s) RETURNING id",
                (asg_id, self.student1),
            )
            sub_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.ability_proposals
                  (profile_id, submission_id, status, changes, decided_by, decided_at)
                VALUES (%s, %s, 'accepted', '[]'::jsonb, %s, %s)
                RETURNING id
                """,
                (self.profile1, sub_id, self.teacher1, base),
            )
            proposal_id = cur.fetchone()["id"]

            apply_scores(
                cur,
                self.profile1,
                scores={self.dim_codes[1]: 7.25},
                plain_text_profile=None,
                input_mode=None,
                source="proposal",
                changed_by=self.teacher1,
                proposal_id=proposal_id,
            )
            conn.commit()

        # Unauthenticated -> 401
        self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}/ability-history").status_code, 401)
        # Student -> 403
        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}/ability-history").status_code, 403)
        # Other teacher -> 404
        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}/ability-history").status_code, 404)
        # Admin -> 200
        with signed_in(self.app, role="admin", user_id=self.admin):
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}/ability-history").status_code, 200)

        # Owning teacher -> 200 with exact shape and submission_title
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self.client.get(f"/api/profiles/{self.profile1}/ability-history")
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertEqual(set(body.keys()), {"dimensions", "items"})
            self.assertEqual(
                body["dimensions"],
                [{"code": d["code"], "name": d["name_vi"]} for d in self.dims],
            )
            items = body["items"]
            self.assertEqual(len(items), 2)
            expected_item_keys = {
                "id",
                "created_at",
                "source",
                "scores",
                "total_score",
                "changed_by_name",
                "submission_title",
            }
            for item in items:
                self.assertEqual(set(item.keys()), expected_item_keys)
            self.assertEqual(items[0]["source"], "initial")
            self.assertIsNone(items[0]["submission_title"])
            self.assertEqual(items[1]["source"], "proposal")
            self.assertEqual(items[1]["submission_title"], "Bài kiểm tra giữa kỳ")
            self.assertEqual(items[1]["total_score"], 30.25)

        # Limit 200 newest returned oldest -> newest
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS 205', 6) RETURNING id",
                (self.class1,),
            )
            s_many = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                (s_many, self.tree_id),
            )
            p_many = cur.fetchone()["id"]
            for i in range(1, 206):
                cur.execute(
                    """
                    INSERT INTO public.ability_score_history
                      (profile_id, scores, total_score, source, created_at)
                    VALUES (%s, %s::jsonb, %s, 'teacher', %s)
                    """,
                    (p_many, Jsonb({self.dim_codes[0]: i}), Decimal("25.00"), base + timedelta(minutes=i)),
                )
            conn.commit()

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp_many = self.client.get(f"/api/profiles/{p_many}/ability-history")
            self.assertEqual(resp_many.status_code, 200, resp_many.text)
            many_items = resp_many.json()["items"]
            self.assertEqual(len(many_items), 200)
            vals = [item["scores"][self.dim_codes[0]] for item in many_items]
            self.assertEqual(vals, list(range(6, 206)))


if __name__ == "__main__":
    import unittest

    unittest.main()

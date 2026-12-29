import secrets
import tempfile
import uuid

import psycopg
from psycopg import errors, sql
from psycopg.rows import dict_row

from app.migrate import migrate
from tests.database import DatabaseTestCase, _replace_dbname


class AccountsSchemaTests(DatabaseTestCase):
    def setUp(self) -> None:
        self.conn = self.connect()
        self.addCleanup(self._cleanup_conn)

    def _cleanup_conn(self) -> None:
        try:
            self.conn.rollback()
        finally:
            self.conn.close()

    def _insert_user(
        self,
        username: str,
        *,
        full_name: str = "Nguyễn Văn A",
        role: str = "teacher",
        student_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, student_id)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (username, "hash_placeholder", full_name, role, student_id),
            )
            return cur.fetchone()["id"]

    def _insert_student(self, full_name: str = "Học sinh A", grade_level: int = 7) -> uuid.UUID:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.students (full_name, grade_level)
                VALUES (%s, %s)
                RETURNING id
                """,
                (full_name, grade_level),
            )
            return cur.fetchone()["id"]

    def test_username_uppercase_or_too_short_rejected(self):
        for bad_username in ("GiaoVien1", "AB", "ab", ".abc", "a" * 65):
            with self.assertRaises(errors.CheckViolation):
                with self.conn.transaction():
                    self._insert_user(bad_username)

        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                self._insert_user("hop.le_01", full_name="   ")

        user_id = self._insert_user("hop.le_01")
        self.assertIsNotNone(user_id)

    def test_duplicate_username_rejected(self):
        self._insert_user("gv_trung")
        with self.assertRaises(errors.UniqueViolation):
            with self.conn.transaction():
                self._insert_user("gv_trung")

    def test_unknown_role_rejected(self):
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                self._insert_user("role_la_01", role="principal")

    def test_student_link_rules(self):
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                self._insert_user("hs_thieu_id", role="student", student_id=None)

        student_id = self._insert_student()
        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                self._insert_user("gv_co_hs", role="teacher", student_id=student_id)

        with self.assertRaises(errors.CheckViolation):
            with self.conn.transaction():
                self._insert_user("admin_co_hs", role="admin", student_id=student_id)

        student_user_id = self._insert_user("hs_hop_le", role="student", student_id=student_id)
        self.assertIsNotNone(student_user_id)

        for bad_hash in ("a" * 63, "A" * 64, "g" * 64):
            with self.assertRaises(errors.CheckViolation):
                with self.conn.transaction():
                    with self.conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO public.sessions (token_hash, user_id, expires_at)
                            VALUES (%s, %s, now() + interval '1 day')
                            """,
                            (bad_hash, student_user_id),
                        )

    def test_delete_user_cascades_sessions_and_nullifies_classroom_and_document(self):
        teacher_id = self._insert_user("gv_xoa_01", role="teacher")
        token_hash = "a" * 64
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.sessions (token_hash, user_id, expires_at)
                VALUES (%s, %s, now() + interval '1 day')
                """,
                (token_hash, teacher_id),
            )
            cur.execute(
                """
                INSERT INTO public.classrooms (teacher_id, name, grade_level)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (teacher_id, "Lớp 8A", 8),
            )
            classroom_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.documents (title, doc_type, grade_level, uploaded_by)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                ("Đề cương Toán 8", "syllabus", 8, teacher_id),
            )
            document_id = cur.fetchone()["id"]

            cur.execute("DELETE FROM public.users WHERE id = %s", (teacher_id,))

            cur.execute("SELECT count(*) AS cnt FROM public.sessions WHERE token_hash = %s", (token_hash,))
            self.assertEqual(cur.fetchone()["cnt"], 0)

            cur.execute("SELECT id, name, teacher_id FROM public.classrooms WHERE id = %s", (classroom_id,))
            classroom = cur.fetchone()
            self.assertIsNotNone(classroom)
            self.assertEqual(classroom["name"], "Lớp 8A")
            self.assertIsNone(classroom["teacher_id"])

            cur.execute("SELECT id, title, uploaded_by FROM public.documents WHERE id = %s", (document_id,))
            doc = cur.fetchone()
            self.assertIsNotNone(doc)
            self.assertEqual(doc["title"], "Đề cương Toán 8")
            self.assertIsNone(doc["uploaded_by"])

    def test_nonexistent_teacher_id_rejected(self):
        with self.assertRaises(errors.ForeignKeyViolation):
            with self.conn.transaction():
                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.classrooms (teacher_id, name, grade_level)
                        VALUES (%s, %s, %s)
                        """,
                        (uuid.uuid4(), "Lớp lỗi FK", 6),
                    )

    def test_rls_enabled_on_users_and_sessions(self):
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname IN ('users', 'sessions')
                ORDER BY c.relname
                """
            )
            rows = {row["relname"]: row["relrowsecurity"] for row in cur.fetchall()}
            self.assertEqual(rows, {"sessions": True, "users": True})

            cur.execute(
                """
                SELECT count(*) AS cnt
                FROM pg_policies
                WHERE schemaname = 'public' AND tablename IN ('users', 'sessions')
                """
            )
            self.assertEqual(cur.fetchone()["cnt"], 0)

    def test_migrate_002_preserves_existing_baseline_data(self):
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
        db_url = _replace_dbname(admin_url, db_name)

        with tempfile.TemporaryDirectory() as empty_dir:
            applied_base = migrate(db_url, migrations_dir=empty_dir)
            self.assertEqual(applied_base, ["001"])

        with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s) AS t", ("public.users",))
            self.assertIsNone(cur.fetchone()["t"])
            cur.execute(
                """
                INSERT INTO public.classrooms (name, grade_level)
                VALUES (%s, %s)
                RETURNING id
                """,
                ("Lớp 7B", 7),
            )
            classroom_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.students (classroom_id, full_name, grade_level)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (classroom_id, "Trần Minh Quân", 7),
            )
            student_id = cur.fetchone()["id"]
            conn.commit()

        applied_after = migrate(db_url)
        self.assertEqual(applied_after[0], "002")

        with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
            cur.execute("SELECT id, name, teacher_id FROM public.classrooms WHERE id = %s", (classroom_id,))
            classroom = cur.fetchone()
            self.assertIsNotNone(classroom)
            self.assertEqual(classroom["name"], "Lớp 7B")
            self.assertIsNone(classroom["teacher_id"])

            cur.execute("SELECT id, classroom_id, full_name FROM public.students WHERE id = %s", (student_id,))
            student = cur.fetchone()
            self.assertIsNotNone(student)
            self.assertEqual(student["classroom_id"], classroom_id)
            self.assertEqual(student["full_name"], "Trần Minh Quân")

    def test_migrate_002_fails_on_orphan_classroom_teacher_id(self):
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
        db_url = _replace_dbname(admin_url, db_name)

        with tempfile.TemporaryDirectory() as empty_dir:
            migrate(db_url, migrations_dir=empty_dir)

        with psycopg.connect(db_url) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, %s, %s)",
                (uuid.uuid4(), "Lớp mồ côi", 6),
            )
            conn.commit()

        with self.assertRaises(errors.ForeignKeyViolation):
            migrate(db_url)

        with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s) AS t", ("public.users",))
            self.assertIsNone(cur.fetchone()["t"])

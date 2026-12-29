import secrets
import tempfile
import unittest
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from app.migrate import BASELINE_FILE, LOCAL_DATABASE_URL, is_local, migrate
from tests.database import DatabaseTestCase, _replace_dbname


class MigrateUnitTests(unittest.TestCase):
    def test_is_local_rules(self):
        self.assertTrue(is_local(LOCAL_DATABASE_URL))
        self.assertTrue(is_local("postgresql://u:p@localhost:5434/eduagent"))
        self.assertTrue(is_local("postgresql://u:p@[::1]:5434/eduagent"))
        self.assertTrue(is_local("postgresql://u:p@127.0.0.1:5434,localhost:5435/eduagent"))
        self.assertTrue(is_local("postgresql://u:p@localhost:5434/eduagent?hostaddr=127.0.0.1"))

        self.assertFalse(is_local("postgresql://u:p@db.remote.example:5432/postgres"))
        self.assertFalse(is_local("postgresql://u:p@127.0.0.1:5434,db.remote.example:5432/eduagent"))
        self.assertFalse(is_local("postgresql:///eduagent"))
        self.assertFalse(is_local("postgresql://u:p@/eduagent"))
        self.assertFalse(is_local("postgresql://u:p@localhost:5434/eduagent?hostaddr=10.0.0.1"))
        self.assertFalse(is_local("postgresql://u:p@localhost:5434/eduagent?hostaddr=127.0.0.1,10.0.0.1"))
        self.assertFalse(is_local(""))

    def test_rejects_remote_without_leaking_password(self):
        secret = "mat-khau-bi-mat-999"
        remote_url = f"postgresql://postgres:{secret}@db.example.com:5432/postgres"
        with self.assertRaises(ValueError) as ctx:
            migrate(remote_url)
        message = str(ctx.exception)
        self.assertNotIn(secret, message)
        self.assertNotIn("db.example.com", message)

    def test_rejects_duplicate_migration_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "900_first.sql").write_text("SELECT 1;", encoding="utf-8")
            (Path(folder) / "900_second.sql").write_text("SELECT 2;", encoding="utf-8")
            with self.assertRaises(ValueError):
                migrate(LOCAL_DATABASE_URL, migrations_dir=folder)


class MigrateDatabaseTests(DatabaseTestCase):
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

    def test_empty_database_bootstrapped_and_idempotent(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                  (SELECT count(*) FROM public.ability_trees) AS trees,
                  (SELECT count(*) FROM public.ability_dimensions) AS dims,
                  (SELECT count(*) FROM public.ability_levels) AS levels,
                  (SELECT count(*) FROM pg_views WHERE schemaname = 'public') AS views_count,
                  (SELECT count(*) FROM pg_proc p
                   JOIN pg_namespace n ON n.oid = p.pronamespace
                   WHERE n.nspname = 'public') AS funcs_count
                """
            )
            counts = cur.fetchone()
            cur.execute("SELECT version FROM public.schema_migrations ORDER BY version")
            versions = [row["version"] for row in cur.fetchall()]
            cur.execute(
                """
                SELECT relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = 'schema_migrations'
                """
            )
            rls_enabled = cur.fetchone()["relrowsecurity"]

        self.assertEqual(counts["trees"], 1)
        self.assertEqual(counts["dims"], 5)
        self.assertEqual(counts["levels"], 50)
        self.assertEqual(counts["views_count"], 1)
        self.assertEqual(counts["funcs_count"], 2)
        self.assertIn("001", versions)
        self.assertTrue(rls_enabled)

        self.assertEqual(migrate(self.database_url), [])

    def test_existing_tables_without_schema_migrations_skips_baseline(self):
        db_url = self._create_empty_database()
        with psycopg.connect(db_url, autocommit=True) as conn, conn.cursor() as cur:
            cur.execute(BASELINE_FILE.read_text(encoding="utf-8"))
            cur.execute(
                "INSERT INTO public.classrooms (name, grade_level) VALUES (%s, %s)",
                ("Lớp 6A", 6),
            )

        with tempfile.TemporaryDirectory() as empty_dir:
            applied = migrate(db_url, migrations_dir=empty_dir)
            self.assertEqual(applied, ["001"])
            self.assertEqual(migrate(db_url, migrations_dir=empty_dir), [])

        with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS cnt FROM public.ability_trees")
            self.assertEqual(cur.fetchone()["cnt"], 0)
            cur.execute("SELECT name FROM public.classrooms")
            self.assertEqual(cur.fetchone()["name"], "Lớp 6A")
            cur.execute("SELECT version FROM public.schema_migrations")
            self.assertEqual([r["version"] for r in cur.fetchall()], ["001"])

    def test_failed_migration_rolls_back_completely_without_recording_version(self):
        db_url = self._create_empty_database()
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "900_ok.sql").write_text(
                "CREATE TABLE public.tmp_mig_900 (id integer PRIMARY KEY);\n"
                "INSERT INTO public.tmp_mig_900 (id) VALUES (1);\n",
                encoding="utf-8",
            )
            (Path(folder) / "901_loi.sql").write_text(
                "CREATE TABLE public.tmp_mig_901 (id integer PRIMARY KEY);\n"
                "INSERT INTO public.tmp_mig_901 (id) VALUES (1);\n"
                "SELECT * FROM public.bang_khong_ton_tai;\n",
                encoding="utf-8",
            )
            with self.assertRaises(psycopg.Error):
                migrate(db_url, migrations_dir=folder)

        with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s) AS t", ("public.tmp_mig_900",))
            self.assertIsNotNone(cur.fetchone()["t"])
            cur.execute("SELECT id FROM public.tmp_mig_900")
            self.assertEqual([r["id"] for r in cur.fetchall()], [1])

            cur.execute("SELECT to_regclass(%s) AS t", ("public.tmp_mig_901",))
            self.assertIsNone(cur.fetchone()["t"])

            cur.execute("SELECT version FROM public.schema_migrations ORDER BY version")
            versions = [r["version"] for r in cur.fetchall()]
            self.assertEqual(versions, ["001", "900"])

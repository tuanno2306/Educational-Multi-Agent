from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psycopg
from psycopg.rows import dict_row

from app import auth
from app import create_admin as create_admin_mod
from tests.database import DatabaseTestCase


class CreateAdminTests(DatabaseTestCase):
    def setUp(self) -> None:
        self.addCleanup(self._clean_users)

    def _clean_users(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.users")
            conn.commit()

    @contextmanager
    def _test_get_conn(self):
        with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
            yield conn

    def _run_cli(
        self,
        argv: list[str],
        *,
        db_url: str | None = None,
        passwords: list[str] | None = None,
        confirm_input: str = "",
        mock_conn: MagicMock | None = None,
    ) -> tuple[int, str, str, MagicMock]:
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        close_mock = MagicMock()
        get_conn_target = mock_conn if mock_conn is not None else self._test_get_conn
        getpass_mock = (
            MagicMock(side_effect=passwords) if passwords is not None else MagicMock()
        )
        settings = SimpleNamespace(supabase_db_url=db_url or self.database_url)

        with (
            patch.object(create_admin_mod, "get_settings", return_value=settings),
            patch.object(create_admin_mod, "get_conn", get_conn_target),
            patch.object(create_admin_mod, "close_pool", close_mock),
            patch.object(create_admin_mod.getpass, "getpass", getpass_mock),
            patch("builtins.input", return_value=confirm_input),
            redirect_stdout(stdout_buf),
            redirect_stderr(stderr_buf),
        ):
            code = create_admin_mod.main(argv)

        return code, stdout_buf.getvalue(), stderr_buf.getvalue(), close_mock

    def test_create_admin_and_authenticate_success(self):
        with self.connect() as conn:
            admin_id = create_admin_mod.create_admin(
                conn, "Admin_01", "Quản trị viên", "MatKhauAdmin123"
            )
            conn.commit()
            user = auth.authenticate(conn, "admin_01", "MatKhauAdmin123")
            self.assertIsNotNone(user)
            self.assertEqual(user.id, admin_id)
            self.assertEqual(user.role, "admin")
            self.assertFalse(user.must_change_password)
            self.assertEqual(user.full_name, "Quản trị viên")

        code, out, err, close_mock = self._run_cli(
            ["--username", "admin.cli", "--full-name", "Quản trị CLI"],
            passwords=["MatKhauCli123", "MatKhauCli123"],
        )
        self.assertEqual(code, 0, err)
        self.assertIn("127.0.0.1", out)
        self.assertNotIn("postgresql://", out)
        self.assertNotIn("MatKhauCli123", out)
        close_mock.assert_called_once()

        with self.connect() as conn:
            cli_user = auth.authenticate(conn, "admin.cli", "MatKhauCli123")
            self.assertIsNotNone(cli_user)
            self.assertEqual(cli_user.role, "admin")
            self.assertFalse(cli_user.must_change_password)

    def test_duplicate_username_rejected(self):
        with self.connect() as conn:
            create_admin_mod.create_admin(conn, "admin.dup", "Quản trị", "MatKhauAdmin123")
            conn.commit()
            with self.assertRaises(ValueError):
                create_admin_mod.create_admin(conn, "ADMIN.DUP", "Trùng", "MatKhauAdmin123")

        code, _out, err, close_mock = self._run_cli(
            ["--username", "admin.dup", "--full-name", "Trùng"],
            passwords=["MatKhauAdmin123", "MatKhauAdmin123"],
        )
        self.assertEqual(code, 1)
        self.assertIn("đã tồn tại", err)
        self.assertNotIn("Traceback", err)
        close_mock.assert_called_once()

    def test_invalid_username_rejected(self):
        with self.connect() as conn:
            for bad in ("ab", "ten sai", ".admin", "admin\x00"):
                with self.assertRaises(ValueError):
                    create_admin_mod.create_admin(conn, bad, "Quản trị", "MatKhauAdmin123")

        conn_mock = MagicMock()
        code, _out, err, _close = self._run_cli(
            ["--username", "ab", "--full-name", "Quản trị"],
            passwords=["MatKhauAdmin123", "MatKhauAdmin123"],
            mock_conn=conn_mock,
        )
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)
        self.assertTrue(err.strip())
        conn_mock.assert_not_called()

    def test_mismatched_passwords_rejected(self):
        conn_mock = MagicMock()
        code, _out, err, _close = self._run_cli(
            ["--username", "admin.mismatch", "--full-name", "Quản trị"],
            passwords=["MatKhauMot123", "MatKhauHai123"],
            mock_conn=conn_mock,
        )
        self.assertEqual(code, 1)
        self.assertIn("không khớp", err)
        conn_mock.assert_not_called()

    def test_short_password_rejected(self):
        with self.connect() as conn:
            with self.assertRaises(ValueError):
                create_admin_mod.create_admin(conn, "admin.ngan", "Quản trị", "1234567")

        conn_mock = MagicMock()
        code, _out, err, _close = self._run_cli(
            ["--username", "admin.ngan", "--full-name", "Quản trị"],
            passwords=["1234567", "1234567"],
            mock_conn=conn_mock,
        )
        self.assertEqual(code, 1)
        self.assertIn(str(auth.MIN_PASSWORD_LENGTH), err)
        conn_mock.assert_not_called()

    def test_remote_database_without_yes_does_not_connect_or_write(self):
        conn_mock = MagicMock()
        remote_url = "postgresql://postgres:bi-mat-999@db.remote.example:5432/postgres"

        for answer in ("no", "", "YES"):
            code, out, err, close_mock = self._run_cli(
                ["--username", "admin.remote", "--full-name", "Quản trị"],
                db_url=remote_url,
                passwords=["MatKhauAdmin123", "MatKhauAdmin123"],
                confirm_input=answer,
                mock_conn=conn_mock,
            )
            self.assertEqual(code, 1)
            self.assertIn("db.remote.example", out)
            self.assertNotIn("bi-mat-999", out)
            self.assertNotIn("postgresql://", out)
            self.assertIn("Đã hủy", err)
            conn_mock.assert_not_called()
            close_mock.assert_not_called()

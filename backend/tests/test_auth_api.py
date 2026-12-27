from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth
from app.main import create_app
from app.routers import auth as auth_router
from tests.database import DatabaseTestCase


class AuthApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.limiter = auth_router.LoginRateLimiter(clock=lambda: self.now)

        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, auth_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        limiter_patch = patch.object(auth_router, "login_limiter", self.limiter)
        limiter_patch.start()
        self.addCleanup(limiter_patch.stop)

        self.addCleanup(self._clean_tables)
        self.client = TestClient(create_app())

    def _clean_tables(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            cur.execute("DELETE FROM public.students")
            conn.commit()

    def _create_user(
        self,
        username: str,
        password: str = "MatKhau123",
        *,
        full_name: str = "Nguyễn Văn A",
        role: str = "teacher",
        is_active: bool = True,
        must_change_password: bool = False,
    ) -> UUID:
        with self.connect() as conn, conn.cursor() as cur:
            student_id = None
            if role == "student":
                cur.execute(
                    "INSERT INTO public.students (full_name, grade_level) VALUES (%s, %s) RETURNING id",
                    (full_name, 7),
                )
                student_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.users
                  (username, password_hash, full_name, role, student_id, is_active, must_change_password)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    username,
                    auth.hash_password(password),
                    full_name,
                    role,
                    student_id,
                    is_active,
                    must_change_password,
                ),
            )
            user_id = cur.fetchone()["id"]
            conn.commit()
            return user_id

    @staticmethod
    def _cookie_header(token: str) -> dict[str, str]:
        return {"cookie": f"{auth.COOKIE_NAME}={token}"}

    @staticmethod
    def _extract_token(resp) -> str:
        header = resp.headers.get("set-cookie", "")
        prefix = f"{auth.COOKIE_NAME}="
        start = header.index(prefix) + len(prefix)
        end = header.find(";", start)
        return header[start:] if end == -1 else header[start:end]

    def test_login_success_wrong_missing_and_locked_share_same_error(self):
        self._create_user("gv.login_01", "MatKhau123")
        self._create_user("gv.khoa_01", "MatKhau123", is_active=False)

        wrong = self.client.post(
            "/api/auth/login", json={"username": "gv.login_01", "password": "SaiMatKhau"}
        )
        missing = self.client.post(
            "/api/auth/login", json={"username": "khong.co", "password": "MatKhau123"}
        )
        locked = self.client.post(
            "/api/auth/login", json={"username": "gv.khoa_01", "password": "MatKhau123"}
        )
        for resp in (wrong, missing, locked):
            self.assertEqual(resp.status_code, 401)
            self.assertEqual(resp.json()["detail"], "Tên đăng nhập hoặc mật khẩu không đúng.")

        ok = self.client.post(
            "/api/auth/login", json={"username": "GV.LOGIN_01", "password": "MatKhau123"}
        )
        self.assertEqual(ok.status_code, 200)
        body = ok.json()
        self.assertEqual(body["username"], "gv.login_01")
        self.assertNotIn("password_hash", body)
        self.assertNotIn("password_hash", ok.text)

    def test_login_cookie_attributes_follow_settings(self):
        self._create_user("gv.cookie_01", "MatKhau123")

        with patch.object(
            auth_router,
            "get_settings",
            return_value=SimpleNamespace(cookie_secure=False, session_hours=168),
        ):
            resp_dev = self.client.post(
                "/api/auth/login", json={"username": "gv.cookie_01", "password": "MatKhau123"}
            )
        cookie_dev = resp_dev.headers.get("set-cookie", "")
        self.assertIn(f"{auth.COOKIE_NAME}=", cookie_dev)
        self.assertIn("HttpOnly", cookie_dev)
        self.assertIn("SameSite=lax", cookie_dev)
        self.assertIn("Path=/", cookie_dev)
        self.assertIn("Max-Age=604800", cookie_dev)
        self.assertNotIn("; Secure", cookie_dev)

        with patch.object(
            auth_router,
            "get_settings",
            return_value=SimpleNamespace(cookie_secure=True, session_hours=24),
        ):
            resp_prod = self.client.post(
                "/api/auth/login", json={"username": "gv.cookie_01", "password": "MatKhau123"}
            )
        cookie_prod = resp_prod.headers.get("set-cookie", "")
        self.assertIn("HttpOnly", cookie_prod)
        self.assertIn("SameSite=lax", cookie_prod)
        self.assertIn("Max-Age=86400", cookie_prod)
        self.assertIn("Secure", cookie_prod)

    def test_me_before_and_after_logout(self):
        self._create_user("gv.logout_01", "MatKhau123")
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 204)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

        login_resp = self.client.post(
            "/api/auth/login", json={"username": "gv.logout_01", "password": "MatKhau123"}
        )
        token = self._extract_token(login_resp)

        me_before = self.client.get("/api/auth/me", headers=self._cookie_header(token))
        self.assertEqual(me_before.status_code, 200)
        self.assertEqual(me_before.json()["username"], "gv.logout_01")
        self.assertNotIn("password_hash", me_before.json())

        logout_resp = self.client.post("/api/auth/logout", headers=self._cookie_header(token))
        self.assertEqual(logout_resp.status_code, 204)
        self.assertIn("Max-Age=0", logout_resp.headers.get("set-cookie", ""))

        me_after = self.client.get("/api/auth/me", headers=self._cookie_header(token))
        self.assertEqual(me_after.status_code, 401)

    def test_change_password_validation_success_and_deletes_other_sessions(self):
        self._create_user("gv.pass_01", "MatKhauCu123", must_change_password=True)
        login_1 = self.client.post(
            "/api/auth/login", json={"username": "gv.pass_01", "password": "MatKhauCu123"}
        )
        login_2 = self.client.post(
            "/api/auth/login", json={"username": "gv.pass_01", "password": "MatKhauCu123"}
        )
        token_keep = self._extract_token(login_1)
        token_other = self._extract_token(login_2)

        wrong_old = self.client.post(
            "/api/auth/password",
            headers=self._cookie_header(token_keep),
            json={"current_password": "SaiMatKhau", "new_password": "MatKhauMoi123"},
        )
        self.assertEqual(wrong_old.status_code, 400)
        self.assertEqual(wrong_old.json()["detail"], "Mật khẩu hiện tại không đúng.")

        too_short = self.client.post(
            "/api/auth/password",
            headers=self._cookie_header(token_keep),
            json={"current_password": "MatKhauCu123", "new_password": "1234567"},
        )
        self.assertEqual(too_short.status_code, 400)

        same_old = self.client.post(
            "/api/auth/password",
            headers=self._cookie_header(token_keep),
            json={"current_password": "MatKhauCu123", "new_password": "MatKhauCu123"},
        )
        self.assertEqual(same_old.status_code, 400)

        changed = self.client.post(
            "/api/auth/password",
            headers=self._cookie_header(token_keep),
            json={"current_password": "MatKhauCu123", "new_password": "MatKhauMoi123"},
        )
        self.assertEqual(changed.status_code, 200)
        body = changed.json()
        self.assertFalse(body["must_change_password"])
        self.assertNotIn("password_hash", body)

        self.assertEqual(
            self.client.get("/api/auth/me", headers=self._cookie_header(token_keep)).status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/api/auth/me", headers=self._cookie_header(token_other)).status_code,
            401,
        )

        old_login = self.client.post(
            "/api/auth/login", json={"username": "gv.pass_01", "password": "MatKhauCu123"}
        )
        self.assertEqual(old_login.status_code, 401)
        new_login = self.client.post(
            "/api/auth/login", json={"username": "gv.pass_01", "password": "MatKhauMoi123"}
        )
        self.assertEqual(new_login.status_code, 200)

    def test_rate_limit_blocks_6th_expires_and_does_not_lock_other_user_same_ip(self):
        self._create_user("gv.rate_a", "MatKhau123")
        self._create_user("gv.rate_b", "MatKhau123")

        for _ in range(5):
            r = self.client.post(
                "/api/auth/login", json={"username": "gv.rate_a", "password": "SaiMatKhau"}
            )
            self.assertEqual(r.status_code, 401)

        blocked = self.client.post(
            "/api/auth/login", json={"username": "gv.rate_a", "password": "MatKhau123"}
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(
            blocked.json()["detail"],
            "Đăng nhập sai quá nhiều lần. Hãy thử lại sau 15 phút.",
        )

        other_user = self.client.post(
            "/api/auth/login", json={"username": "gv.rate_b", "password": "MatKhau123"}
        )
        self.assertEqual(other_user.status_code, 200)

        self.now += auth_router.WINDOW_SECONDS + 1
        unblocked = self.client.post(
            "/api/auth/login", json={"username": "gv.rate_a", "password": "MatKhau123"}
        )
        self.assertEqual(unblocked.status_code, 200)

        token_a = self._extract_token(unblocked)
        for _ in range(5):
            r = self.client.post(
                "/api/auth/password",
                headers=self._cookie_header(token_a),
                json={"current_password": "SaiMatKhau", "new_password": "MatKhauMoi123"},
            )
            self.assertEqual(r.status_code, 400)
        r6 = self.client.post(
            "/api/auth/password",
            headers=self._cookie_header(token_a),
            json={"current_password": "MatKhau123", "new_password": "MatKhauMoi123"},
        )
        self.assertEqual(r6.status_code, 429)

    def test_rate_limiter_ip_limit_and_memory_prune(self):
        t = 500.0
        limiter = auth_router.LoginRateLimiter(
            window_seconds=900, max_pair_failures=5, max_ip_failures=100, clock=lambda: t
        )
        for i in range(100):
            limiter.record_failure(f"user_{i}", "10.0.0.5")
        self.assertTrue(limiter.is_limited("user_moi", "10.0.0.5"))
        self.assertFalse(limiter.is_limited("user_moi", "10.0.0.6"))

        t += 901.0
        self.assertFalse(limiter.is_limited("user_moi", "10.0.0.5"))
        self.assertEqual(len(limiter._pair_failures), 0)
        self.assertEqual(len(limiter._ip_failures), 0)

    def test_login_nul_characters_and_invalid_username_return_401_not_500(self):
        self._create_user("gv.edge_01", "MatKhau123")
        cases = [
            {"username": "admin\u0000", "password": "MatKhau123"},
            {"username": "gv.edge_01", "password": "MatKhau\u0000123"},
            {"username": "\u0000", "password": "\u0000"},
            {"username": "ab", "password": "MatKhau123"},
            {"username": "ten khong hop le!@#", "password": "MatKhau123"},
            {"username": "admin' OR '1'='1", "password": "MatKhau123"},
            {"username": "", "password": "MatKhau123"},
        ]
        for payload in cases:
            resp = self.client.post("/api/auth/login", json=payload)
            self.assertEqual(resp.status_code, 401, f"Failed for {payload!r}: {resp.text}")
            self.assertEqual(resp.json()["detail"], "Tên đăng nhập hoặc mật khẩu không đúng.")

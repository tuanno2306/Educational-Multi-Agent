from contextlib import contextmanager
import hashlib
from unittest.mock import patch
from uuid import UUID

from argon2 import PasswordHasher
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth
from tests.database import DatabaseTestCase


def _build_test_app() -> FastAPI:
    app = FastAPI()

    @app.get("/authenticated")
    def route_authenticated(user: auth.User = Depends(auth.authenticated_user)):
        return user.model_dump(mode="json")

    @app.get("/me")
    def route_me(user: auth.User = Depends(auth.current_user)):
        return user.model_dump(mode="json")

    @app.get("/staff")
    def route_staff(user: auth.User = Depends(auth.require_staff)):
        return {"role": user.role, "username": user.username}

    return app


class AuthTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        patcher = patch.object(auth, "get_conn", _test_get_conn)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._clean_tables)
        self.client = TestClient(_build_test_app())

    def _get(self, path: str, token: str | None = None):
        headers = {"cookie": f"{auth.COOKIE_NAME}={token}"} if token is not None else {}
        return self.client.get(path, headers=headers)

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
        password_hash: str | None = None,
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
                    password_hash if password_hash is not None else auth.hash_password(password),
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

    def test_verify_password_handles_valid_wrong_and_corrupted_hash(self):
        hashed = auth.hash_password("MatKhauDung123")
        self.assertTrue(auth.verify_password(hashed, "MatKhauDung123"))
        self.assertFalse(auth.verify_password(hashed, "SaiMatKhau"))
        for bad_hash in ("", "khong-phai-argon2", "$argon2id$hong"):
            self.assertFalse(auth.verify_password(bad_hash, "MatKhauDung123"))

    def test_authenticate_password_case_missing_locked_corrupted_and_rehash(self):
        user_id = self._create_user("gv.auth_01", "MatKhau123")
        self._create_user("gv.khoa_01", "MatKhau123", is_active=False)
        self._create_user("gv.hong_01", password_hash="hash-bi-hong")

        with self.connect() as conn:
            user = auth.authenticate(conn, "gv.auth_01", "MatKhau123")
            self.assertIsNotNone(user)
            self.assertEqual(user.id, user_id)
            self.assertNotIn("password_hash", user.model_dump())

            upper_user = auth.authenticate(conn, "  GV.AUTH_01 ", "MatKhau123")
            self.assertIsNotNone(upper_user)
            self.assertEqual(upper_user.id, user_id)

            self.assertIsNone(auth.authenticate(conn, "gv.auth_01", "SaiMatKhau"))
            self.assertIsNone(auth.authenticate(conn, "khong_ton_tai", "MatKhau123"))
            self.assertIsNone(auth.authenticate(conn, "gv.khoa_01", "MatKhau123"))
            self.assertIsNone(auth.authenticate(conn, "gv.hong_01", "MatKhau123"))

        weak_hash = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("MatKhauCu123")
        rehash_uid = self._create_user("gv.rehash_01", password_hash=weak_hash)
        with self.connect() as conn:
            self.assertIsNotNone(auth.authenticate(conn, "gv.rehash_01", "MatKhauCu123"))
            conn.commit()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT password_hash FROM public.users WHERE id = %s", (rehash_uid,))
            updated_hash = cur.fetchone()["password_hash"]
        self.assertNotEqual(updated_hash, weak_hash)
        self.assertTrue(auth.verify_password(updated_hash, "MatKhauCu123"))

    def test_session_hashes_token_cleans_expired_and_deletes_except_token(self):
        user_a = self._create_user("gv.sess_a")
        user_b = self._create_user("gv.sess_b")

        with self.connect() as conn, conn.cursor() as cur:
            expired_hash = "0" * 64
            cur.execute(
                """
                INSERT INTO public.sessions (token_hash, user_id, expires_at)
                VALUES (%s, %s, now() - interval '1 hour')
                """,
                (expired_hash, user_a),
            )
            t1 = auth.create_session(conn, user_a)
            t2 = auth.create_session(conn, user_a)
            t3 = auth.create_session(conn, user_a)
            tb = auth.create_session(conn, user_b)
            conn.commit()

            cur.execute("SELECT token_hash FROM public.sessions WHERE user_id = %s", (user_a,))
            hashes_a = {row["token_hash"] for row in cur.fetchall()}
            self.assertNotIn(expired_hash, hashes_a)
            self.assertNotIn(t1, hashes_a)
            self.assertEqual(
                hashes_a,
                {hashlib.sha256(t.encode("utf-8")).hexdigest() for t in (t1, t2, t3)},
            )

            auth.delete_user_sessions(conn, user_a, except_token=t2)
            conn.commit()

            cur.execute("SELECT token_hash FROM public.sessions WHERE user_id = %s", (user_a,))
            remaining_a = [row["token_hash"] for row in cur.fetchall()]
            self.assertEqual(remaining_a, [hashlib.sha256(t2.encode("utf-8")).hexdigest()])

            cur.execute("SELECT count(*) AS cnt FROM public.sessions WHERE user_id = %s", (user_b,))
            self.assertEqual(cur.fetchone()["cnt"], 1)

            auth.delete_session(conn, tb)
            conn.commit()
            cur.execute("SELECT count(*) AS cnt FROM public.sessions WHERE user_id = %s", (user_b,))
            self.assertEqual(cur.fetchone()["cnt"], 0)

    def test_dependencies_invalid_expired_cookie_and_immediate_lock(self):
        resp_no_cookie = self._get("/authenticated")
        self.assertEqual(resp_no_cookie.status_code, 401)
        self.assertEqual(resp_no_cookie.json()["detail"], "Hãy đăng nhập để tiếp tục.")

        resp_bad_cookie = self._get("/authenticated", "cookie-bay-ba")
        self.assertEqual(resp_bad_cookie.status_code, 401)

        user_id = self._create_user("gv.dep_01")
        with self.connect() as conn:
            token = auth.create_session(conn, user_id)
            conn.commit()

        ok_resp = self._get("/me", token)
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.json()["username"], "gv.dep_01")

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE public.users SET is_active = false WHERE id = %s", (user_id,))
            conn.commit()

        locked_resp = self._get("/authenticated", token)
        self.assertEqual(locked_resp.status_code, 401)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE public.users SET is_active = true WHERE id = %s", (user_id,))
            cur.execute(
                "UPDATE public.sessions SET expires_at = now() - interval '1 minute' WHERE user_id = %s",
                (user_id,),
            )
            conn.commit()

        expired_resp = self._get("/authenticated", token)
        self.assertEqual(expired_resp.status_code, 401)

    def test_must_change_password_and_role_permissions(self):
        must_change_id = self._create_user("gv.doimk_01", must_change_password=True)
        student_id = self._create_user("hs.role_01", role="student", must_change_password=False)
        teacher_id = self._create_user("gv.role_01", role="teacher", must_change_password=False)

        with self.connect() as conn:
            must_token = auth.create_session(conn, must_change_id)
            student_token = auth.create_session(conn, student_id)
            teacher_token = auth.create_session(conn, teacher_id)
            conn.commit()

        self.assertEqual(self._get("/authenticated", must_token).status_code, 200)
        resp_must_me = self._get("/me", must_token)
        self.assertEqual(resp_must_me.status_code, 403)
        self.assertEqual(resp_must_me.json()["detail"], "Hãy đổi mật khẩu trước khi tiếp tục.")

        resp_student_me = self._get("/me", student_token)
        self.assertEqual(resp_student_me.status_code, 200)

        resp_student_staff = self._get("/staff", student_token)
        self.assertEqual(resp_student_staff.status_code, 403)
        self.assertEqual(
            resp_student_staff.json()["detail"],
            "Tài khoản không có quyền dùng chức năng này.",
        )

        resp_teacher_staff = self._get("/staff", teacher_token)
        self.assertEqual(resp_teacher_staff.status_code, 200)
        self.assertEqual(resp_teacher_staff.json()["role"], "teacher")

        teacher_user = auth.User(
            id=teacher_id,
            username="gv.role_01",
            full_name="Nguyễn Văn A",
            role="teacher",
            student_id=None,
            must_change_password=False,
        )
        with self.assertRaises(HTTPException) as ctx:
            auth.require_admin(teacher_user)
        self.assertEqual(ctx.exception.status_code, 403)

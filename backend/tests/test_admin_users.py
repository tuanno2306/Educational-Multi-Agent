from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth
from app.main import create_app
from app.passwords import DIGITS, LETTERS, generate_password
from app.routers import admin as admin_router
from app.routers import auth as auth_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class PasswordGeneratorTests(unittest.TestCase):
    def test_generate_password_format_and_readability(self):
        forbidden = set("0Oo1lI")
        seen = set()
        for _ in range(100):
            pw = generate_password()
            self.assertEqual(len(pw), 10)
            self.assertTrue(any(c in LETTERS for c in pw))
            self.assertTrue(any(c in DIGITS for c in pw))
            self.assertFalse(any(c in forbidden for c in pw))
            seen.add(pw)
        self.assertGreater(len(seen), 90)


class AdminUsersApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, admin_router, auth_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        auth_router.login_limiter.reset()
        self.addCleanup(auth_router.login_limiter.reset)
        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_fixtures()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_fixtures(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES ('admin.goc', %s, 'Quản trị Gốc', 'admin', false)
                RETURNING id
                """,
                (pw_hash,),
            )
            self.admin1 = cur.fetchone()["id"]

            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES (%s, %s, %s, 'teacher', false)
                RETURNING id
                """,
                ("gv.toan_1", pw_hash, "Nguyễn 100% Toán"),
            )
            self.teacher1 = cur.fetchone()["id"]

            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 6A', 6) RETURNING id",
                (self.teacher1,),
            )
            self.class1 = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 6B', 6) RETURNING id",
                (self.teacher1,),
            )

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'Trần Học Sinh', 6) RETURNING id",
                (self.class1,),
            )
            self.student_row_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.users
                  (username, password_hash, full_name, role, student_id, must_change_password)
                VALUES ('hs.lop6a', %s, 'Trần Học Sinh', 'student', %s, true)
                RETURNING id
                """,
                (pw_hash, self.student_row_id),
            )
            self.student_user = cur.fetchone()["id"]
            conn.commit()

    def test_teacher_and_student_receive_403_on_admin_endpoints(self):
        for role in ("teacher", "student"):
            uid = self.teacher1 if role == "teacher" else self.student_user
            sid = self.student_row_id if role == "student" else None
            with signed_in(self.app, role=role, user_id=uid, student_id=sid):
                self.assertEqual(self.client.get("/api/admin/users").status_code, 403)
                self.assertEqual(
                    self.client.post(
                        "/api/admin/users",
                        json={"username": "gv.moi", "full_name": "GV Mới", "role": "teacher"},
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.patch(
                        f"/api/admin/users/{self.teacher1}", json={"full_name": "Đổi tên"}
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(f"/api/admin/users/{self.teacher1}/reset-password").status_code,
                    403,
                )

    def test_list_users_filters_like_escape_and_pagination(self):
        with signed_in(self.app, role="admin", user_id=self.admin1):
            all_res = self.client.get("/api/admin/users?role=&q=&limit=50&offset=0")
            self.assertEqual(all_res.status_code, 200, all_res.text)
            body = all_res.json()
            self.assertEqual(body["total"], 3)
            by_username = {item["username"]: item for item in body["items"]}
            self.assertEqual(set(by_username.keys()), {"admin.goc", "gv.toan_1", "hs.lop6a"})

            for item in body["items"]:
                self.assertNotIn("password_hash", item)
                self.assertEqual(
                    set(item.keys()),
                    {
                        "id", "username", "full_name", "role", "is_active",
                        "must_change_password", "created_at", "student_id",
                        "classroom_name", "classroom_count",
                    },
                )

            self.assertEqual(by_username["gv.toan_1"]["classroom_count"], 2)
            self.assertIsNone(by_username["gv.toan_1"]["classroom_name"])
            self.assertEqual(by_username["hs.lop6a"]["classroom_name"], "Lớp 6A")
            self.assertIsNone(by_username["hs.lop6a"]["classroom_count"])
            self.assertIsNone(by_username["admin.goc"]["classroom_name"])
            self.assertIsNone(by_username["admin.goc"]["classroom_count"])

            # Filter by role
            r_teacher = self.client.get("/api/admin/users?role=teacher")
            self.assertEqual(r_teacher.status_code, 200)
            self.assertEqual(r_teacher.json()["total"], 1)
            self.assertEqual(r_teacher.json()["items"][0]["username"], "gv.toan_1")

            # Escape % and _ and \
            r_pct = self.client.get("/api/admin/users", params={"q": "100%"})
            self.assertEqual(r_pct.status_code, 200)
            self.assertEqual([i["username"] for i in r_pct.json()["items"]], ["gv.toan_1"])

            r_only_pct = self.client.get("/api/admin/users", params={"q": "%"})
            self.assertEqual([i["username"] for i in r_only_pct.json()["items"]], ["gv.toan_1"])

            r_underscore = self.client.get("/api/admin/users", params={"q": "_1"})
            self.assertEqual([i["username"] for i in r_underscore.json()["items"]], ["gv.toan_1"])

            r_backslash = self.client.get("/api/admin/users", params={"q": "\\"})
            self.assertEqual(r_backslash.json(), {"items": [], "total": 0})

            # Pagination
            page1 = self.client.get("/api/admin/users?limit=2&offset=0").json()
            page2 = self.client.get("/api/admin/users?limit=2&offset=2").json()
            self.assertEqual(page1["total"], 3)
            self.assertEqual(len(page1["items"]), 2)
            self.assertEqual(page2["total"], 3)
            self.assertEqual(len(page2["items"]), 1)

            # Invalid role
            self.assertEqual(self.client.get("/api/admin/users?role=boss").status_code, 400)

    def test_create_user_validation_duplicate_and_real_login_with_temp_password(self):
        with self.assertLogs("eduagent", level="INFO") as logs:
            with signed_in(self.app, role="admin", user_id=self.admin1):
                # Reject student creation and bad formats
                r_student = self.client.post(
                    "/api/admin/users",
                    json={"username": "hs.moi", "full_name": "Học Sinh Mới", "role": "student"},
                )
                self.assertEqual(r_student.status_code, 400)

                for bad_username in ("ab", "-abc", "a b c", "ten@sai", "user\x00x"):
                    r_bad = self.client.post(
                        "/api/admin/users",
                        json={"username": bad_username, "full_name": "GV", "role": "teacher"},
                    )
                    self.assertEqual(r_bad.status_code, 400, bad_username)

                r_empty_name = self.client.post(
                    "/api/admin/users",
                    json={"username": "gv.hople", "full_name": "   ", "role": "teacher"},
                )
                self.assertEqual(r_empty_name.status_code, 400)

                # Create teacher successfully
                created = self.client.post(
                    "/api/admin/users",
                    json={"username": "  GV.Moi.01 ", "full_name": "Lê Thị Mới", "role": "teacher"},
                )
                self.assertEqual(created.status_code, 201, created.text)
                self.assertEqual(created.headers.get("cache-control"), "no-store")
                data = created.json()
                self.assertNotIn("password_hash", data["user"])
                self.assertEqual(data["user"]["username"], "gv.moi.01")
                self.assertEqual(data["user"]["role"], "teacher")
                self.assertTrue(data["user"]["must_change_password"])
                self.assertTrue(data["user"]["is_active"])
                temp_pw = data["temporary_password"]
                self.assertEqual(len(temp_pw), 10)

                # Duplicate username -> 409
                dup = self.client.post(
                    "/api/admin/users",
                    json={"username": "gv.moi.01", "full_name": "Trùng Tên", "role": "admin"},
                )
                self.assertEqual(dup.status_code, 409)

        # Ensure temporary password never appeared in logs
        self.assertFalse(any(temp_pw in line for line in logs.output))

        # Log in for real using the returned temporary password
        login_client = TestClient(self.app)
        login = login_client.post(
            "/api/auth/login", json={"username": "gv.moi.01", "password": temp_pw}
        )
        self.assertEqual(login.status_code, 200, login.text)
        self.assertTrue(login.json()["must_change_password"])
        self.assertEqual(login_client.get("/api/auth/me").status_code, 200)

    def test_patch_user_lock_kills_sessions_blocks_self_and_last_admin(self):
        # Log teacher1 in for real to get an active session cookie
        teacher_client = TestClient(self.app)
        login = teacher_client.post(
            "/api/auth/login", json={"username": "gv.toan_1", "password": "MatKhau123"}
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(teacher_client.get("/api/auth/me").status_code, 200)

        with signed_in(self.app, role="admin", user_id=self.admin1):
            # Self-lock blocked -> 409
            r_self = self.client.patch(
                f"/api/admin/users/{self.admin1}", json={"is_active": False}
            )
            self.assertEqual(r_self.status_code, 409)

            # Rename + lock teacher1
            r_lock = self.client.patch(
                f"/api/admin/users/{self.teacher1}",
                json={"full_name": "Nguyễn Văn Đã Khóa", "is_active": False},
            )
            self.assertEqual(r_lock.status_code, 200, r_lock.text)
            self.assertEqual(r_lock.json()["full_name"], "Nguyễn Văn Đã Khóa")
            self.assertFalse(r_lock.json()["is_active"])
            self.assertNotIn("password_hash", r_lock.json())

            # Missing user -> 404
            self.assertEqual(
                self.client.patch(f"/api/admin/users/{uuid4()}", json={"is_active": False}).status_code,
                404,
            )

        # Old teacher session is dead immediately
        self.assertEqual(teacher_client.get("/api/auth/me").status_code, 401)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM public.sessions WHERE user_id = %s", (self.teacher1,))
            self.assertEqual(cur.fetchone()["cnt"], 0)

    def test_concurrent_admin_deactivation_preserves_last_active_admin(self):
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES ('admin.hai', %s, 'Quản trị Hai', 'admin', false)
                RETURNING id
                """,
                (pw_hash,),
            )
            admin2 = cur.fetchone()["id"]
            token1 = auth.create_session(conn, self.admin1)
            token2 = auth.create_session(conn, admin2)
            conn.commit()

        barrier = threading.Barrier(2)

        def deactivate(token: str, target_id: UUID) -> int:
            client = TestClient(self.app)
            client.cookies.set(auth.COOKIE_NAME, token)
            barrier.wait(timeout=5)
            resp = client.patch(f"/api/admin/users/{target_id}", json={"is_active": False})
            return resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(deactivate, token1, admin2)
            f2 = pool.submit(deactivate, token2, self.admin1)
            statuses = sorted([f1.result(timeout=10), f2.result(timeout=10)])

        self.assertEqual(statuses, [200, 409])
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM public.users WHERE role = 'admin' AND is_active = true"
            )
            self.assertEqual(cur.fetchone()["cnt"], 1)

    def test_reset_password_invalidates_sessions_blocks_self_and_allows_new_login(self):
        teacher_client = TestClient(self.app)
        self.assertEqual(
            teacher_client.post(
                "/api/auth/login", json={"username": "gv.toan_1", "password": "MatKhau123"}
            ).status_code,
            200,
        )
        self.assertEqual(teacher_client.get("/api/auth/me").status_code, 200)

        with self.assertLogs("eduagent", level="INFO") as logs:
            with signed_in(self.app, role="admin", user_id=self.admin1):
                # Cannot reset self
                r_self = self.client.post(f"/api/admin/users/{self.admin1}/reset-password")
                self.assertEqual(r_self.status_code, 400)

                # Missing user -> 404
                self.assertEqual(
                    self.client.post(f"/api/admin/users/{uuid4()}/reset-password").status_code, 404
                )

                # Reset teacher1 password
                r_reset = self.client.post(f"/api/admin/users/{self.teacher1}/reset-password")
                self.assertEqual(r_reset.status_code, 200, r_reset.text)
                self.assertEqual(r_reset.headers.get("cache-control"), "no-store")
                body = r_reset.json()
                self.assertNotIn("password_hash", body["user"])
                self.assertTrue(body["user"]["must_change_password"])
                new_pw = body["temporary_password"]
                self.assertEqual(len(new_pw), 10)

        self.assertFalse(any(new_pw in line for line in logs.output))

        # Old session is dead and old password no longer works
        self.assertEqual(teacher_client.get("/api/auth/me").status_code, 401)
        fresh_client = TestClient(self.app)
        self.assertEqual(
            fresh_client.post(
                "/api/auth/login", json={"username": "gv.toan_1", "password": "MatKhau123"}
            ).status_code,
            401,
        )
        # New temporary password logs in cleanly
        r_new_login = fresh_client.post(
            "/api/auth/login", json={"username": "gv.toan_1", "password": new_pw}
        )
        self.assertEqual(r_new_login.status_code, 200, r_new_login.text)
        self.assertTrue(r_new_login.json()["must_change_password"])

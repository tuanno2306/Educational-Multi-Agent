from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth, student_accounts
from app.main import create_app
from app.passwords import USERNAME_RE
from app.routers import auth as auth_router
from app.routers import classrooms as classrooms_router
from app.student_accounts import student_username
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class StudentUsernameTests(unittest.TestCase):
    def test_vietnamese_diacritics_d_bar_codes_short_weird_and_collisions(self):
        taken: set[str] = set()

        # Code with Vietnamese accents, Đ/đ, spaces and special chars
        u1 = student_username("Đ5A / 01", "Đặng Hoàng Đạt", taken)
        self.assertEqual(u1, "d5a-01")
        self.assertRegex(u1, USERNAME_RE)

        # No code -> stripped Vietnamese full name without spaces
        u2 = student_username(None, "Đặng Thị Ánh Tuyết", taken)
        self.assertEqual(u2, "dangthianhtuyet")
        self.assertRegex(u2, USERNAME_RE)

        # Duplicate name -> incrementing numeric suffix
        u3 = student_username(None, "Đặng Thị Ánh Tuyết", taken)
        u4 = student_username(None, "Đặng Thị Ánh Tuyết", taken)
        self.assertEqual(u3, "dangthianhtuyet2")
        self.assertEqual(u4, "dangthianhtuyet3")

        # Short code (< 3 chars) -> hs- prefix
        u5 = student_username("A1", "Nguyễn An", taken)
        self.assertEqual(u5, "hs-a1")
        self.assertRegex(u5, USERNAME_RE)

        # Short name (< 3 chars) -> hs- prefix
        u6 = student_username(None, "An", taken)
        self.assertEqual(u6, "hs-an")
        self.assertRegex(u6, USERNAME_RE)

        # Code consisting only of strange characters -> falls back to full_name
        u7 = student_username("@@@###///", "Lê Văn Độ", taken)
        self.assertEqual(u7, "levando")
        self.assertRegex(u7, USERNAME_RE)

        # Both code and name have only strange characters -> valid fallback
        u8 = student_username("!!!", "???", taken)
        self.assertRegex(u8, USERNAME_RE)

        # Leading dots/dashes/underscores stripped
        u9 = student_username("---99---", "X", taken)
        self.assertEqual(u9, "hs-99")
        self.assertRegex(u9, USERNAME_RE)

        # Very long code (> 64 chars) and collision stay <= 64 chars
        long_code = "hs" + ("a" * 70)
        u10 = student_username(long_code, "X", taken)
        u11 = student_username(long_code, "X", taken)
        self.assertEqual(len(u10), 64)
        self.assertEqual(len(u11), 64)
        self.assertNotEqual(u10, u11)
        self.assertRegex(u10, USERNAME_RE)
        self.assertRegex(u11, USERNAME_RE)


class StudentAccountsApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, auth_router, classrooms_router, student_accounts):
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
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            self.tree_id = cur.fetchone()["id"]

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

            self.teacher1 = add_user("gv.sa1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.sa2", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.sa", "Quản trị viên", "admin")

            self.class1 = add_classroom(self.teacher1, "Lớp 6A")
            self.class2 = add_classroom(self.teacher2, "Lớp 6B")
            self.class_empty = add_classroom(self.teacher1, "Lớp trống")

            self.s1 = self._add_student(cur, self.class1, "Đ5A-01", "Đặng Văn A", active=True)
            self.s2 = self._add_student(cur, self.class1, None, "Nguyễn Thị Bình", active=True)
            self.s3 = self._add_student(cur, self.class1, None, "Nguyễn Thị Bình", active=True)
            self.s_inactive = self._add_student(cur, self.class1, "INACT", "Học sinh Nghỉ", active=False)

            self.s_other = self._add_student(cur, self.class2, None, "Nguyễn Thị Bình", active=True)
            conn.commit()

    def _add_student(
        self, cur, classroom_id: UUID, code: str | None, full_name: str, *, active: bool = True
    ) -> UUID:
        cur.execute(
            """
            INSERT INTO public.students (classroom_id, student_code, full_name, grade_level, is_active)
            VALUES (%s, %s, %s, 6, %s)
            RETURNING id
            """,
            (classroom_id, code, full_name, active),
        )
        sid = cur.fetchone()["id"]
        cur.execute(
            "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s)",
            (sid, self.tree_id),
        )
        return sid

    def test_bulk_create_idempotent_empty_list_fields_and_real_login(self):
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            # Empty classroom -> created=[], skipped=0
            r_empty = self.client.post(f"/api/classrooms/{self.class_empty}/student-accounts")
            self.assertEqual(r_empty.status_code, 200, r_empty.text)
            self.assertEqual(r_empty.json(), {"created": [], "skipped": 0})
            self.assertEqual(r_empty.headers.get("cache-control"), "no-store")

            # Before creation: GET /classrooms/{id}/students shows null username/account_active
            before = self.client.get(f"/api/classrooms/{self.class1}/students").json()["items"]
            for row in before:
                self.assertIsNone(row["username"])
                self.assertIsNone(row["account_active"])

            # First call creates 3 active students (skips inactive student)
            with self.assertLogs("eduagent", level="INFO") as logs:
                r1 = self.client.post(f"/api/classrooms/{self.class1}/student-accounts")
            self.assertEqual(r1.status_code, 200, r1.text)
            self.assertEqual(r1.headers.get("cache-control"), "no-store")
            body1 = r1.json()
            self.assertEqual(body1["skipped"], 0)
            self.assertEqual(len(body1["created"]), 3)
            created_ids = {item["student_id"] for item in body1["created"]}
            self.assertEqual(created_ids, {str(self.s1), str(self.s2), str(self.s3)})
            self.assertNotIn(str(self.s_inactive), created_ids)

            usernames = {item["username"] for item in body1["created"]}
            self.assertEqual(usernames, {"d5a-01", "nguyenthibinh", "nguyenthibinh2"})
            for item in body1["created"]:
                self.assertEqual(len(item["temporary_password"]), 10)
                self.assertFalse(any(item["temporary_password"] in line for line in logs.output))

            # Second call creates nothing and skips all 3
            r2 = self.client.post(f"/api/classrooms/{self.class1}/student-accounts")
            self.assertEqual(r2.status_code, 200, r2.text)
            self.assertEqual(r2.json(), {"created": [], "skipped": 3})

            # GET /classrooms/{id}/students now includes username and account_active
            after = self.client.get(f"/api/classrooms/{self.class1}/students").json()["items"]
            by_sid = {row["student_id"]: row for row in after}
            self.assertEqual(by_sid[str(self.s1)]["username"], "d5a-01")
            self.assertTrue(by_sid[str(self.s1)]["account_active"])
            self.assertIsNone(by_sid[str(self.s_inactive)]["username"])
            self.assertIsNone(by_sid[str(self.s_inactive)]["account_active"])
            # Trang giao đề dựa vào is_active để không chọn học sinh đã nghỉ
            self.assertTrue(by_sid[str(self.s1)]["is_active"])
            self.assertFalse(by_sid[str(self.s_inactive)]["is_active"])

        # Real login works with temporary password
        first_account = body1["created"][0]
        student_client = TestClient(self.app)
        login = student_client.post(
            "/api/auth/login",
            json={"username": first_account["username"], "password": first_account["temporary_password"]},
        )
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json()["role"], "student")
        self.assertTrue(login.json()["must_change_password"])
        self.assertEqual(student_client.get("/api/auth/me").status_code, 200)

    def test_ownership_and_reset_student_password(self):
        # Other teacher cannot create accounts or reset password -> 404
        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(
                self.client.post(f"/api/classrooms/{self.class1}/student-accounts").status_code, 404
            )
            self.assertEqual(
                self.client.post(f"/api/students/{self.s1}/reset-password").status_code, 404
            )

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            # Student without account -> 404 with clear Vietnamese message
            r_no_acc = self.client.post(f"/api/students/{self.s1}/reset-password")
            self.assertEqual(r_no_acc.status_code, 404)
            self.assertIn("chưa có tài khoản", r_no_acc.json()["detail"])

            # Create accounts for class1
            created = self.client.post(f"/api/classrooms/{self.class1}/student-accounts").json()["created"]

        acc = next(item for item in created if item["student_id"] == str(self.s1))
        student_client = TestClient(self.app)
        self.assertEqual(
            student_client.post(
                "/api/auth/login",
                json={"username": acc["username"], "password": acc["temporary_password"]},
            ).status_code,
            200,
        )
        self.assertEqual(student_client.get("/api/auth/me").status_code, 200)

        # Other teacher still gets 404 even after account exists
        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(
                self.client.post(f"/api/students/{self.s1}/reset-password").status_code, 404
            )

        # Owner teacher resets password -> old session dies, new temp password logs in
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_reset = self.client.post(f"/api/students/{self.s1}/reset-password")
        self.assertEqual(r_reset.status_code, 200, r_reset.text)
        self.assertEqual(r_reset.headers.get("cache-control"), "no-store")
        reset_body = r_reset.json()
        self.assertEqual(reset_body["username"], acc["username"])
        self.assertNotIn("password_hash", reset_body)
        new_pw = reset_body["temporary_password"]
        self.assertEqual(len(new_pw), 10)

        # Old session is invalidated
        self.assertEqual(student_client.get("/api/auth/me").status_code, 401)

        # Admin can also reset any student's password
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_admin = self.client.post(f"/api/students/{self.s1}/reset-password")
        self.assertEqual(r_admin.status_code, 200, r_admin.text)
        admin_pw = r_admin.json()["temporary_password"]

        fresh = TestClient(self.app)
        self.assertEqual(
            fresh.post("/api/auth/login", json={"username": acc["username"], "password": admin_pw}).status_code,
            200,
        )

    def test_too_many_pending_students_returns_400(self):
        with patch.object(student_accounts, "MAX_BULK_CREATE", 2), \
             signed_in(self.app, role="teacher", user_id=self.teacher1):
            r = self.client.post(f"/api/classrooms/{self.class1}/student-accounts")
        self.assertEqual(r.status_code, 400)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM public.users WHERE role = 'student'")
            self.assertEqual(cur.fetchone()["cnt"], 0)

    def test_concurrent_same_and_cross_classroom_bulk_create_handle_unique_collisions(self):
        # Create real sessions for teacher1 (class1) and teacher2 (class2)
        # Both class1 and class2 have students named "Nguyễn Thị Bình" (same generated username!)
        with self.connect() as conn:
            token1 = auth.create_session(conn, self.teacher1)
            token2 = auth.create_session(conn, self.teacher2)
            conn.commit()

        # 1. External concurrent username collision (e.g. admin creates same username
        # right after `taken` is read) -> savepoint retries without re-hashing password.
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 7A', 7) RETURNING id",
                (self.teacher1,),
            )
            class_x = cur.fetchone()["id"]
            self._add_student(cur, class_x, None, "Trần Văn Trùng", active=True)
            conn.commit()

        orig_username = student_accounts.student_username
        orig_hash = student_accounts.hash_password
        injected = False
        hash_calls = 0

        def collide_once(code, full_name, taken):
            nonlocal injected
            name = orig_username(code, full_name, taken)
            if not injected and name == "tranvantrung":
                injected = True
                # Insert the same username on a separate committed connection
                with psycopg.connect(self.database_url) as other_conn, other_conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                        VALUES (%s, %s, 'GV Trùng Tên', 'teacher', false)
                        """,
                        (name, auth.hash_password("MatKhau123")),
                    )
                    other_conn.commit()
            return name

        def counted_hash(pw):
            nonlocal hash_calls
            hash_calls += 1
            return orig_hash(pw)

        with patch.object(student_accounts, "student_username", side_effect=collide_once), \
             patch.object(student_accounts, "hash_password", side_effect=counted_hash), \
             signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_retry = self.client.post(f"/api/classrooms/{class_x}/student-accounts")

        self.assertEqual(r_retry.status_code, 200, r_retry.text)
        self.assertEqual(hash_calls, 1)
        created_retry = r_retry.json()["created"]
        self.assertEqual(len(created_retry), 1)
        self.assertEqual(created_retry[0]["username"], "tranvantrung2")

        login_c = TestClient(self.app)
        self.assertEqual(
            login_c.post(
                "/api/auth/login",
                json={
                    "username": created_retry[0]["username"],
                    "password": created_retry[0]["temporary_password"],
                },
            ).status_code,
            200,
        )

        # 2. Same classroom clicked twice concurrently -> no duplicates, passwords returned only for created rows
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 6C', 6) RETURNING id", (self.teacher1,))
            class3 = cur.fetchone()["id"]
            self._add_student(cur, class3, None, "Phạm Minh Đức", active=True)
            self._add_student(cur, class3, None, "Phạm Minh Đức", active=True)
            conn.commit()

        barrier2 = threading.Barrier(2)

        def call_same():
            client = TestClient(self.app)
            client.cookies.set(auth.COOKIE_NAME, token1)
            barrier2.wait(timeout=5)
            return client.post(f"/api/classrooms/{class3}/student-accounts")

        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(call_same)
            fb = pool.submit(call_same)
            ra = fa.result(timeout=15)
            rb = fb.result(timeout=15)

        self.assertEqual(ra.status_code, 200, ra.text)
        self.assertEqual(rb.status_code, 200, rb.text)
        created_a = ra.json()["created"]
        created_b = rb.json()["created"]
        # Together, exactly 2 accounts were created and returned (no duplicates)
        self.assertEqual(len(created_a) + len(created_b), 2)
        self.assertEqual(ra.json()["skipped"] + rb.json()["skipped"], 2)
        self.assertEqual(
            len({item["student_id"] for item in created_a + created_b}),
            2,
        )

    def test_concurrent_reverse_ordered_classes_no_deadlock(self):
        with self.connect() as conn:
            token1 = auth.create_session(conn, self.teacher1)
            token2 = auth.create_session(conn, self.teacher2)
            conn.commit()

        # Repeat 5 times: two classrooms have the same group of student names
        # ordered in reverse via unique symbol-only student_codes (which fall back to full_name).
        for run_idx in range(5):
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, %s, 6) RETURNING id",
                    (self.teacher1, f"Lớp A{run_idx}"),
                )
                class_a = cur.fetchone()["id"]
                cur.execute(
                    "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, %s, 6) RETURNING id",
                    (self.teacher2, f"Lớp B{run_idx}"),
                )
                class_b = cur.fetchone()["id"]

                pad = "@" * (run_idx + 1)
                self._add_student(cur, class_a, f"!{pad}~", "An Văn", active=True)
                self._add_student(cur, class_a, f"#{pad}~", "Bình Văn", active=True)
                self._add_student(cur, class_a, f"${pad}~", "Cường Văn", active=True)

                self._add_student(cur, class_b, f"!{pad}%", "Cường Văn", active=True)
                self._add_student(cur, class_b, f"#{pad}%", "Bình Văn", active=True)
                self._add_student(cur, class_b, f"${pad}%", "An Văn", active=True)
                conn.commit()

            barrier = threading.Barrier(2)

            def issue(token: str, cid: UUID):
                client = TestClient(self.app)
                client.cookies.set(auth.COOKIE_NAME, token)
                barrier.wait(timeout=5)
                return client.post(f"/api/classrooms/{cid}/student-accounts")

            with ThreadPoolExecutor(max_workers=2) as pool:
                fa = pool.submit(issue, token1, class_a)
                fb = pool.submit(issue, token2, class_b)
                ra = fa.result(timeout=20)
                rb = fb.result(timeout=20)

            self.assertEqual(ra.status_code, 200, f"run {run_idx} A: {ra.text}")
            self.assertEqual(rb.status_code, 200, f"run {run_idx} B: {rb.text}")
            ca = ra.json()["created"]
            cb = rb.json()["created"]
            self.assertEqual(len(ca), 3)
            self.assertEqual(len(cb), 3)
            usernames = [item["username"] for item in ca + cb]
            self.assertEqual(len(usernames), len(set(usernames)))

    def test_list_classrooms_counts_student_count_and_students_without_account(self):
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            s_inactive_with_acc = self._add_student(
                cur, self.class1, "INACT2", "Học sinh Nghỉ Có TK", active=False
            )
            cur.execute(
                """
                INSERT INTO public.users
                  (username, password_hash, full_name, role, student_id, is_active, must_change_password)
                VALUES
                  ('hs.locked1', %s, 'HS 1 Khóa', 'student', %s, false, false),
                  ('hs.active2', %s, 'HS 2 Hoạt Động', 'student', %s, true, false),
                  ('hs.inact2', %s, 'HS Nghỉ Có TK', 'student', %s, true, false)
                """,
                (pw_hash, self.s1, pw_hash, self.s2, pw_hash, s_inactive_with_acc),
            )
            conn.commit()

        # Teacher branch
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_teacher = self.client.get("/api/classrooms")
        self.assertEqual(r_teacher.status_code, 200, r_teacher.text)
        by_id_teacher = {item["id"]: item for item in r_teacher.json()["items"]}
        self.assertEqual(by_id_teacher[str(self.class1)]["student_count"], 3)
        self.assertEqual(by_id_teacher[str(self.class1)]["students_without_account"], 1)
        self.assertEqual(by_id_teacher[str(self.class_empty)]["student_count"], 0)
        self.assertEqual(by_id_teacher[str(self.class_empty)]["students_without_account"], 0)

        # Admin branch
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_admin = self.client.get("/api/classrooms")
        self.assertEqual(r_admin.status_code, 200, r_admin.text)
        by_id_admin = {item["id"]: item for item in r_admin.json()["items"]}
        self.assertEqual(by_id_admin[str(self.class1)]["student_count"], 3)
        self.assertEqual(by_id_admin[str(self.class1)]["students_without_account"], 1)
        self.assertEqual(by_id_admin[str(self.class2)]["student_count"], 1)
        self.assertEqual(by_id_admin[str(self.class2)]["students_without_account"], 1)
        self.assertEqual(by_id_admin[str(self.class_empty)]["student_count"], 0)
        self.assertEqual(by_id_admin[str(self.class_empty)]["students_without_account"], 0)

        # Issue remaining account for class1 -> students_without_account drops to 0, student_count stays 3
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_issue = self.client.post(f"/api/classrooms/{self.class1}/student-accounts")
            self.assertEqual(r_issue.status_code, 200, r_issue.text)
            self.assertEqual(len(r_issue.json()["created"]), 1)
            self.assertEqual(r_issue.json()["skipped"], 2)

            after_admin = {
                item["id"]: item for item in self.client.get("/api/classrooms").json()["items"]
            }
            self.assertEqual(after_admin[str(self.class1)]["student_count"], 3)
            self.assertEqual(after_admin[str(self.class1)]["students_without_account"], 0)

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            after_teacher = {
                item["id"]: item for item in self.client.get("/api/classrooms").json()["items"]
            }
            self.assertEqual(after_teacher[str(self.class1)]["student_count"], 3)
            self.assertEqual(after_teacher[str(self.class1)]["students_without_account"], 0)

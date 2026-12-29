from contextlib import contextmanager
import json
from unittest.mock import AsyncMock, patch
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth
from app.access import require_classroom, require_profile
from app.main import create_app
from app.routers import assessment as assessment_router
from app.routers import classrooms as classrooms_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class AccessControlTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, classrooms_router, assessment_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_fixtures()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.student_ability_scores")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_fixtures(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            tree_id = cur.fetchone()["id"]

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

            def add_classroom(teacher_id: UUID | None, name: str, grade: int) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.classrooms (teacher_id, name, grade_level, academic_year)
                    VALUES (%s, %s, %s, '2025-2026')
                    RETURNING id
                    """,
                    (teacher_id, name, grade),
                )
                return cur.fetchone()["id"]

            def add_student_profile(
                classroom_id: UUID | None, full_name: str, grade: int, code: str
            ) -> tuple[UUID, UUID]:
                cur.execute(
                    """
                    INSERT INTO public.students (classroom_id, student_code, full_name, grade_level)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (classroom_id, code, full_name, grade),
                )
                sid = cur.fetchone()["id"]
                cur.execute(
                    """
                    INSERT INTO public.student_profiles (student_id, ability_tree_id, plain_text_profile)
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (sid, tree_id, f"Hồ sơ ban đầu của {full_name}"),
                )
                pid = cur.fetchone()["id"]
                return sid, pid

            self.teacher1 = add_user("gv.mot", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.hai", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.chinh", "Quản trị viên", "admin")

            self.class1 = add_classroom(self.teacher1, "Lớp 6A", 6)
            self.class2 = add_classroom(self.teacher2, "Lớp 7A", 7)
            self.class_unassigned = add_classroom(None, "Lớp chưa gán", 8)

            self.student1, self.profile1 = add_student_profile(self.class1, "HS Một", 6, "HS001")
            self.student2, self.profile2 = add_student_profile(self.class2, "HS Hai", 7, "HS002")
            self.student_unassigned, self.profile_unassigned = add_student_profile(
                self.class_unassigned, "HS Chưa Gán", 8, "HS003"
            )
            self.student_orphan, self.profile_orphan = add_student_profile(
                None, "HS Không Lớp", 8, "HS004"
            )
            conn.commit()

    def test_access_helpers_enforce_ownership_and_block_students(self):
        t1 = auth.User(
            id=self.teacher1, username="gv.mot", full_name="Giáo viên Một",
            role="teacher", student_id=None, must_change_password=False,
        )
        t2 = auth.User(
            id=self.teacher2, username="gv.hai", full_name="Giáo viên Hai",
            role="teacher", student_id=None, must_change_password=False,
        )
        adm = auth.User(
            id=self.admin, username="admin.chinh", full_name="Quản trị viên",
            role="admin", student_id=None, must_change_password=False,
        )
        stu = auth.User(
            id=self.student1, username="hs.mot", full_name="HS Một",
            role="student", student_id=self.student1, must_change_password=False,
        )

        with self.connect() as conn, conn.cursor() as cur:
            self.assertEqual(require_classroom(cur, t1, self.class1)["id"], self.class1)
            self.assertEqual(require_classroom(cur, adm, self.class_unassigned)["id"], self.class_unassigned)
            for user, cid in ((t2, self.class1), (t1, self.class_unassigned), (stu, self.class1)):
                with self.assertRaises(HTTPException) as ctx:
                    require_classroom(cur, user, cid)
                self.assertEqual(ctx.exception.status_code, 404)

            p1 = require_profile(cur, t1, self.profile1)
            self.assertEqual(
                set(p1.keys()),
                {"student_profile_id", "student_id", "classroom_id", "full_name", "grade_level"},
            )
            self.assertEqual(require_profile(cur, adm, self.profile_orphan)["student_profile_id"], self.profile_orphan)
            for user, pid in (
                (t2, self.profile1),
                (t1, self.profile_unassigned),
                (t1, self.profile_orphan),
                (stu, self.profile1),
            ):
                with self.assertRaises(HTTPException) as ctx:
                    require_profile(cur, user, pid)
                self.assertEqual(ctx.exception.status_code, 404)

    def test_list_and_create_classrooms_by_role(self):
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r1 = self.client.get("/api/classrooms")
            self.assertEqual(r1.status_code, 200)
            items1 = r1.json()["items"]
            self.assertEqual([item["id"] for item in items1], [str(self.class1)])
            self.assertEqual(items1[0]["teacher_id"], str(self.teacher1))
            self.assertEqual(items1[0]["teacher_name"], "Giáo viên Một")

            created_t1 = self.client.post(
                "/api/classrooms", json={"name": "Lớp mới GV1", "grade_level": 6}
            )
            self.assertEqual(created_t1.status_code, 201)
            self.assertEqual(created_t1.json()["teacher_id"], str(self.teacher1))

        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            r2 = self.client.get("/api/classrooms")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual([item["id"] for item in r2.json()["items"]], [str(self.class2)])

        with signed_in(self.app, role="admin", user_id=self.admin):
            ra = self.client.get("/api/classrooms")
            self.assertEqual(ra.status_code, 200)
            ids = {item["id"] for item in ra.json()["items"]}
            self.assertTrue({str(self.class1), str(self.class2), str(self.class_unassigned)}.issubset(ids))

            created_admin = self.client.post(
                "/api/classrooms", json={"name": "Lớp Admin tạo", "grade_level": 9}
            )
            self.assertEqual(created_admin.status_code, 201)
            self.assertIsNone(created_admin.json()["teacher_id"])

    def test_list_classroom_students_ownership(self):
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            ok = self.client.get(f"/api/classrooms/{self.class1}/students")
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(len(ok.json()["items"]), 1)
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class2}/students").status_code, 404
            )
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class_unassigned}/students").status_code, 404
            )

        with signed_in(self.app, role="admin", user_id=self.admin):
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class1}/students").status_code, 200
            )
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class_unassigned}/students").status_code, 200
            )

    def test_create_student_ownership_and_duplicate_code_409(self):
        payload = {
            "classroom_id": str(self.class1),
            "student_code": "HS_NEW_01",
            "full_name": "Học sinh Mới",
            "grade_level": 6,
        }
        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            denied = self.client.post("/api/students", json=payload)
            self.assertEqual(denied.status_code, 404)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) AS cnt FROM public.students WHERE classroom_id = %s", (self.class1,))
            self.assertEqual(cur.fetchone()["cnt"], 1)

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            created = self.client.post("/api/students", json=payload)
            self.assertEqual(created.status_code, 201, created.text)
            dup = self.client.post("/api/students", json=payload)
            self.assertEqual(dup.status_code, 409)
            self.assertEqual(dup.json()["detail"], "Mã học sinh đã tồn tại.")

            unassigned_denied = self.client.post(
                "/api/students",
                json={**payload, "classroom_id": str(self.class_unassigned), "student_code": "HS_UN_01"},
            )
            self.assertEqual(unassigned_denied.status_code, 404)

        with signed_in(self.app, role="admin", user_id=self.admin):
            admin_created = self.client.post(
                "/api/students",
                json={**payload, "classroom_id": str(self.class_unassigned), "student_code": "HS_UN_01"},
            )
            self.assertEqual(admin_created.status_code, 201, admin_created.text)

    def test_get_and_update_profile_ownership(self):
        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}").status_code, 404)
            denied_patch = self.client.patch(
                f"/api/profiles/{self.profile1}/teacher-update",
                json={"plain_text_profile": "Ghi đè trái phép"},
            )
            self.assertEqual(denied_patch.status_code, 404)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT plain_text_profile FROM public.student_profiles WHERE id = %s",
                (self.profile1,),
            )
            self.assertEqual(cur.fetchone()["plain_text_profile"], "Hồ sơ ban đầu của HS Một")

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            self.assertEqual(self.client.get(f"/api/profiles/{self.profile1}").status_code, 200)
            self.assertEqual(
                self.client.get(f"/api/profiles/{self.profile_unassigned}").status_code, 404
            )
            ok_patch = self.client.patch(
                f"/api/profiles/{self.profile1}/teacher-update",
                json={"plain_text_profile": "Cập nhật hợp lệ"},
            )
            self.assertEqual(ok_patch.status_code, 200, ok_patch.text)
            self.assertEqual(ok_patch.json()["plain_text_profile"], "Cập nhật hợp lệ")

        with signed_in(self.app, role="admin", user_id=self.admin):
            self.assertEqual(
                self.client.get(f"/api/profiles/{self.profile_unassigned}").status_code, 200
            )
            admin_patch = self.client.patch(
                f"/api/profiles/{self.profile_unassigned}/teacher-update",
                json={"plain_text_profile": "Admin cập nhật"},
            )
            self.assertEqual(admin_patch.status_code, 200, admin_patch.text)
            self.assertEqual(admin_patch.json()["plain_text_profile"], "Admin cập nhật")

    def test_assessment_run_checks_classroom_access_before_running(self):
        fake_result = {"results": [], "warnings": [], "saved": True, "run_id": "run-test"}

        with patch.object(
            assessment_router, "_run_assessment", new=AsyncMock(return_value=fake_result)
        ) as run_mock:
            with signed_in(self.app, role="teacher", user_id=self.teacher1):
                for bad_data in (
                    {},
                    {"config": "{hong"},
                    {"config": "{}"},
                    {"config": json.dumps({"classroom_id": "khong-phai-uuid"})},
                ):
                    r_bad = self.client.post("/api/assessment/run", data=bad_data)
                    self.assertEqual(r_bad.status_code, 400)
                run_mock.assert_not_called()

                r_other = self.client.post(
                    "/api/assessment/run",
                    data={"config": json.dumps({"classroom_id": str(self.class2)})},
                )
                self.assertEqual(r_other.status_code, 404)

                r_unassigned = self.client.post(
                    "/api/assessment/run",
                    data={"config": json.dumps({"classroom_id": str(self.class_unassigned)})},
                )
                self.assertEqual(r_unassigned.status_code, 404)
                run_mock.assert_not_called()

                r_own = self.client.post(
                    "/api/assessment/run",
                    data={"config": json.dumps({"classroom_id": str(self.class1)})},
                )
                self.assertEqual(r_own.status_code, 200)
                self.assertEqual(run_mock.await_count, 1)

            with signed_in(self.app, role="admin", user_id=self.admin):
                r_admin = self.client.post(
                    "/api/assessment/run",
                    data={"config": json.dumps({"classroom_id": str(self.class_unassigned)})},
                )
                self.assertEqual(r_admin.status_code, 200)
                self.assertEqual(run_mock.await_count, 2)

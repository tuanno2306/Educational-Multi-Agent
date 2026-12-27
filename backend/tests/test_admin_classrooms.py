from contextlib import contextmanager
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth
from app.main import create_app
from app.routers import admin as admin_router
from app.routers import classrooms as classrooms_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class AdminClassroomsApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, admin_router, classrooms_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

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
            def add_user(
                username: str,
                full_name: str,
                role: str,
                *,
                is_active: bool = True,
                student_id: UUID | None = None,
            ) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.users
                      (username, password_hash, full_name, role, student_id, is_active, must_change_password)
                    VALUES (%s, %s, %s, %s, %s, %s, false)
                    RETURNING id
                    """,
                    (username, pw_hash, full_name, role, student_id, is_active),
                )
                return cur.fetchone()["id"]

            self.admin = add_user("admin.cls", "Quản trị Lớp", "admin")
            self.teacher1 = add_user("gv.cls1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.cls2", "Giáo viên Hai", "teacher")
            self.teacher_locked = add_user(
                "gv.locked", "Giáo viên Đã Khóa", "teacher", is_active=False
            )

            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level, academic_year) VALUES (%s, 'Lớp 6A', 6, '2025-2026') RETURNING id",
                (None,),
            )
            self.class_unassigned = cur.fetchone()["id"]

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS Một', 6) RETURNING id",
                (self.class_unassigned,),
            )
            self.student_row_id = cur.fetchone()["id"]
            self.student_user = add_user(
                "hs.cls1", "HS Một", "student", student_id=self.student_row_id
            )
            conn.commit()

    def test_assign_reassign_unassign_and_old_teacher_loses_access_immediately(self):
        # Assign unassigned classroom to teacher1
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_assign = self.client.patch(
                f"/api/admin/classrooms/{self.class_unassigned}",
                json={"teacher_id": str(self.teacher1)},
            )
        self.assertEqual(r_assign.status_code, 200, r_assign.text)
        body = r_assign.json()
        self.assertEqual(body["id"], str(self.class_unassigned))
        self.assertEqual(body["teacher_id"], str(self.teacher1))
        self.assertEqual(body["teacher_name"], "Giáo viên Một")
        self.assertEqual(body["student_count"], 1)

        # teacher1 can see the classroom and its students
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            c1 = self.client.get("/api/classrooms")
            self.assertEqual([item["id"] for item in c1.json()["items"]], [str(self.class_unassigned)])
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class_unassigned}/students").status_code, 200
            )

        # Reassign from teacher1 to teacher2
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_reassign = self.client.patch(
                f"/api/admin/classrooms/{self.class_unassigned}",
                json={"teacher_id": str(self.teacher2)},
            )
        self.assertEqual(r_reassign.status_code, 200, r_reassign.text)
        self.assertEqual(r_reassign.json()["teacher_id"], str(self.teacher2))
        self.assertEqual(r_reassign.json()["teacher_name"], "Giáo viên Hai")

        # Old teacher1 loses access immediately
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            self.assertEqual(self.client.get("/api/classrooms").json()["items"], [])
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class_unassigned}/students").status_code, 404
            )

        # New teacher2 has access immediately
        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(
                [item["id"] for item in self.client.get("/api/classrooms").json()["items"]],
                [str(self.class_unassigned)],
            )
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class_unassigned}/students").status_code, 200
            )

        # Unassign teacher -> null
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_unassign = self.client.patch(
                f"/api/admin/classrooms/{self.class_unassigned}",
                json={"teacher_id": None},
            )
        self.assertEqual(r_unassign.status_code, 200, r_unassign.text)
        self.assertIsNone(r_unassign.json()["teacher_id"])
        self.assertIsNone(r_unassign.json()["teacher_name"])

        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(self.client.get("/api/classrooms").json()["items"], [])
            self.assertEqual(
                self.client.get(f"/api/classrooms/{self.class_unassigned}/students").status_code, 404
            )

    def test_reject_invalid_assignee_400_missing_classroom_404_and_non_admin_403(self):
        expected_msg = "Người được phân công phải là giáo viên đang hoạt động."

        with signed_in(self.app, role="admin", user_id=self.admin):
            for bad_id in (self.student_user, self.admin, self.teacher_locked, uuid4()):
                r = self.client.patch(
                    f"/api/admin/classrooms/{self.class_unassigned}",
                    json={"teacher_id": str(bad_id)},
                )
                self.assertEqual(r.status_code, 400, f"{bad_id}: {r.text}")
                self.assertEqual(r.json()["detail"], expected_msg)

            r_missing = self.client.patch(
                f"/api/admin/classrooms/{uuid4()}",
                json={"teacher_id": str(self.teacher1)},
            )
            self.assertEqual(r_missing.status_code, 404)

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_teacher = self.client.patch(
                f"/api/admin/classrooms/{self.class_unassigned}",
                json={"teacher_id": str(self.teacher1)},
            )
            self.assertEqual(r_teacher.status_code, 403)

        with signed_in(
            self.app, role="student", user_id=self.student_user, student_id=self.student_row_id
        ):
            r_student = self.client.patch(
                f"/api/admin/classrooms/{self.class_unassigned}",
                json={"teacher_id": str(self.teacher1)},
            )
            self.assertEqual(r_student.status_code, 403)

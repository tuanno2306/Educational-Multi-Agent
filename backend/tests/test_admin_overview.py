from contextlib import contextmanager
from datetime import date, datetime, timezone
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth, school_year
from app.main import create_app
from app.routers import admin as admin_router
from app.schemas import ClassroomCreate
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class SchoolYearTests(unittest.TestCase):
    def test_vietnam_school_year_boundaries_and_timezone(self):
        self.assertEqual(school_year.current_school_year(date(2026, 7, 31)), "2025-2026")
        self.assertEqual(school_year.current_school_year(date(2026, 8, 1)), "2026-2027")
        self.assertEqual(school_year.current_school_year(date(2026, 12, 31)), "2026-2027")
        self.assertEqual(school_year.current_school_year(date(2027, 1, 1)), "2026-2027")

        # 2026-07-31 16:59:59 UTC == 2026-07-31 23:59:59+07:00 -> still 2025-2026
        before_vn_midnight = datetime(2026, 7, 31, 16, 59, 59, tzinfo=timezone.utc)
        # 2026-07-31 17:00:00 UTC == 2026-08-01 00:00:00+07:00 -> already 2026-2027
        at_vn_midnight = datetime(2026, 7, 31, 17, 0, 0, tzinfo=timezone.utc)

        self.assertEqual(school_year.current_school_year(before_vn_midnight), "2025-2026")
        self.assertEqual(school_year.current_school_year(at_vn_midnight), "2026-2027")

        with patch.object(school_year, "_now", return_value=before_vn_midnight):
            self.assertEqual(school_year.current_school_year(), "2025-2026")
            self.assertEqual(ClassroomCreate(name="Lớp 6A", grade_level=6).academic_year, "2025-2026")

        with patch.object(school_year, "_now", return_value=at_vn_midnight):
            self.assertEqual(school_year.current_school_year(), "2026-2027")
            self.assertEqual(ClassroomCreate(name="Lớp 6A", grade_level=6).academic_year, "2026-2027")


class AdminOverviewApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, admin_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.document_indexes")
            cur.execute("DELETE FROM public.documents")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def test_overview_empty_database_returns_all_zero_keys(self):
        with signed_in(self.app, role="admin", user_id=uuid4()):
            resp = self.client.get("/api/admin/overview")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(
            resp.json(),
            {
                "active_users_by_role": {"admin": 0, "teacher": 0, "student": 0},
                "classrooms_total": 0,
                "classrooms_unassigned": 0,
                "students_total": 0,
                "students_without_account": 0,
                "students_without_classroom": 0,
                "documents_by_index_status": {
                    "pending": 0,
                    "indexing": 0,
                    "ready": 0,
                    "failed": 0,
                    "none": 0,
                },
            },
        )

    def test_overview_counts_active_entities_and_all_document_index_statuses(self):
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

            add_user("admin.act", "Admin Active", "admin", is_active=True)
            add_user("admin.off", "Admin Locked", "admin", is_active=False)
            teacher1 = add_user("gv.act1", "GV 1", "teacher", is_active=True)
            add_user("gv.act2", "GV 2", "teacher", is_active=True)
            add_user("gv.off", "GV Locked", "teacher", is_active=False)

            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, '6A', 6) RETURNING id",
                (teacher1,),
            )
            class1 = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (NULL, '6B', 6) RETURNING id"
            )

            def add_student(
                name: str, active: bool, classroom_id: UUID | None = class1
            ) -> UUID:
                cur.execute(
                    "INSERT INTO public.students (classroom_id, full_name, grade_level, is_active) VALUES (%s, %s, 6, %s) RETURNING id",
                    (classroom_id, name, active),
                )
                return cur.fetchone()["id"]

            s1 = add_student("HS Có TK Hoạt Động", True)
            add_student("HS Chưa Có TK", True)
            s3 = add_student("HS Có TK Khóa", True)
            add_student("HS Đã Nghỉ Không TK", False)
            add_student("HS Chưa Xếp Lớp Không TK", True, classroom_id=None)
            s_orphan_acc = add_student("HS Chưa Xếp Lớp Có TK", True, classroom_id=None)
            add_student("HS Chưa Xếp Lớp Đã Nghỉ", False, classroom_id=None)

            add_user("hs.act1", "HS 1", "student", is_active=True, student_id=s1)
            add_user("hs.off3", "HS 3", "student", is_active=False, student_id=s3)
            add_user(
                "hs.orphan", "HS Chưa Xếp Lớp", "student", is_active=True, student_id=s_orphan_acc
            )

            for idx, status in enumerate(("pending", "indexing", "ready", "ready", "failed", None)):
                cur.execute(
                    """
                    INSERT INTO public.documents (title, doc_type, grade_level, storage_path)
                    VALUES (%s, 'textbook', 6, %s)
                    RETURNING id
                    """,
                    (f"Tài liệu {idx}", f"documents/doc-{idx}.pdf"),
                )
                doc_id = cur.fetchone()["id"]
                if status is not None:
                    cur.execute(
                        """
                        INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model)
                        VALUES (%s, %s, 'materials', 'test-model')
                        """,
                        (doc_id, status),
                    )
            conn.commit()

        with signed_in(self.app, role="admin", user_id=uuid4()):
            resp = self.client.get("/api/admin/overview")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(
            resp.json(),
            {
                "active_users_by_role": {"admin": 1, "teacher": 2, "student": 2},
                "classrooms_total": 2,
                "classrooms_unassigned": 1,
                "students_total": 5,
                "students_without_account": 1,
                "students_without_classroom": 2,
                "documents_by_index_status": {
                    "pending": 1,
                    "indexing": 1,
                    "ready": 2,
                    "failed": 1,
                    "none": 1,
                },
            },
        )

    def test_overview_forbids_non_admin(self):
        with signed_in(self.app, role="teacher", user_id=uuid4()):
            self.assertEqual(self.client.get("/api/admin/overview").status_code, 403)
        with signed_in(self.app, role="student", user_id=uuid4(), student_id=uuid4()):
            self.assertEqual(self.client.get("/api/admin/overview").status_code, 403)

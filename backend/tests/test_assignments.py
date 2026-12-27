from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import threading
import time
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import auth
from app.access import require_assignment
from app.main import create_app
from app.routers import assignments as assignments_router
from app.school_year import VN_TZ
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class AssignmentsApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, assignments_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_fixtures()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.assessment_results")
            cur.execute("DELETE FROM public.submissions")
            cur.execute("DELETE FROM public.assignments")
            cur.execute("DELETE FROM public.practice_reviews")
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
            self.tree_id = cur.fetchone()["id"]

            def add_user(username: str, full_name: str, role: str, student_id: UUID | None = None) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.users
                      (username, password_hash, full_name, role, student_id, must_change_password)
                    VALUES (%s, %s, %s, %s, %s, false)
                    RETURNING id
                    """,
                    (username, pw_hash, full_name, role, student_id),
                )
                return cur.fetchone()["id"]

            def add_classroom(teacher_id: UUID | None, name: str) -> UUID:
                cur.execute(
                    "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, %s, 6) RETURNING id",
                    (teacher_id, name),
                )
                return cur.fetchone()["id"]

            def add_student(classroom_id: UUID | None, full_name: str, *, active: bool = True) -> tuple[UUID, UUID]:
                cur.execute(
                    """
                    INSERT INTO public.students (classroom_id, full_name, grade_level, is_active)
                    VALUES (%s, %s, 6, %s)
                    RETURNING id
                    """,
                    (classroom_id, full_name, active),
                )
                sid = cur.fetchone()["id"]
                cur.execute(
                    "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                    (sid, self.tree_id),
                )
                return sid, cur.fetchone()["id"]

            self.teacher1 = add_user("gv.asg1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.asg2", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.asg", "Quản trị viên", "admin")

            self.class1 = add_classroom(self.teacher1, "Lớp 6A")
            self.class2 = add_classroom(self.teacher2, "Lớp 6B")
            self.class_unassigned = add_classroom(None, "Lớp chưa gán")

            self.student1, self.profile1 = add_student(self.class1, "Nguyễn Văn An")
            self.student1b, self.profile1b = add_student(self.class1, "Trần Thị Bình")
            self.student_inactive, self.profile_inactive = add_student(
                self.class1, "Lê Nghỉ Học", active=False
            )
            self.student_orphan, self.profile_orphan = add_student(None, "Phạm Không Lớp")
            self.student_unassigned, self.profile_unassigned = add_student(
                self.class_unassigned, "Hoàng Chưa Gán"
            )
            self.student_user = add_user("hs.asg1", "Nguyễn Văn An", "student", student_id=self.student1)
            conn.commit()

    def _insert_review(
        self,
        profile_id: UUID,
        *,
        approved_version_id: str | None = "v2",
        versions: list[dict] | None = None,
    ) -> UUID:
        review_id = uuid4()
        if versions is None:
            versions = [
                {
                    "version_id": "v1",
                    "paper": {"sections": [{"question_type": "short_answer", "exercises": [{"question": "Bản cũ"}]}]},
                },
                {
                    "version_id": "v2",
                    "paper": {
                        "sections": [
                            {
                                "question_type": "short_answer",
                                "exercises": [
                                    {
                                        "exercise_id": "short_answer:0",
                                        "question": "2 + 3 = ?",
                                        "answer": "5",
                                        "solution": "2 + 3 = 5",
                                    }
                                ],
                            }
                        ],
                        "complete": True,
                        "processing_timings": {"steps": []},
                        "warnings": ["cảnh báo cũ"],
                        "retrieval_seconds": 0.4,
                        "latency_seconds": 1.2,
                    },
                },
            ]
        data = {
            "review_id": review_id.hex,
            "generator_input": {"student_profile_id": str(profile_id)},
            "approved_version_id": approved_version_id,
            "versions": versions,
        }
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.practice_reviews (id, profile_id, created_by, approved_version_id, data)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (review_id, profile_id, self.teacher1, approved_version_id, Jsonb(data)),
            )
            conn.commit()
        return review_id

    def test_assign_practice_snapshot_default_title_duplicate_and_review_mutation_isolation(self):
        review_id = self._insert_review(self.profile1, approved_version_id="v2")
        expected_default_title = f"Đề luyện ngày {datetime.now(VN_TZ).date().strftime('%d/%m/%Y')}"

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r = self.client.post("/api/assignments/practice", json={"review_id": str(review_id)})
            self.assertEqual(r.status_code, 201, r.text)
            body = r.json()
            assignment_id = body["id"]
            self.assertEqual(body["title"], expected_default_title)
            self.assertEqual(body["kind"], "practice")
            self.assertEqual(body["classroom_id"], str(self.class1))
            self.assertEqual(body["classroom_name"], "Lớp 6A")
            self.assertEqual(body["version_id"], "v2")
            self.assertFalse(body["has_answer_key"])
            self.assertNotIn("exam_key", body)
            self.assertNotIn("answer_key_key", body)

            # Paper is exact approved version without transient metadata keys
            paper = body["paper"]
            for stripped in ("processing_timings", "warnings", "retrieval_seconds", "latency_seconds"):
                self.assertNotIn(stripped, paper)
            self.assertEqual(paper["sections"][0]["exercises"][0]["answer"], "5")

            # One submission created in same transaction
            self.assertEqual(len(body["submissions"]), 1)
            self.assertEqual(body["submissions"][0]["student_id"], str(self.student1))
            self.assertEqual(body["submissions"][0]["status"], "assigned")
            self.assertFalse(body["submissions"][0]["has_file"])
            self.assertNotIn("file_key", body["submissions"][0])

            # Duplicate assignment of same approved version -> 409 from unique index
            r_dup = self.client.post("/api/assignments/practice", json={"review_id": str(review_id)})
            self.assertEqual(r_dup.status_code, 409, r_dup.text)
            self.assertEqual(r_dup.json()["detail"], "Đề này đã được giao.")

            # Mutating practice_reviews afterwards must NOT change assignments.paper
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.practice_reviews
                    SET data = jsonb_set(data, '{versions,1,paper,sections,0,exercises,0,question}', '"ĐÃ SỬA"')
                    WHERE id = %s
                    """,
                    (review_id,),
                )
                conn.commit()

            detail = self.client.get(f"/api/assignments/{assignment_id}").json()
            self.assertEqual(detail["paper"]["sections"][0]["exercises"][0]["question"], "2 + 3 = ?")

    def test_assign_practice_validation_and_precondition_errors(self):
        unapproved = self._insert_review(self.profile1, approved_version_id=None)
        missing_ver = self._insert_review(self.profile1, approved_version_id="v999")
        inactive_rev = self._insert_review(self.profile_inactive, approved_version_id="v2")
        orphan_rev = self._insert_review(self.profile_orphan, approved_version_id="v2")
        valid_rev = self._insert_review(self.profile1, approved_version_id="v2")

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_unapp = self.client.post("/api/assignments/practice", json={"review_id": str(unapproved)})
            self.assertEqual(r_unapp.status_code, 409)
            self.assertEqual(r_unapp.json()["detail"], "Hãy duyệt đề trước khi giao.")

            r_missing_ver = self.client.post("/api/assignments/practice", json={"review_id": str(missing_ver)})
            self.assertEqual(r_missing_ver.status_code, 409)

            r_inactive = self.client.post("/api/assignments/practice", json={"review_id": str(inactive_rev)})
            self.assertEqual(r_inactive.status_code, 409)
            self.assertEqual(r_inactive.json()["detail"], "Học sinh này đã nghỉ, không thể giao bài.")

            # Naive due_at (no timezone) -> 400
            r_naive = self.client.post(
                "/api/assignments/practice",
                json={"review_id": str(valid_rev), "due_at": "2099-01-01T10:00:00"},
            )
            self.assertEqual(r_naive.status_code, 400)

            # Past due_at -> 400
            past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            r_past = self.client.post(
                "/api/assignments/practice",
                json={"review_id": str(valid_rev), "due_at": past},
            )
            self.assertEqual(r_past.status_code, 400)

            # Title & instructions validation (blank, too long, NUL) -> 400/422, never 500
            for bad_body in (
                {"review_id": str(valid_rev), "title": ""},
                {"review_id": str(valid_rev), "title": "   "},
                {"review_id": str(valid_rev), "title": "A" * 201},
                {"review_id": str(valid_rev), "title": "Đề\x00lỗi"},
                {"review_id": str(valid_rev), "instructions": "B" * 2001},
                {"review_id": str(valid_rev), "instructions": "Ghi chú\x00lỗi"},
            ):
                resp = self.client.post("/api/assignments/practice", json=bad_body)
                self.assertIn(resp.status_code, (400, 422), f"{bad_body}: {resp.text}")

            # Valid title with spaces trimmed + future aware due_at
            future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
            r_ok = self.client.post(
                "/api/assignments/practice",
                json={
                    "review_id": str(valid_rev),
                    "title": "  Bài ôn tập cuối tuần  ",
                    "instructions": "  Làm cẩn thận  ",
                    "due_at": future,
                },
            )
            self.assertEqual(r_ok.status_code, 201, r_ok.text)
            self.assertEqual(r_ok.json()["title"], "Bài ôn tập cuối tuần")
            self.assertEqual(r_ok.json()["instructions"], "Làm cẩn thận")

        # Admin assigning to student with classroom_id=None -> 409
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_orphan = self.client.post("/api/assignments/practice", json={"review_id": str(orphan_rev)})
            self.assertEqual(r_orphan.status_code, 409)

    def test_list_detail_transfer_persistence_no_storage_keys_and_admin_access(self):
        rev1 = self._insert_review(self.profile1, approved_version_id="v2")
        rev_unassigned = self._insert_review(self.profile_unassigned, approved_version_id="v2")
        due_past = datetime.now(timezone.utc) - timedelta(hours=2)

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_prac = self.client.post(
                "/api/assignments/practice",
                json={"review_id": str(rev1), "title": "Đề cá nhân"},
            )
            self.assertEqual(r_prac.status_code, 201, r_prac.text)
            prac_id = r_prac.json()["id"]

        # Seed an exam assignment with exam_key, answer_key_key, and 2 submissions (1 late with file_key)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assignments
                  (classroom_id, created_by, kind, title, due_at, exam_key, answer_key_key, created_at)
                VALUES (%s, %s, 'exam', 'Đề kiểm tra', %s, 'exams/secret.pdf', 'answers/key.pdf', now() + interval '1 second')
                RETURNING id
                """,
                (self.class1, self.teacher1, due_past),
            )
            exam_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.submissions
                  (assignment_id, student_id, status, mode, file_key, submitted_at, score)
                VALUES
                  (%s, %s, 'graded', 'paper', 'submissions/hs1.pdf', %s, 8.50),
                  (%s, %s, 'submitted', 'online', NULL, %s, NULL)
                """,
                (
                    exam_id,
                    self.student1,
                    due_past + timedelta(minutes=30),
                    exam_id,
                    self.student1b,
                    due_past - timedelta(minutes=30),
                ),
            )
            # Transfer student1 to class2 AFTER assignment was created
            cur.execute(
                "UPDATE public.students SET classroom_id = %s WHERE id = %s",
                (self.class2, self.student1),
            )
            conn.commit()

        # teacher1 lists class1 assignments -> newest first, accurate status_counts & student_name
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_list = self.client.get(f"/api/assignments?classroom_id={self.class1}")
            self.assertEqual(r_list.status_code, 200, r_list.text)
            items = r_list.json()["items"]
            self.assertEqual([item["id"] for item in items], [str(exam_id), prac_id])
            self.assertIsNone(items[0]["student_name"])
            self.assertEqual(items[0]["status_counts"]["graded"], 1)
            self.assertEqual(items[0]["status_counts"]["submitted"], 1)
            self.assertEqual(items[0]["status_counts"]["assigned"], 0)
            self.assertEqual(items[1]["student_name"], "Nguyễn Văn An")
            self.assertEqual(items[1]["status_counts"]["assigned"], 1)

            # Detail hides storage keys, exposes has_answer_key/has_file/is_late, keeps transferred student
            r_detail = self.client.get(f"/api/assignments/{exam_id}")
            self.assertEqual(r_detail.status_code, 200, r_detail.text)
            detail = r_detail.json()
            self.assertTrue(detail["has_answer_key"])
            self.assertNotIn("exam_key", detail)
            self.assertNotIn("answer_key_key", detail)
            by_sid = {sub["student_id"]: sub for sub in detail["submissions"]}
            self.assertIn(str(self.student1), by_sid)
            self.assertTrue(by_sid[str(self.student1)]["is_late"])
            self.assertTrue(by_sid[str(self.student1)]["has_file"])
            self.assertEqual(by_sid[str(self.student1)]["score"], 8.5)
            self.assertNotIn("file_key", by_sid[str(self.student1)])
            self.assertFalse(by_sid[str(self.student1b)]["is_late"])
            self.assertFalse(by_sid[str(self.student1b)]["has_file"])

        # Admin can assign and see unassigned classroom
        with signed_in(self.app, role="admin", user_id=self.admin):
            r_adm = self.client.post(
                "/api/assignments/practice",
                json={"review_id": str(rev_unassigned), "title": "Bài lớp chưa gán"},
            )
            self.assertEqual(r_adm.status_code, 201, r_adm.text)
            all_ids = [item["id"] for item in self.client.get("/api/assignments").json()["items"]]
            self.assertIn(r_adm.json()["id"], all_ids)
            self.assertIn(prac_id, all_ids)

    def test_other_teacher_gets_404_on_every_endpoint_and_student_forbidden(self):
        rev1 = self._insert_review(self.profile1, approved_version_id="v2")
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            asg_id = self.client.post("/api/assignments/practice", json={"review_id": str(rev1)}).json()["id"]

        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(
                self.client.post("/api/assignments/practice", json={"review_id": str(rev1)}).status_code,
                404,
            )
            self.assertEqual(self.client.get("/api/assignments").json()["items"], [])
            self.assertEqual(
                self.client.get(f"/api/assignments?classroom_id={self.class1}").status_code,
                404,
            )
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}").status_code, 404)
            self.assertEqual(self.client.delete(f"/api/assignments/{asg_id}").status_code, 404)

        with signed_in(
            self.app, role="student", user_id=self.student_user, student_id=self.student1
        ):
            self.assertEqual(self.client.get("/api/assignments").status_code, 403)
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}").status_code, 403)
            self.assertEqual(self.client.delete(f"/api/assignments/{asg_id}").status_code, 403)

        stu_obj = auth.User(
            id=self.student_user,
            username="hs.asg1",
            full_name="Nguyễn Văn An",
            role="student",
            student_id=self.student1,
            must_change_password=False,
        )
        with self.connect() as conn, conn.cursor() as cur:
            with self.assertRaises(HTTPException) as ctx:
                require_assignment(cur, stu_obj, UUID(asg_id))
            self.assertEqual(ctx.exception.status_code, 404)

    def test_delete_rules_and_real_two_connection_race_with_student_submit(self):
        rev_ok = self._insert_review(self.profile1, approved_version_id="v2")
        rev_race = self._insert_review(self.profile1b, approved_version_id="v2")

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            asg_ok = self.client.post("/api/assignments/practice", json={"review_id": str(rev_ok)}).json()
            asg_ok_id = asg_ok["id"]
            sub_ok_id = asg_ok["submissions"][0]["id"]

            # in_progress can still be revoked
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE public.submissions SET status = 'in_progress' WHERE id = %s",
                    (sub_ok_id,),
                )
                conn.commit()
            r_del_ok = self.client.delete(f"/api/assignments/{asg_ok_id}")
            self.assertEqual(r_del_ok.status_code, 204, r_del_ok.text)
            self.assertEqual(self.client.get(f"/api/assignments/{asg_ok_id}").status_code, 404)

            # Create second assignment for real 2-connection race test
            asg_race = self.client.post("/api/assignments/practice", json={"review_id": str(rev_race)}).json()
            asg_race_id = asg_race["id"]
            sub_race_id = asg_race["submissions"][0]["id"]

        # Connection 1: student starts submitting and holds row lock BEFORE teacher revokes
        started = threading.Event()
        with psycopg.connect(self.database_url, row_factory=dict_row) as student_conn:
            with student_conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.submissions
                    SET status = 'submitted', mode = 'online', submitted_at = now()
                    WHERE id = %s
                    """,
                    (sub_race_id,),
                )

            def _revoke():
                with signed_in(self.app, role="teacher", user_id=self.teacher1):
                    started.set()
                    return self.client.delete(f"/api/assignments/{asg_race_id}")

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(_revoke)
                self.assertTrue(started.wait(timeout=3.0))
                # Teacher DELETE must block on SELECT ... FOR UPDATE while student holds lock
                time.sleep(0.15)
                self.assertFalse(future.done())
                # Student commits submission -> teacher unblocks and gets 409
                student_conn.commit()
                resp = future.result(timeout=10.0)

        self.assertEqual(resp.status_code, 409, resp.text)
        self.assertEqual(resp.json()["detail"], "Đã có học sinh nộp bài nên không thể thu hồi.")

        # Submission and assignment remain intact in DB
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, mode FROM public.submissions WHERE id = %s", (sub_race_id,))
            row = cur.fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], "submitted")
            self.assertEqual(row["mode"], "online")

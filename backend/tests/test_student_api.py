from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import threading
import time
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import auth
from app.main import create_app
from app.routers import student as student_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase

SECRET_ANSWER_1 = "DAP_AN_BI_MAT_9911"
SECRET_SOLUTION_1 = "LOI_GIAI_BI_MAT_8822"
SECRET_REASON_1 = "LY_DO_DO_KHO_7733"
SECRET_OBJECTIVE_1 = "MUC_TIEU_BI_MAT_6644"
SECRET_SUPPORT_1 = "HO_TRO_GV_5555"
SECRET_SOURCE_1 = "CAU_GOC_BI_MAT_4466"
SECRET_RESULT_1 = "KET_QUA_NOI_BO_3377"
SECRET_COMMENT_1 = "NHAN_XET_GV_2288"
SECRET_ERROR_1 = "LOI_HE_THONG_1199"
SECRET_FILE_1 = "submissions/bi_mat_0011.pdf"

ALL_SECRETS = (
    SECRET_ANSWER_1,
    SECRET_SOLUTION_1,
    SECRET_REASON_1,
    SECRET_OBJECTIVE_1,
    SECRET_SUPPORT_1,
    SECRET_SOURCE_1,
    SECRET_RESULT_1,
    SECRET_COMMENT_1,
    SECRET_ERROR_1,
    SECRET_FILE_1,
    "ROGUE_OPTION_SECRET",
)


def _sample_paper_with_secrets() -> dict:
    return {
        "sections": [
            {
                "question_type": "multiple_choice",
                "exercises": [
                    {
                        "exercise_id": "multiple_choice:0",
                        "question": "2 + 2 bằng mấy?",
                        "options": {
                            "A": "3",
                            "B": "4",
                            "C": "5",
                            "D": "6",
                            "answer": "ROGUE_OPTION_SECRET",
                        },
                        "hints": ["Đếm thêm 2 đơn vị"],
                        "answer": SECRET_ANSWER_1,
                        "solution": SECRET_SOLUTION_1,
                        "difficulty": "foundation",
                        "difficulty_reason": SECRET_REASON_1,
                        "learning_objective": SECRET_OBJECTIVE_1,
                        "support": SECRET_SUPPORT_1,
                        "source_question_ids": [SECRET_SOURCE_1],
                    }
                ],
            },
            {
                "question_type": "written",
                "exercises": [
                    {
                        "exercise_id": "written:0",
                        "question": "Trình bày cách tính 12 × 5.",
                        "hints": ["Tách 12 = 10 + 2"],
                        "answer": SECRET_ANSWER_1,
                        "solution": SECRET_SOLUTION_1,
                        "difficulty": "standard",
                        "difficulty_reason": SECRET_REASON_1,
                        "learning_objective": SECRET_OBJECTIVE_1,
                        "support": SECRET_SUPPORT_1,
                        "source_question_ids": [SECRET_SOURCE_1],
                    }
                ],
            },
        ],
        "complete": True,
    }


class StudentApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, student_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_fixtures()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.submissions")
            cur.execute("DELETE FROM public.assignments")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_fixtures(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES
                  ('gv.stu', %s, 'Giáo viên', 'teacher', false),
                  ('admin.stu', %s, 'Quản trị', 'admin', false)
                RETURNING id
                """,
                (pw_hash, pw_hash),
            )
            rows = cur.fetchall()
            self.teacher_id = rows[0]["id"]
            self.admin_id = rows[1]["id"]

            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, '6A', 6) RETURNING id",
                (self.teacher_id,),
            )
            self.classroom_id = cur.fetchone()["id"]

            cur.execute(
                """
                INSERT INTO public.students (classroom_id, full_name, grade_level)
                VALUES (%s, 'Học sinh Một', 6), (%s, 'Học sinh Hai', 6)
                RETURNING id
                """,
                (self.classroom_id, self.classroom_id),
            )
            stus = cur.fetchall()
            self.student1 = stus[0]["id"]
            self.student2 = stus[1]["id"]

            cur.execute(
                """
                INSERT INTO public.users
                  (username, password_hash, full_name, role, student_id, must_change_password)
                VALUES
                  ('hs.one', %s, 'Học sinh Một', 'student', %s, false),
                  ('hs.two', %s, 'Học sinh Hai', 'student', %s, false)
                RETURNING id
                """,
                (pw_hash, self.student1, pw_hash, self.student2),
            )
            u_rows = cur.fetchall()
            self.student1_user = u_rows[0]["id"]
            self.student2_user = u_rows[1]["id"]
            conn.commit()

    def _create_assignment_and_submission(
        self,
        *,
        student_id: UUID,
        kind: str = "practice",
        title: str = "Bài luyện tập",
        instructions: str | None = "Làm đủ các câu",
        due_at: datetime | None = None,
        paper: object = None,
        exam_key: str | None = None,
        parsed_questions: object = None,
        status: str = "assigned",
        mode: str | None = None,
        answers: dict | None = None,
        score: float | None = None,
        submitted_at: datetime | None = None,
        published_at: datetime | None = None,
        result: dict | None = None,
        teacher_comment: str | None = None,
        error: str | None = None,
        file_key: str | None = None,
    ) -> tuple[UUID, UUID]:
        if kind == "practice" and paper is None:
            paper = _sample_paper_with_secrets()
        if kind == "exam" and exam_key is None:
            exam_key = "exams/de.pdf"
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assignments
                  (classroom_id, created_by, kind, title, instructions, due_at, paper, exam_key, parsed_questions)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    self.classroom_id,
                    self.teacher_id,
                    kind,
                    title,
                    instructions,
                    due_at,
                    Jsonb(paper) if paper is not None else None,
                    exam_key,
                    Jsonb(parsed_questions) if parsed_questions is not None else None,
                ),
            )
            asg_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.submissions
                  (assignment_id, student_id, status, mode, answers, file_key, result, score,
                   teacher_comment, error, submitted_at, published_at)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    asg_id,
                    student_id,
                    status,
                    mode,
                    Jsonb(answers or {}),
                    file_key,
                    Jsonb(result) if result is not None else None,
                    score,
                    teacher_comment,
                    error,
                    submitted_at,
                    published_at,
                ),
            )
            sub_id = cur.fetchone()["id"]
            conn.commit()
        return asg_id, sub_id

    def test_list_assignments_exact_keys_status_mapping_score_hiding_and_corrupt_jsonb(self):
        now = datetime.now(timezone.utc)
        subs: dict[str, UUID] = {}

        # All 7 statuses, with scores and secrets present in DB
        for st, score in (
            ("assigned", None),
            ("in_progress", None),
            ("submitted", None),
            ("grading", None),
            ("graded", 9.25),
            ("published", 9.25),
            ("failed", None),
        ):
            submitted_like = st in ("submitted", "grading", "graded", "published", "failed")
            _, sid = self._create_assignment_and_submission(
                student_id=self.student1,
                title=f"Bài {st}",
                status=st,
                mode="online" if submitted_like else None,
                submitted_at=now if submitted_like else None,
                published_at=now if st == "published" else None,
                result={"detail": SECRET_RESULT_1} if st in ("graded", "published") else None,
                score=score,
                teacher_comment=SECRET_COMMENT_1,
                error=SECRET_ERROR_1 if st == "failed" else None,
                file_key=SECRET_FILE_1,
            )
            subs[st] = sid

        # Corrupted paper & exam with valid / corrupted parsed_questions
        _, sid_bad_paper = self._create_assignment_and_submission(
            student_id=self.student1,
            kind="practice",
            title="Đề hỏng cấu trúc",
            paper={"sections": [123, {"exercises": "not-an-array"}, {"exercises": None}]},
        )
        _, sid_exam_ok = self._create_assignment_and_submission(
            student_id=self.student1,
            kind="exam",
            title="Đề PDF chuẩn",
            parsed_questions=[{"id": "1"}, {"id": "2"}, {"id": "3"}],
        )
        _, sid_exam_bad = self._create_assignment_and_submission(
            student_id=self.student1,
            kind="exam",
            title="Đề PDF lỗi json",
            parsed_questions={"not": "array"},
        )

        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            resp = self.client.get("/api/student/assignments")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")

        for secret in ALL_SECRETS:
            self.assertNotIn(secret, resp.text)

        items = resp.json()["items"]
        expected_keys = {
            "submission_id",
            "title",
            "kind",
            "due_at",
            "status",
            "submitted_at",
            "is_late",
            "question_count",
            "score",
        }
        for item in items:
            self.assertEqual(set(item.keys()), expected_keys)

        by_id = {item["submission_id"]: item for item in items}
        self.assertEqual(by_id[str(subs["assigned"])]["status"], "assigned")
        self.assertEqual(by_id[str(subs["in_progress"])]["status"], "in_progress")
        self.assertEqual(by_id[str(subs["submitted"])]["status"], "submitted")
        self.assertEqual(by_id[str(subs["grading"])]["status"], "submitted")
        self.assertEqual(by_id[str(subs["graded"])]["status"], "submitted")
        self.assertEqual(by_id[str(subs["failed"])]["status"], "submitted")
        self.assertEqual(by_id[str(subs["published"])]["status"], "published")

        # Score visible ONLY for published (graded with score=9.25 MUST be null)
        self.assertIsNone(by_id[str(subs["graded"])]["score"])
        self.assertEqual(by_id[str(subs["published"])]["score"], 9.25)
        self.assertEqual(by_id[str(subs["assigned"])]["question_count"], 2)
        self.assertEqual(by_id[str(sid_bad_paper)]["question_count"], 0)
        self.assertIsNone(by_id[str(sid_exam_ok)]["question_count"])
        self.assertIsNone(by_id[str(sid_exam_bad)]["question_count"])

        # Student account without student_id -> empty list / 404, not 500
        with signed_in(self.app, role="student", user_id=uuid4(), student_id=None):
            r_no_sid = self.client.get("/api/student/assignments")
            self.assertEqual(r_no_sid.status_code, 200)
            self.assertEqual(r_no_sid.json(), {"items": []})
            self.assertEqual(
                self.client.get(f"/api/student/submissions/{subs['assigned']}").status_code,
                404,
            )

    def test_get_submission_exact_allowlist_and_zero_answer_leakage(self):
        now = datetime.now(timezone.utc)
        _, sub_id = self._create_assignment_and_submission(
            student_id=self.student1,
            status="graded",
            mode="online",
            submitted_at=now,
            score=8.0,
            answers={"multiple_choice:0": "B", "rogue_unknown_id": "junk"},
            result={"secret": SECRET_RESULT_1},
            teacher_comment=SECRET_COMMENT_1,
            error=SECRET_ERROR_1,
            file_key=SECRET_FILE_1,
        )

        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            resp = self.client.get(f"/api/student/submissions/{sub_id}")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")

        # Raw JSON scan: zero planted secrets anywhere
        for secret in ALL_SECRETS:
            self.assertNotIn(secret, resp.text)

        body = resp.json()
        self.assertEqual(
            set(body.keys()),
            {
                "submission_id",
                "kind",
                "title",
                "instructions",
                "due_at",
                "has_exam_file",
                "status",
                "mode",
                "has_file",
                "submitted_at",
                "is_late",
                "answers",
                "questions",
            },
        )
        self.assertFalse(body["has_exam_file"])
        self.assertEqual(body["status"], "submitted")
        self.assertEqual(body["mode"], "online")
        self.assertTrue(body["has_file"])
        # answers filtered to valid exercise_ids only
        self.assertEqual(body["answers"], {"multiple_choice:0": "B"})

        self.assertEqual(len(body["questions"]), 2)
        q_mc, q_written = body["questions"]
        self.assertEqual(
            set(q_mc.keys()),
            {"exercise_id", "number", "question_type", "question", "options", "hints"},
        )
        self.assertEqual(set(q_mc["options"].keys()), {"A", "B", "C", "D"})
        self.assertEqual(q_mc["number"], 1)

        self.assertEqual(
            set(q_written.keys()),
            {"exercise_id", "number", "question_type", "question", "hints"},
        )
        self.assertEqual(q_written["number"], 2)

    def test_result_appears_only_while_published_and_hides_internal_fields(self):
        result = {"questions": [
            {"exercise_id": "multiple_choice:0", "number": 1, "correctness": "correct", "completion": "complete",
             "errors": [], "feedback": "", "graded_by": "code"},
            {"exercise_id": "written:0", "number": 2, "correctness": "partially_correct", "completion": "incomplete",
             "errors": [{"error_type": "x", "possible_cause": SECRET_RESULT_1, "severity": "high"}],
             "feedback": "Em viết thêm bước tách số nhé.", "graded_by": "ai"},
            {"exercise_id": "rogue", "correctness": "incorrect", "feedback": SECRET_RESULT_1}]}
        _, sub_id = self._create_assignment_and_submission(
            student_id=self.student1, status="graded", mode="online", submitted_at=datetime.now(timezone.utc),
            score=7.5, result=result, teacher_comment="Em làm tốt.", error=SECRET_ERROR_1, file_key=SECRET_FILE_1)

        def fetch():
            with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
                return self.client.get(f"/api/student/submissions/{sub_id}")

        def set_status(status):
            with self.connect() as conn:
                conn.execute("UPDATE public.submissions SET status = %s, published_at = now() WHERE id = %s", (status, sub_id))

        for status in ("submitted", "grading", "failed", "graded"):
            set_status(status)
            response = fetch()
            self.assertNotIn("result", response.json())
            for secret in (*ALL_SECRETS, "Em làm tốt.", "Em viết thêm", '"score"'):
                self.assertNotIn(secret, response.text)

        set_status("published")
        response = fetch()
        body = response.json()
        self.assertEqual(set(body["result"]), {"score", "teacher_comment", "published_at", "questions"})
        self.assertEqual((body["result"]["score"], body["result"]["teacher_comment"]), (7.5, "Em làm tốt."))
        self.assertEqual(body["result"]["questions"], [
            {"exercise_id": "multiple_choice:0", "correctness": "correct", "feedback": "",
             "correct_answer": SECRET_ANSWER_1, "solution": SECRET_SOLUTION_1},
            {"exercise_id": "written:0", "correctness": "partially_correct", "feedback": "Em viết thêm bước tách số nhé.",
             "correct_answer": SECRET_ANSWER_1, "solution": SECRET_SOLUTION_1}])
        for secret in set(ALL_SECRETS) - {SECRET_ANSWER_1, SECRET_SOLUTION_1}:
            self.assertNotIn(secret, response.text)

        set_status("graded")  # gỡ công bố: mất ngay
        self.assertNotIn("result", fetch().json())

    def test_submitting_wakes_the_grading_worker_once(self):
        _, sub_id = self._create_assignment_and_submission(student_id=self.student1)
        with patch.object(student_router.grading_worker, "wake") as wake, signed_in(
                self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            for expected in (200, 409):
                response = self.client.post(f"/api/student/submissions/{sub_id}/submit", json={"answers": {}})
                self.assertEqual(response.status_code, expected)
        wake.assert_called_once_with()

    def test_put_answers_submit_validation_overdue_double_submit_exam_and_revoked(self):
        past_due = datetime.now(timezone.utc) - timedelta(hours=1)
        asg_id, sub_id = self._create_assignment_and_submission(
            student_id=self.student1, due_at=past_due
        )
        _, exam_sub_id = self._create_assignment_and_submission(
            student_id=self.student1, kind="exam", title="Bài kiểm tra giấy"
        )

        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            # Validation errors (unknown id, invalid MC, >5000 chars, NUL, non-string)
            for bad_payload, expected_codes in (
                ({"answers": {"unknown:0": "A"}}, (400,)),
                ({"answers": {"multiple_choice:0": "E"}}, (400,)),
                ({"answers": {"multiple_choice:0": "a"}}, (400,)),
                ({"answers": {"written:0": "x" * 5001}}, (400,)),
                ({"answers": {"written:0": "a\x00b"}}, (400,)),
                ({"answers": {"written:0": 123}}, (400, 422)),
                ({"answers": {"written:0": None}}, (400, 422)),
            ):
                r_bad = self.client.put(f"/api/student/submissions/{sub_id}/answers", json=bad_payload)
                self.assertIn(r_bad.status_code, expected_codes, f"{bad_payload}: {r_bad.text}")
                for secret in ALL_SECRETS:
                    self.assertNotIn(secret, r_bad.text)

            # Save draft: preserves newlines, whitespace-only -> "", partial answers ok
            r_put1 = self.client.put(
                f"/api/student/submissions/{sub_id}/answers",
                json={"answers": {"multiple_choice:0": "B", "written:0": "Dòng 1\nDòng 2"}},
            )
            self.assertEqual(r_put1.status_code, 200, r_put1.text)
            self.assertEqual(r_put1.headers.get("cache-control"), "no-store")
            self.assertEqual(r_put1.json()["status"], "in_progress")
            self.assertEqual(
                r_put1.json()["answers"],
                {"multiple_choice:0": "B", "written:0": "Dòng 1\nDòng 2"},
            )

            # Second PUT replaces all answers completely (omitting multiple_choice:0 clears it)
            r_put2 = self.client.put(
                f"/api/student/submissions/{sub_id}/answers",
                json={"answers": {"written:0": "   \n  "}},
            )
            self.assertEqual(r_put2.status_code, 200, r_put2.text)
            self.assertEqual(r_put2.json()["answers"], {"written:0": ""})

            # Overdue submit succeeds and marks is_late=True
            r_sub1 = self.client.post(
                f"/api/student/submissions/{sub_id}/submit",
                json={"answers": {"multiple_choice:0": "B", "written:0": "12 x 5 = 60"}},
            )
            self.assertEqual(r_sub1.status_code, 200, r_sub1.text)
            self.assertEqual(r_sub1.headers.get("cache-control"), "no-store")
            self.assertEqual(r_sub1.json()["status"], "submitted")
            self.assertTrue(r_sub1.json()["is_late"])
            first_submitted_at = r_sub1.json()["submitted_at"]

            # Second submit -> 409, does NOT overwrite answers or submitted_at
            r_sub2 = self.client.post(
                f"/api/student/submissions/{sub_id}/submit",
                json={"answers": {"multiple_choice:0": "A"}},
            )
            self.assertEqual(r_sub2.status_code, 409, r_sub2.text)

            # PUT after submit -> 409, does NOT overwrite answers
            r_put_after = self.client.put(
                f"/api/student/submissions/{sub_id}/answers",
                json={"answers": {"multiple_choice:0": "C"}},
            )
            self.assertEqual(r_put_after.status_code, 409, r_put_after.text)
            self.assertEqual(r_put_after.json()["detail"], "Bài đã nộp, không thể sửa.")

            detail = self.client.get(f"/api/student/submissions/{sub_id}").json()
            self.assertEqual(
                detail["answers"],
                {"multiple_choice:0": "B", "written:0": "12 x 5 = 60"},
            )
            self.assertEqual(detail["submitted_at"], first_submitted_at)

            # Exam kind cannot be done online -> 409
            self.assertEqual(
                self.client.put(
                    f"/api/student/submissions/{exam_sub_id}/answers", json={"answers": {}}
                ).status_code,
                409,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/student/submissions/{exam_sub_id}/submit", json={"answers": {}}
                ).status_code,
                409,
            )

            # Revoked assignment -> 404 (not 500)
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM public.assignments WHERE id = %s", (asg_id,))
                conn.commit()
            self.assertEqual(self.client.get(f"/api/student/submissions/{sub_id}").status_code, 404)
            self.assertEqual(
                self.client.put(
                    f"/api/student/submissions/{sub_id}/answers", json={"answers": {}}
                ).status_code,
                404,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/student/submissions/{sub_id}/submit", json={"answers": {}}
                ).status_code,
                404,
            )

    def test_other_student_gets_404_on_all_endpoints_and_staff_gets_403(self):
        _, sub1 = self._create_assignment_and_submission(student_id=self.student1)

        with signed_in(self.app, role="student", user_id=self.student2_user, student_id=self.student2):
            self.assertEqual(self.client.get("/api/student/assignments").json()["items"], [])
            for method, path, body in (
                ("GET", f"/api/student/submissions/{sub1}", None),
                ("PUT", f"/api/student/submissions/{sub1}/answers", {"answers": {}}),
                ("POST", f"/api/student/submissions/{sub1}/submit", {"answers": {}}),
            ):
                resp = self.client.request(method, path, json=body)
                self.assertEqual(resp.status_code, 404, f"{method} {path}: {resp.text}")
                self.assertEqual(resp.json()["detail"], "Không tìm thấy bài tập.")

        for role, uid in (("teacher", self.teacher_id), ("admin", self.admin_id)):
            with signed_in(self.app, role=role, user_id=uid):
                self.assertEqual(self.client.get("/api/student/assignments").status_code, 403)
                self.assertEqual(self.client.get(f"/api/student/submissions/{sub1}").status_code, 403)
                self.assertEqual(
                    self.client.put(f"/api/student/submissions/{sub1}/answers", json={"answers": {}}).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post(f"/api/student/submissions/{sub1}/submit", json={"answers": {}}).status_code,
                    403,
                )

    def test_real_race_delayed_put_after_submit_and_midflight_revoke(self):
        _, sub_race = self._create_assignment_and_submission(
            student_id=self.student1,
            status="in_progress",
            mode="online",
            answers={"written:0": "Nháp cũ"},
        )

        # 1. Connection 1 submits uncommitted (holds exclusive row lock while MVCC SELECT still sees in_progress)
        started = threading.Event()
        with psycopg.connect(self.database_url, row_factory=dict_row) as submit_conn:
            with submit_conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.submissions
                    SET status = 'submitted',
                        mode = 'online',
                        answers = %s::jsonb,
                        submitted_at = now()
                    WHERE id = %s
                    """,
                    (Jsonb({"written:0": "BÀI NỘP CHÍNH THỨC"}), sub_race),
                )

            def _delayed_put():
                with signed_in(
                    self.app, role="student", user_id=self.student1_user, student_id=self.student1
                ):
                    started.set()
                    return self.client.put(
                        f"/api/student/submissions/{sub_race}/answers",
                        json={"answers": {"written:0": "NHÁP ĐẾN MUỘN"}},
                    )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(_delayed_put)
                self.assertTrue(started.wait(timeout=3.0))
                time.sleep(0.15)
                # PUT passed its SELECT (MVCC saw in_progress) and is now blocked on conditional UPDATE
                self.assertFalse(future.done())
                submit_conn.commit()
                resp = future.result(timeout=10.0)

        self.assertEqual(resp.status_code, 409, resp.text)
        self.assertEqual(resp.json()["detail"], "Bài đã nộp, không thể sửa.")

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT status, answers FROM public.submissions WHERE id = %s", (sub_race,))
            row = cur.fetchone()
            self.assertEqual(row["status"], "submitted")
            self.assertEqual(row["answers"], {"written:0": "BÀI NỘP CHÍNH THỨC"})

        # 2. Assignment revoked mid-flight while PUT already passed initial SELECT -> 404 (not 409/500)
        asg_rev, sub_rev = self._create_assignment_and_submission(
            student_id=self.student1, status="in_progress", mode="online"
        )
        started2 = threading.Event()
        with psycopg.connect(self.database_url, row_factory=dict_row) as revoke_conn:
            with revoke_conn.cursor() as cur:
                cur.execute("DELETE FROM public.assignments WHERE id = %s", (asg_rev,))

            def _put_during_revoke():
                with signed_in(
                    self.app, role="student", user_id=self.student1_user, student_id=self.student1
                ):
                    started2.set()
                    return self.client.put(
                        f"/api/student/submissions/{sub_rev}/answers",
                        json={"answers": {"written:0": "Nháp lúc thu hồi"}},
                    )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future2 = pool.submit(_put_during_revoke)
                self.assertTrue(started2.wait(timeout=3.0))
                time.sleep(0.15)
                self.assertFalse(future2.done())
                revoke_conn.commit()
                resp2 = future2.result(timeout=10.0)

        self.assertEqual(resp2.status_code, 404, resp2.text)
        self.assertEqual(resp2.json()["detail"], "Không tìm thấy bài tập.")

    def test_exam_result_hidden_before_publish_and_never_leaks_answer_key_or_read_answer(self):
        exam_secret_1 = "DAP_AN_EXAM_BI_MAT_901"
        exam_secret_2 = "LOI_GIAI_EXAM_BI_MAT_902"
        stale_answer = "NHAP_EXAM_CU_903"
        read_secret = "CHU_MAY_DOC_EXAM_904"
        error_secret = "LOI_NOI_BO_EXAM_905"
        parsed = [
            {
                "id": "q1",
                "label": "Câu 1 (Phần I)",
                "question_type": "multiple_choice",
                "text": "2 + 2 = ?",
                "options": [{"label": "A", "text": "3"}, {"label": "B", "text": "4"}],
                "diagram_description": "",
                "reference_answer": exam_secret_1,
            },
            {
                "id": "q2",
                "label": "Bài 1a",
                "question_type": "written",
                "text": "Tính chu vi hình vuông.",
                "options": [],
                "diagram_description": "Cạnh 4 cm",
                "reference_answer": exam_secret_2,
            },
        ]
        exam_result = {
            "questions": [
                {
                    "exercise_id": "q1",
                    "number": 1,
                    "correctness": "correct",
                    "completion": "complete",
                    "errors": [],
                    "feedback": "",
                    "graded_by": "code",
                    "read_answer": "B",
                },
                {
                    "exercise_id": "q2",
                    "number": 2,
                    "correctness": "partially_correct",
                    "completion": "complete",
                    "errors": [{"error_type": "x", "description": error_secret, "severity": "low"}],
                    "feedback": "Em tính lại $4 \\times 4$ nhé.",
                    "graded_by": "ai",
                    "read_answer": read_secret,
                },
            ]
        }
        _, sub_id = self._create_assignment_and_submission(
            student_id=self.student1,
            kind="exam",
            title="Kiểm tra giữa kỳ",
            parsed_questions=parsed,
            status="graded",
            mode="paper",
            file_key="submissions/exam-hs.pdf",
            answers={"q1": stale_answer},
            result=exam_result,
            score=7.5,
            submitted_at=datetime.now(timezone.utc),
            teacher_comment="Cố gắng thêm.",
        )

        def set_status(st: str):
            with self.connect() as conn:
                conn.execute(
                    """
                    UPDATE public.submissions
                    SET status = %s,
                        mode = CASE WHEN %s IN ('assigned', 'in_progress') THEN NULL ELSE 'paper' END,
                        published_at = CASE WHEN %s = 'published' THEN now() ELSE NULL END
                    WHERE id = %s
                    """,
                    (st, st, st, sub_id),
                )

        # Trước khi công bố: questions rỗng, không có result, question_count là null, không lộ gì từ parsed_questions hay đáp án.
        for st in ("assigned", "in_progress", "submitted", "grading", "graded", "failed"):
            set_status(st)
            with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
                detail = self.client.get(f"/api/student/submissions/{sub_id}")
                listing = self.client.get("/api/student/assignments")
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual(listing.status_code, 200, listing.text)
            body = detail.json()
            self.assertEqual(body["questions"], [])
            self.assertNotIn("result", body)
            row_in_list = next(item for item in listing.json()["items"] if item["submission_id"] == str(sub_id))
            self.assertIsNone(row_in_list["question_count"])
            self.assertIsNone(row_in_list["score"])
            for secret in (
                exam_secret_1, exam_secret_2, stale_answer, read_secret, error_secret,
                "Câu 1 (Phần I)", "Bài 1a", "reference_answer", "read_answer", "correct_answer", "graded_by",
            ):
                self.assertNotIn(secret, detail.text)
                self.assertNotIn(secret, listing.text)

        # Sau khi công bố: có điểm, nhận xét, result.questions đúng allowlist, tuyệt đối không có đáp án hay read_answer.
        set_status("published")
        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            detail = self.client.get(f"/api/student/submissions/{sub_id}")
            listing = self.client.get("/api/student/assignments")
        self.assertEqual(detail.status_code, 200, detail.text)
        body = detail.json()
        self.assertEqual(body["questions"], [])
        self.assertEqual(body["answers"], {})
        self.assertEqual(set(body["result"]), {"score", "teacher_comment", "published_at", "questions"})
        self.assertEqual((body["result"]["score"], body["result"]["teacher_comment"]), (7.5, "Cố gắng thêm."))
        self.assertEqual(len(body["result"]["questions"]), 2)
        for q_item in body["result"]["questions"]:
            self.assertEqual(
                set(q_item.keys()),
                {"exercise_id", "number", "label", "question", "options", "correctness", "feedback"},
            )
        q1, q2 = body["result"]["questions"]
        self.assertEqual(q1, {
            "exercise_id": "q1",
            "number": 1,
            "label": "Câu 1 (Phần I)",
            "question": "2 + 2 = ?",
            "options": {"A": "3", "B": "4"},
            "correctness": "correct",
            "feedback": "",
        })
        self.assertEqual(q2, {
            "exercise_id": "q2",
            "number": 2,
            "label": "Bài 1a",
            "question": "Tính chu vi hình vuông.\nMô tả hình: Cạnh 4 cm",
            "options": None,
            "correctness": "partially_correct",
            "feedback": "Em tính lại $4 \\times 4$ nhé.",
        })
        for forbidden in (
            exam_secret_1, exam_secret_2, stale_answer, read_secret, error_secret,
            "correct_answer", "solution", "reference_answer", "read_answer", "errors", "graded_by",
        ):
            self.assertNotIn(forbidden, detail.text)

        row_in_list = next(item for item in listing.json()["items"] if item["submission_id"] == str(sub_id))
        self.assertIsNone(row_in_list["question_count"])
        self.assertEqual(row_in_list["score"], 7.5)

        # Gỡ công bố: mất result ngay.
        set_status("graded")
        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            after_unpub = self.client.get(f"/api/student/submissions/{sub_id}")
        self.assertNotIn("result", after_unpub.json())

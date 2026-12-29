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

    def test_multiple_choice_result_shows_after_submit_without_leaking_answers(self):
        paper = _sample_paper_with_secrets()
        template = paper["sections"][0]["exercises"][0]
        paper["sections"][0]["exercises"] = [
            {**template, "exercise_id": f"multiple_choice:{index}", "answer": answer}
            for index, answer in enumerate(("B", "C.", "A", SECRET_ANSWER_1))
        ]
        _, sub_id = self._create_assignment_and_submission(student_id=self.student1, paper=paper)
        url = f"/api/student/submissions/{sub_id}"

        def set_status(status, mode="online"):
            with self.connect() as conn:
                conn.execute(
                    "UPDATE public.submissions SET status = %s, mode = %s, score = 9, published_at = now(), result = %s WHERE id = %s",
                    (status, mode, Jsonb({"questions": [
                        {"exercise_id": "multiple_choice:0", "correctness": "incorrect", "feedback": SECRET_RESULT_1}]}), sub_id))

        with patch.object(student_router.grading_worker, "wake"), signed_in(
                self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            answers = {"multiple_choice:0": "B", "multiple_choice:1": "A", "multiple_choice:3": "A", "written:0": "60"}
            self.assertEqual(self.client.put(f"{url}/answers", json={"answers": answers}).status_code, 200)
            self.assertNotIn("preliminary", self.client.get(url).json())  # chưa nộp thì không được dò đáp án
            self.assertEqual(self.client.post(f"{url}/submit", json={"answers": answers}).status_code, 200)

            expected = {"correct": 1, "total": 3, "questions": [
                {"exercise_id": "multiple_choice:0", "correctness": "correct"},
                {"exercise_id": "multiple_choice:1", "correctness": "incorrect"},
                {"exercise_id": "multiple_choice:2", "correctness": "incorrect"}]}
            self.assertEqual(self.client.get(url).json()["preliminary"], expected)
            for status in ("submitted", "grading", "failed", "graded"):
                set_status(status)
                response = self.client.get(url)
                self.assertEqual(response.json()["preliminary"], expected)  # không theo phần đang chấm
                self.assertNotIn("result", response.json())
                for secret in (*ALL_SECRETS, '"score"', '"correct_answer"', '"solution"'):
                    self.assertNotIn(secret, response.text)

            set_status("graded", mode="paper")  # bài giấy: máy có thể đọc nhầm, phải chờ giáo viên
            self.assertNotIn("preliminary", self.client.get(url).json())
            set_status("published")
            body = self.client.get(url).json()
            self.assertNotIn("preliminary", body)
            self.assertEqual(body["result"]["score"], 9)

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

    def test_student_progress_exact_keys_secrets_unpublish_and_isolation(self):
        base = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
        secret_note = "GHI_CHU_HO_SO_BI_MAT_881"
        secret_teacher = "THAY_GIAO_BI_MAT_882"
        secret_prop_summary = "TOM_TAT_DE_XUAT_BI_MAT_883"
        secret_prop_reason = "LY_DO_DE_XUAT_BI_MAT_884"
        secret_unpub_title = "BAI_CHUA_CONG_BO_BI_MAT_885"
        secret_other_title = "BAI_CUA_HOC_SINH_KHAC_886"
        secret_comment = "NHAN_XET_RIENG_BI_MAT_887"

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE public.users SET full_name = %s WHERE id = %s",
                (secret_teacher, self.teacher_id),
            )
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            tree_id = cur.fetchone()["id"]
            cur.execute(
                "SELECT code, name_vi FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                (tree_id,),
            )
            dims = cur.fetchall()
            dim_codes = [d["code"] for d in dims]

            cur.execute(
                """
                INSERT INTO public.student_profiles
                  (student_id, ability_tree_id, plain_text_profile, current_total_score, differentiation_band)
                VALUES (%s, %s, %s, 25.00, 'can_ho_tro')
                RETURNING id
                """,
                (self.student1, tree_id, secret_note),
            )
            profile1 = cur.fetchone()["id"]

            cur.execute(
                """
                INSERT INTO public.student_profiles
                  (student_id, ability_tree_id, plain_text_profile, current_total_score, differentiation_band)
                VALUES (%s, %s, 'Hồ sơ HS2', 35.00, 'kha')
                RETURNING id
                """,
                (self.student2, tree_id),
            )
            profile2 = cur.fetchone()["id"]

            cur.execute(
                """
                INSERT INTO public.ability_score_history
                  (profile_id, scores, total_score, source, changed_by, created_at)
                VALUES
                  (%s, %s::jsonb, 25.00, 'initial', %s, %s),
                  (%s, %s::jsonb, 26.50, 'teacher', %s, %s),
                  (%s, %s::jsonb, 35.00, 'initial', %s, %s)
                """,
                (
                    profile1,
                    Jsonb({dim_codes[0]: 5.0, dim_codes[1]: 5.0, "rogue_dim": 9.5, dim_codes[2]: "bad"}),
                    self.teacher_id,
                    base,
                    profile1,
                    Jsonb({dim_codes[0]: 6.5, dim_codes[1]: 5.0}),
                    self.teacher_id,
                    base + timedelta(days=1),
                    profile2,
                    Jsonb({dim_codes[0]: 8.0}),
                    self.teacher_id,
                    base,
                ),
            )
            conn.commit()

        _, sub1_old = self._create_assignment_and_submission(
            student_id=self.student1,
            kind="practice",
            title="Bài luyện 1",
            status="published",
            mode="online",
            score=7.5,
            submitted_at=base,
            published_at=base + timedelta(hours=1),
            teacher_comment=secret_comment,
            result={"questions": []},
        )
        _, sub1_new = self._create_assignment_and_submission(
            student_id=self.student1,
            kind="exam",
            title="Kiểm tra giữa kỳ",
            status="published",
            mode="paper",
            file_key="submissions/p1.pdf",
            score=8.25,
            submitted_at=base + timedelta(days=2),
            published_at=base + timedelta(days=2, hours=1),
            teacher_comment=secret_comment,
            result={"questions": []},
        )
        _, sub1_null_score = self._create_assignment_and_submission(
            student_id=self.student1,
            kind="practice",
            title="Bài công bố không điểm",
            status="published",
            mode="online",
            score=None,
            submitted_at=base + timedelta(days=3),
            published_at=base + timedelta(days=3, hours=1),
            result={"questions": []},
        )
        self._create_assignment_and_submission(
            student_id=self.student1,
            kind="practice",
            title=secret_unpub_title,
            status="graded",
            mode="online",
            score=9.0,
            submitted_at=base + timedelta(days=4),
            result={"questions": []},
        )
        _, sub2_pub = self._create_assignment_and_submission(
            student_id=self.student2,
            kind="practice",
            title=secret_other_title,
            status="published",
            mode="online",
            score=9.5,
            submitted_at=base + timedelta(days=1),
            published_at=base + timedelta(days=1, hours=1),
            result={"questions": []},
        )

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.ability_proposals
                  (profile_id, submission_id, status, changes, summary)
                VALUES (%s, %s, 'pending', %s::jsonb, %s)
                """,
                (
                    profile1,
                    sub1_new,
                    Jsonb([{"dimension_code": dim_codes[0], "reason": secret_prop_reason}]),
                    secret_prop_summary,
                ),
            )
            conn.commit()

        # Phân quyền: chưa đăng nhập 401, giáo viên/admin 403, tài khoản không gắn student_id 404
        self.assertEqual(self.client.get("/api/student/progress").status_code, 401)
        with signed_in(self.app, role="teacher", user_id=self.teacher_id):
            self.assertEqual(self.client.get("/api/student/progress").status_code, 403)
        with signed_in(self.app, role="admin", user_id=self.admin_id):
            self.assertEqual(self.client.get("/api/student/progress").status_code, 403)
        unlinked = auth.User(
            id=uuid4(), username="hs.unlinked", full_name="HS Lỗi",
            role="student", student_id=None, must_change_password=False,
        )
        self.app.dependency_overrides[auth.authenticated_user] = lambda: unlinked
        try:
            self.assertEqual(self.client.get("/api/student/progress").status_code, 404)
        finally:
            self.app.dependency_overrides.pop(auth.authenticated_user, None)

        # Học sinh 1: đúng tập khóa mọi tầng, không lộ bí mật, đúng thứ tự cũ -> mới
        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            resp = self.client.get("/api/student/progress")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")
        body = resp.json()

        self.assertEqual(set(body.keys()), {"dimensions", "ability", "results"})
        self.assertEqual(
            body["dimensions"],
            [{"code": d["code"], "name": d["name_vi"]} for d in dims],
        )
        for dim in body["dimensions"]:
            self.assertEqual(set(dim.keys()), {"code", "name"})

        self.assertEqual(len(body["ability"]), 2)
        for point in body["ability"]:
            self.assertEqual(set(point.keys()), {"created_at", "scores"})
            self.assertTrue(set(point["scores"].keys()).issubset(set(dim_codes)))
            for val in point["scores"].values():
                self.assertIsInstance(val, (int, float))
                self.assertNotIsInstance(val, bool)
        self.assertEqual(body["ability"][0]["scores"], {dim_codes[0]: 5.0, dim_codes[1]: 5.0})
        self.assertEqual(body["ability"][1]["scores"], {dim_codes[0]: 6.5, dim_codes[1]: 5.0})

        self.assertEqual(len(body["results"]), 2)
        for item in body["results"]:
            self.assertEqual(set(item.keys()), {"submission_id", "title", "kind", "published_at", "score"})
        self.assertEqual(
            [(r["submission_id"], r["title"], r["kind"], r["score"]) for r in body["results"]],
            [
                (str(sub1_old), "Bài luyện 1", "practice", 7.5),
                (str(sub1_new), "Kiểm tra giữa kỳ", "exam", 8.25),
            ],
        )

        for forbidden in (
            secret_note, secret_teacher, secret_prop_summary, secret_prop_reason,
            secret_unpub_title, secret_other_title, secret_comment,
            "can_ho_tro", "kha", "total_score", "differentiation_band",
            "plain_text_profile", "source", "changed_by", "proposal", "rogue_dim",
        ):
            self.assertNotIn(forbidden, resp.text)

        # Gỡ công bố sub1_new -> biến mất khỏi results ngay
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE public.submissions SET status = 'graded', published_at = NULL WHERE id = %s",
                (sub1_new,),
            )
            conn.commit()
        with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
            after_unpub = self.client.get("/api/student/progress").json()
        self.assertEqual([r["submission_id"] for r in after_unpub["results"]], [str(sub1_old)])

        # Học sinh 2 chỉ thấy dữ liệu của chính mình
        with signed_in(self.app, role="student", user_id=self.student2_user, student_id=self.student2):
            body2 = self.client.get("/api/student/progress").json()
        self.assertEqual(len(body2["ability"]), 1)
        self.assertEqual(body2["ability"][0]["scores"], {dim_codes[0]: 8.0})
        self.assertEqual([r["submission_id"] for r in body2["results"]], [str(sub2_pub)])

    def test_student_progress_no_profile_latest_profile_and_limits(self):
        base = datetime(2026, 6, 10, 8, 0, tzinfo=timezone.utc)
        # Chưa có hồ sơ -> dimensions=[], ability=[], vẫn 200 kèm kết quả bài đã công bố
        _, sub_np = self._create_assignment_and_submission(
            student_id=self.student2,
            kind="practice",
            title="Bài khi chưa có hồ sơ",
            status="published",
            mode="online",
            score=8.0,
            submitted_at=base,
            published_at=base + timedelta(minutes=1),
            result={"questions": []},
        )
        with signed_in(self.app, role="student", user_id=self.student2_user, student_id=self.student2):
            r_np = self.client.get("/api/student/progress")
        self.assertEqual(r_np.status_code, 200, r_np.text)
        body_np = r_np.json()
        self.assertEqual(body_np["dimensions"], [])
        self.assertEqual(body_np["ability"], [])
        self.assertEqual([r["submission_id"] for r in body_np["results"]], [str(sub_np)])

        # Nhiều hồ sơ -> chọn hồ sơ mới nhất (cùng quy tắc với require_submission), giới hạn 200 ability và 100 results
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            active_tree_id = cur.fetchone()["id"]
            cur.execute(
                "SELECT code FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                (active_tree_id,),
            )
            dim0 = cur.fetchone()["code"]

            cur.execute(
                """
                INSERT INTO public.ability_trees (tree_code, name_vi, is_active)
                VALUES ('old_tree_progress_test', 'Cây cũ', false)
                RETURNING id
                """
            )
            old_tree_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.ability_dimensions (ability_tree_id, code, name_vi, description_vi, display_order)
                VALUES (%s, 'old_dim_code', 'Thành tố cũ', 'Mô tả', 1)
                """,
                (old_tree_id,),
            )
            cur.execute(
                """
                INSERT INTO public.student_profiles (student_id, ability_tree_id, created_at)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (self.student1, old_tree_id, base - timedelta(days=10)),
            )
            old_profile = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.ability_score_history (profile_id, scores, source, created_at)
                VALUES (%s, %s::jsonb, 'initial', %s)
                """,
                (old_profile, Jsonb({"old_dim_code": 3.0}), base - timedelta(days=10)),
            )

            cur.execute(
                """
                INSERT INTO public.student_profiles (student_id, ability_tree_id, created_at)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (self.student1, active_tree_id, base),
            )
            new_profile = cur.fetchone()["id"]

            for i in range(1, 206):
                cur.execute(
                    """
                    INSERT INTO public.ability_score_history (profile_id, scores, source, created_at)
                    VALUES (%s, %s::jsonb, 'teacher', %s)
                    """,
                    (new_profile, Jsonb({dim0: i}), base + timedelta(minutes=i)),
                )

            for i in range(1, 106):
                cur.execute(
                    """
                    INSERT INTO public.assignments (classroom_id, created_by, kind, title, paper)
                    VALUES (%s, %s, 'practice', %s, %s::jsonb)
                    RETURNING id
                    """,
                    (self.classroom_id, self.teacher_id, f"Bài {i}", Jsonb(_sample_paper_with_secrets())),
                )
                asg_i = cur.fetchone()["id"]
                ts_i = base + timedelta(minutes=i)
                cur.execute(
                    """
                    INSERT INTO public.submissions
                      (assignment_id, student_id, status, mode, submitted_at, published_at, result, score)
                    VALUES (%s, %s, 'published', 'online', %s, %s, %s::jsonb, %s)
                    """,
                    (asg_i, self.student1, ts_i, ts_i, Jsonb({"questions": []}), 5.0),
                )
            conn.commit()

        try:
            with signed_in(self.app, role="student", user_id=self.student1_user, student_id=self.student1):
                r_lim = self.client.get("/api/student/progress")
            self.assertEqual(r_lim.status_code, 200, r_lim.text)
            body_lim = r_lim.json()
            self.assertNotIn("old_dim_code", r_lim.text)
            self.assertEqual(len(body_lim["ability"]), 200)
            self.assertEqual([p["scores"][dim0] for p in body_lim["ability"]], list(range(6, 206)))
            self.assertEqual(len(body_lim["results"]), 100)
            self.assertEqual([r["title"] for r in body_lim["results"]], [f"Bài {i}" for i in range(6, 106)])
        finally:
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM public.student_profiles WHERE ability_tree_id = %s", (old_tree_id,))
                cur.execute("DELETE FROM public.ability_trees WHERE id = %s", (old_tree_id,))
                conn.commit()

"""Đọc trước đề kiểm tra và giáo viên xác nhận câu hỏi máy đọc."""

import asyncio
import copy
import time
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
import httpx
from psycopg.types.json import Jsonb

from app import auth, grading_worker as worker
from app.agents.assessment_baseline import AnswerReaderError
from app.main import create_app
from app.routers import assignments
from tests.auth_helpers import signed_in
from tests.submission_fixtures import SubmissionTestCase

PARSED = [
    {"id": "q1", "label": "Câu 1", "question_type": "multiple_choice", "text": "2 + 2 = ?",
     "options": [{"label": "A", "text": "3"}, {"label": "B", "text": "4"}], "diagram_description": "", "reference_answer": "B."},
    {"id": "q2", "label": "Câu 2", "question_type": "written", "text": "Tính chu vi hình vuông.", "options": [],
     "diagram_description": "Cạnh 4 cm", "reference_answer": None},
]
RESULT = {"questions": [{"exercise_id": key, "number": number, "correctness": "correct", "completion": "complete", "errors": [],
                         "feedback": "", "graded_by": "ai", "read_answer": "x"} for number, key in enumerate(("q1", "q2"), 1)]}


class ExamQuestionTestCase(SubmissionTestCase):
    def add_exam(self, parsed=None, **values) -> UUID:
        row = {"classroom_id": self.classroom, "created_by": self.teacher, "kind": "exam", "title": "Kiểm tra",
               "exam_key": "assignments/e/exam.pdf", "parsed_questions": Jsonb(parsed) if parsed else None, **values}
        with self.connect() as conn:
            return conn.execute(f"INSERT INTO public.assignments ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) "
                                "RETURNING id", tuple(row.values())).fetchone()["id"]

    def exam(self, assignment) -> dict:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM public.assignments WHERE id = %s", (assignment,)).fetchone()


class ReviewExamQuestionsTests(ExamQuestionTestCase):
    patched_modules = (auth, assignments)

    def setUp(self):
        super().setUp()
        self.app = create_app()
        self.client = TestClient(self.app)
        waker = patch.object(assignments.grading_worker, "wake")
        self.wake = waker.start()
        self.addCleanup(waker.stop)

    def call(self, method, path, body=None, *, status=200):
        with signed_in(self.app, role="teacher", user_id=self.teacher):
            response = self.client.request(method, f"/api/assignments/{path}", json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def work(self, assignment, status, **values):
        done = {"result": RESULT, "score": 10} if status in ("graded", "published") else {}
        return self.add(status, assignment=assignment, mode="paper", file_key="submissions/a.pdf", **done, **values)

    def test_states_in_detail_and_list(self):
        states = {self.add_exam(): "reading", self.add_exam(questions_error="Hỏng"): "error",
                  self.add_exam(PARSED): "needs_review", self.add_assignment(): None}
        listed = {item["id"]: item["questions_state"] for item in self.call("GET", "")["items"]}
        for assignment, state in states.items():
            detail = self.call("GET", str(assignment))
            self.assertEqual((detail["questions_state"], listed[str(assignment)]), (state, state))
        reviewed = next(a for a, state in states.items() if state == "needs_review")
        questions = self.call("GET", str(reviewed))["exam_questions"]
        # Hình vẽ tách khỏi nội dung, đáp án trắc nghiệm đưa về đúng một chữ cái.
        self.assertEqual((questions[0]["reference_answer"], questions[1]["text"], questions[1]["diagram_description"]),
                         ("B", "Tính chu vi hình vuông.", "Cạnh 4 cm"))
        detail = self.call("PUT", f"{reviewed}/questions", {"questions": questions})
        self.assertEqual((detail["questions_state"], detail["exam_questions"]), ("reviewed", questions))
        self.assertEqual(self.exam(reviewed)["questions_reviewed_by"], self.teacher)

    def test_confirming_or_renaming_keeps_grades(self):
        assignment = self.add_exam(PARSED)
        graded, published = self.work(assignment, "graded"), self.work(assignment, "published")
        questions = self.call("GET", str(assignment))["exam_questions"]
        questions[0]["label"] = "Bài 1"
        self.call("PUT", f"{assignment}/questions", {"questions": questions})
        self.assertEqual([self.row(s)["status"] for s in (graded, published)], ["graded", "published"])
        self.assertEqual(self.exam(assignment)["parsed_questions"][0]["label"], "Bài 1")

    def test_edit_regrades_unpublished_work_after_agreement(self):
        assignment = self.add_exam(PARSED)
        old = {status: self.work(assignment, status) for status in ("assigned", "submitted", "grading", "graded", "failed")}
        elsewhere = self.work(self.add_exam(PARSED), "graded")
        questions = self.call("GET", str(assignment))["exam_questions"]
        questions[1]["reference_answer"] = " 16 cm "
        self.assertIn("1 bài đã chấm", self.call("PUT", f"{assignment}/questions", {"questions": questions}, status=409)["detail"])
        self.assertEqual((self.row(old["graded"])["status"], self.exam(assignment)["questions_reviewed_at"]), ("graded", None))
        self.wake.assert_not_called()

        self.call("PUT", f"{assignment}/questions", {"questions": questions, "regrade": True})
        self.wake.assert_called_once_with()
        self.assertEqual(self.exam(assignment)["parsed_questions"][1]["reference_answer"], "16 cm")
        self.assertEqual(self.row(old["assigned"])["status"], "assigned")
        for status in ("submitted", "grading", "graded", "failed"):
            row = self.row(old[status])
            self.assertEqual((row["status"], row["attempts"], row["result"], row["score"]), ("submitted", 0, None, None), status)
        self.assertEqual(self.row(elsewhere)["status"], "graded")
        # Lượt chấm dở theo câu hỏi cũ không ghi đè được nữa.
        with self.connect() as conn:
            self.assertFalse(worker.finish(conn, old["grading"], 0, RESULT, None))

    def test_published_work_blocks_content_changes(self):
        assignment = self.add_exam(PARSED)
        published, graded = self.work(assignment, "published"), self.work(assignment, "graded")
        questions = self.call("GET", str(assignment))["exam_questions"][:1]
        self.assertIn("gỡ công bố", self.call("PUT", f"{assignment}/questions", {"questions": questions, "regrade": True}, status=409)["detail"])
        self.assertEqual([self.row(s)["status"] for s in (published, graded)], ["published", "graded"])
        self.assertEqual(self.exam(assignment)["parsed_questions"], PARSED)

    def test_new_questions_get_unused_ids(self):
        assignment = self.add_exam(PARSED)
        questions = self.call("GET", str(assignment))["exam_questions"]
        new = {"id": None, "label": " ", "question_type": "short_answer", "text": "5 − 1 = ?", "reference_answer": "4"}
        body = self.call("PUT", f"{assignment}/questions", {"questions": [questions[1], new, new]})
        self.assertEqual([(q["id"], q["label"]) for q in body["exam_questions"]], [("q2", "Câu 2"), ("q3", "Câu 2"), ("q4", "Câu 3")])

    def test_bad_input_changes_nothing(self):
        assignment = self.add_exam(PARSED)
        choice, written = self.call("GET", str(assignment))["exam_questions"]
        for questions, status in (
            ([], 422), ([{**written, "question_type": "essay"}], 422), ([{**written, "extra": 1}], 422), ([written] * 61, 422),
            ([{**written, "text": "  "}], 400), ([{**written, "text": "a\x00"}], 400), ([{**written, "id": "q9"}], 400),
            ([written, written], 400), ([{**written, "options": choice["options"]}], 400),
            ([{**choice, "options": choice["options"][:1]}], 400), ([{**choice, "options": choice["options"][:1] * 2}], 400),
            ([{**choice, "reference_answer": "C"}], 400), ([{**choice, "reference_answer": "bốn"}], 400),
        ):
            with self.subTest(questions=str(questions)[:90]):
                self.call("PUT", f"{assignment}/questions", {"questions": questions}, status=status)
        row = self.exam(assignment)
        self.assertEqual((row["parsed_questions"], row["questions_reviewed_at"]), (PARSED, None))
        for other in (self.add_assignment(), self.add_exam()):
            self.call("PUT", f"{other}/questions", {"questions": [written]}, status=409)

    def test_retry_only_after_a_failed_reading(self):
        failed = self.add_exam(questions_error="Hỏng")
        self.assertEqual(self.call("POST", f"{failed}/read-questions")["questions_state"], "reading")
        self.wake.assert_called_once_with()
        for other in (failed, self.add_exam(PARSED), self.add_assignment()):
            self.call("POST", f"{other}/read-questions", status=409)


class ReadExamAheadTests(ExamQuestionTestCase):
    patched_modules = (worker,)

    def run_worker(self, done, read_exam, *, files=None):
        async def main():
            stop = asyncio.Event()
            task = asyncio.create_task(worker.run_worker(stop))
            deadline = time.monotonic() + 8
            while not done():
                self.assertFalse(task.done(), "worker đã chết")
                self.assertLess(time.monotonic(), deadline, "worker không xong kịp")
                await asyncio.sleep(0.02)
            stop.set()
            await task

        async def parts(data, _name, label, **_kwargs):
            return [{"type": "text", "text": f"{label}:{data.decode()}"}]

        def load(key):
            if files is not None and key not in files:
                raise FileNotFoundError(key)
            return key.encode(), "application/pdf"

        with patch.object(worker, "read_exam", new=read_exam), patch.object(worker, "pdf_parts", new=parts), \
             patch.object(worker.storage_service, "get_object_bytes", side_effect=load), \
             patch.object(worker, "IDLE_SECONDS", 0.05), patch.object(worker, "RETRY_DELAYS", (0.01, 0.01)):
            asyncio.run(main())

    def test_reads_each_exam_once_before_anyone_submits(self):
        with_key = self.add_exam(answer_key_key="assignments/e/key.pdf")
        without_key, already_read = self.add_exam(), self.add_exam(PARSED)
        calls = []

        async def read_exam(_client, _settings, *, exam, answer_key):
            calls.append((exam[0]["text"], answer_key and answer_key[0]["text"]))
            return copy.deepcopy(PARSED)

        self.run_worker(lambda: all(self.exam(a)["parsed_questions"] for a in (with_key, without_key)), read_exam)
        exam = "Đề kiểm tra:assignments/e/exam.pdf"
        self.assertEqual(calls, [(exam, "Đáp án giáo viên:assignments/e/key.pdf"), (exam, None)])
        for assignment in (with_key, without_key, already_read):
            self.assertIsNone(self.exam(assignment)["questions_reviewed_at"])

    def test_temporary_error_is_retried_then_reported_without_details(self):
        flaky, broken = self.add_exam(), self.add_exam(exam_key="assignments/hong/exam.pdf")
        calls = {"flaky": 0, "broken": 0}

        async def read_exam(_client, _settings, *, exam, answer_key):
            name = "broken" if "hong" in exam[0]["text"] else "flaky"
            calls[name] += 1
            if name == "broken" or calls[name] == 1:
                raise AnswerReaderError("BI_MAT") if name == "broken" else httpx.ReadTimeout("BI_MAT")
            return copy.deepcopy(PARSED)

        self.run_worker(lambda: self.exam(broken)["questions_error"], read_exam)
        self.assertEqual(calls, {"flaky": 2, "broken": 3})
        self.assertEqual(self.exam(broken)["questions_error"], worker.EXAM_READ_MESSAGE)
        self.assertEqual((self.exam(flaky)["parsed_questions"], self.exam(flaky)["questions_error"]), (PARSED, None))

    def test_missing_file_is_reported_at_once(self):
        assignment = self.add_exam()

        async def read_exam(*_args, **_kwargs):
            self.fail("không được gọi AI khi thiếu tệp")

        self.run_worker(lambda: self.exam(assignment)["questions_error"], read_exam, files=[])
        self.assertEqual(self.exam(assignment)["questions_error"], worker.MISSING_EXAM_MESSAGE)

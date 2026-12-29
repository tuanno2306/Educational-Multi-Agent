from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import auth
from app.main import create_app
from app.routers import assignments
from tests.auth_helpers import signed_in
from tests.submission_fixtures import ERROR, SubmissionTestCase, graded


class GradeReviewTests(SubmissionTestCase):
    patched_modules = (auth, assignments)

    def setUp(self):
        super().setUp()
        self.app = create_app()
        self.client = TestClient(self.app)

    def call(self, method, path, body=None, *, user=None, role="teacher", status=200):
        with signed_in(self.app, role=role, user_id=user or self.teacher):
            response = self.client.request(method, f"/api/assignments/{path}", json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_detail_has_answers_results_and_suggested_score(self):
        submission = self.add("graded", result=graded(), score=9, answers={"short_answer:1": "16 dm"}, name="Bé An")
        body = self.call("GET", f"submissions/{submission}")
        self.assertEqual((body["full_name"], body["status"], body["score"], body["suggested_score"], body["classroom_name"]),
                         ("Bé An", "graded", 9.0, 7.5, "5A"))
        choice, short = body["questions"]
        self.assertEqual((choice["options"]["B"], choice["answer"], choice["student_answer"]), ("4", "B", ""))
        self.assertEqual((short["solution"], short["student_answer"], short["options"]), ("4 × 4 = 16", "16 dm", None))
        self.assertEqual(short["result"]["errors"], [ERROR])
        waiting = self.call("GET", f"submissions/{self.add()}")
        self.assertEqual((waiting["score"], waiting["suggested_score"], waiting["questions"][0]["result"]), (None, None, None))

    def test_review_rules(self):
        submission = self.add("graded", result=graded("correct", "unknown"))
        path = f"submissions/{submission}"
        # Sửa một câu: tính lại điểm, ghi người chấm, bỏ lỗi khi chuyển thành đúng.
        body = self.call("PATCH", path, {"questions": [{"exercise_id": "short_answer:1", "correctness": "incorrect"}]})
        rows = [q["result"] for q in body["questions"]]
        self.assertEqual((body["score"], rows[1]["graded_by"], rows[1]["errors"], rows[1]["feedback"]),
                         (5.0, "teacher", [ERROR], "Em xem lại đơn vị."))
        self.assertEqual(rows[0]["graded_by"], "code")
        body = self.call("PATCH", path, {"questions": [
            {"exercise_id": "short_answer:1", "correctness": "correct", "feedback": " Tốt lắm. "},
            {"exercise_id": "multiple_choice:1", "correctness": "correct"}]})
        rows = [q["result"] for q in body["questions"]]
        self.assertEqual((body["score"], rows[1]["errors"], rows[1]["feedback"]), (10.0, [], "Tốt lắm."))
        self.assertEqual(rows[0]["graded_by"], "code")  # gửi lên nhưng không đổi gì
        # Điểm nhập tay được giữ khi chỉ sửa nhận xét chung, và quay về điểm gợi ý khi gửi null.
        self.assertEqual(self.call("PATCH", path, {"score": 8.255})["score"], 8.26)
        body = self.call("PATCH", path, {"teacher_comment": "  Em cố gắng nhé. "})
        self.assertEqual((body["score"], body["teacher_comment"]), (8.26, "Em cố gắng nhé."))
        body = self.call("PATCH", path, {"score": None, "teacher_comment": ""})
        self.assertEqual((body["score"], body["teacher_comment"]), (10.0, None))
        self.assertEqual(self.call("GET", path), body)

    def test_review_rejects_bad_input_and_changes_nothing(self):
        submission = self.add("graded", result=graded(), score=7.5)
        change = {"exercise_id": "short_answer:1", "correctness": "correct"}
        for body, status in (
            ({"questions": [change, {**change, "exercise_id": "lạ"}]}, 400), ({"questions": [{**change, "feedback": "a\x00"}]}, 400),
            ({"teacher_comment": "\x00"}, 400), ({"score": 10.01}, 422), ({"score": -1}, 422), ({"score": "NaN"}, 422),
            ({"questions": [{**change, "correctness": "unknown"}]}, 422), ({"teacher_comment": "a" * 2001}, 422),
        ):
            with self.subTest(body=str(body)[:80]):
                self.call("PATCH", f"submissions/{submission}", body, status=status)
        row = self.row(submission)
        self.assertEqual((row["result"], float(row["score"])), (graded(), 7.5))

    def test_status_rules_for_every_action(self):
        allowed = {"PATCH": {"graded"}, "publish": {"graded"}, "unpublish": {"published"}, "regrade": {"graded", "failed"}}
        for status in ("assigned", "in_progress", "submitted", "grading", "graded", "failed", "published"):
            for action, ok in allowed.items():
                with self.subTest(status=status, action=action):
                    done = status in ("graded", "published")
                    path = f"submissions/{self.add(status, result=graded() if done else None, score=7.5 if done else None)}"
                    expected = 200 if status in ok else 409
                    if action == "PATCH":
                        self.call("PATCH", path, {"score": 5}, status=expected)
                    else:
                        self.call("POST", f"{path}/{action}", status=expected)

    def test_publish_needs_decided_questions_and_a_score(self):
        unknown = self.add("graded", result=graded("correct", "unknown"), score=5)
        no_score = self.add("graded", result=graded())
        ready = self.add("graded", result=graded(), score=7.5)
        self.assertEqual(self.call("POST", f"submissions/{unknown}/publish", status=409)["detail"], assignments.UNKNOWN_RESULT)
        self.assertEqual(self.call("POST", f"submissions/{no_score}/publish", status=409)["detail"], assignments.MISSING_SCORE)
        body = self.call("POST", f"submissions/{ready}/publish")
        self.assertEqual(body["status"], "published")
        self.assertIsNotNone(body["published_at"])
        body = self.call("POST", f"submissions/{ready}/unpublish")
        self.assertEqual((body["status"], body["published_at"], body["score"]), ("graded", None, 7.5))

    def test_publish_all_skips_with_reasons(self):
        assignment = self.add_assignment()
        add = lambda name, *args, **kw: self.add(*args, assignment=assignment, name=name, **kw)
        ready = [add("A", "graded", result=graded(), score=7), add("B", "graded", result=graded(), score=8)]
        unknown = add("C", "graded", result=graded("correct", "unknown"))
        add("D", "failed"), add("E", "submitted"), add("F", "assigned")
        old = add("G", "published", result=graded(), score=9)
        published_at = self.row(old)["published_at"]
        elsewhere = self.add("graded", result=graded(), score=7)
        body = self.call("POST", f"{assignment}/publish")
        self.assertEqual(body["published"], 2)
        self.assertEqual([(s["full_name"], s["reason"]) for s in body["skipped"]], [
            ("C", assignments.UNKNOWN_RESULT), ("D", "Chấm bị lỗi. Hãy mở bài để chấm lại."), ("E", "Đang chờ chấm.")])
        self.assertEqual([self.row(s)["status"] for s in (*ready, unknown, elsewhere)], ["published", "published", "graded", "graded"])
        self.assertEqual(self.row(old)["published_at"], published_at)
        self.assertEqual(self.call("POST", f"{assignment}/publish")["published"], 0)

    def test_regrade_clears_the_old_result_and_wakes_the_worker(self):
        submission = self.add("failed", attempts=3, error="Lỗi cũ", teacher_comment="Giữ lại")
        with patch.object(assignments.grading_worker, "wake") as wake:
            body = self.call("POST", f"submissions/{submission}/regrade")
            wake.assert_called_once_with()
            self.call("POST", f"submissions/{submission}/regrade", status=409)
            wake.assert_called_once_with()
        row = self.row(submission)
        self.assertEqual((body["status"], row["status"], row["attempts"], row["error"], row["result"], row["teacher_comment"]),
                         ("submitted", "submitted", 0, None, None, "Giữ lại"))

    def test_other_teachers_and_students_are_kept_out(self):
        assignment = self.add_assignment()
        submission = self.add("graded", assignment=assignment, result=graded(), score=7.5)
        path = f"submissions/{submission}"
        requests = [("GET", path, None), ("PATCH", path, {"score": 1}), ("POST", f"{path}/publish", None),
                    ("POST", f"{path}/unpublish", None), ("POST", f"{path}/regrade", None), ("POST", f"{assignment}/publish", None)]
        for method, url, body in requests:
            with self.subTest(method=method, url=url.rsplit("/")[-1]):
                self.call(method, url, body, user=self.other_teacher, status=404)
                self.call(method, url, body, user=uuid4(), role="student", status=403)
        self.assertEqual((self.row(submission)["status"], float(self.row(submission)["score"])), ("graded", 7.5))
        self.call("GET", path, user=uuid4(), role="admin")
        self.call("GET", f"submissions/{uuid4()}", status=404)

    def _add_exam_assignment(self, *, parsed_questions=None, answer_key_key=None):
        with self.connect() as conn:
            return conn.execute(
                """
                INSERT INTO public.assignments
                  (classroom_id, created_by, kind, title, exam_key, answer_key_key, parsed_questions)
                VALUES (%s, %s, 'exam', 'Đề kiểm tra', 'assignments/de.pdf', %s, %s)
                RETURNING id
                """,
                (
                    self.classroom,
                    self.teacher,
                    answer_key_key,
                    Jsonb(parsed_questions) if parsed_questions is not None else None,
                ),
            ).fetchone()["id"]

    def confirm_questions(self, assignment, **body):
        questions = self.call("GET", str(assignment))["exam_questions"]
        return self.call("PUT", f"{assignment}/questions", {"questions": questions, **body})

    def test_first_teacher_edit_keeps_the_machine_result(self):
        submission = self.add("graded", result=graded("correct", "incorrect"), score=5)
        for correctness, feedback in (("correct", "Tốt."), ("partially_correct", "Xem lại đơn vị.")):
            body = self.call("PATCH", f"submissions/{submission}", {
                "questions": [{"exercise_id": "short_answer:1", "correctness": correctness, "feedback": feedback}]})
        untouched, edited = [q["result"] for q in body["questions"]]
        self.assertNotIn("machine", untouched)
        self.assertEqual((edited["correctness"], edited["graded_by"]), ("partially_correct", "teacher"))
        self.assertEqual(edited["machine"], {
            "correctness": "incorrect", "feedback": "Em xem lại đơn vị.", "errors": [ERROR], "graded_by": "ai"})

    def test_exam_review_lifecycle_labels_patch_publish_unpublish_regrade_and_access(self):
        parsed = [
            {
                "id": "q1",
                "label": "Câu 1 (Phần I)",
                "question_type": "multiple_choice",
                "text": "2 + 2 = ?",
                "options": [{"label": "A", "text": "3"}, {"label": "B", "text": "4"}],
                "diagram_description": "",
                "reference_answer": "B",
            },
            {
                "id": "q2",
                "label": "Bài 1a",
                "question_type": "written",
                "text": "Tính chu vi hình vuông.",
                "options": [],
                "diagram_description": "Cạnh 4 cm",
                "reference_answer": None,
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
                    "correctness": "unknown",
                    "completion": "unknown",
                    "errors": [],
                    "feedback": "",
                    "graded_by": "code",
                    "read_answer": "Chu vi = 16 cm",
                },
            ]
        }
        exam_asg = self._add_exam_assignment(parsed_questions=parsed, answer_key_key=None)
        sub = self.add(
            "graded",
            assignment=exam_asg,
            mode="paper",
            file_key="submissions/exam-1.pdf",
            result=exam_result,
            score=None,
            name="Bé Minh",
        )
        path = f"submissions/{sub}"

        # Giáo viên lớp khác 404 trên mọi thao tác với bài exam.
        for method, url, payload in (
            ("GET", path, None),
            ("PATCH", path, {"score": 8}),
            ("POST", f"{path}/publish", None),
            ("POST", f"{path}/unpublish", None),
            ("POST", f"{path}/regrade", None),
        ):
            self.call(method, url, payload, user=self.other_teacher, status=404)

        body = self.call("GET", path)
        self.assertEqual((body["kind"], body["has_file"], body["has_answer_key"]), ("exam", True, False))
        self.assertNotIn("answer_key_key", body)
        self.assertNotIn("file_key", body)
        q1, q2 = body["questions"]
        self.assertEqual((q1["label"], q1["answer"], q1["solution"], q1["student_answer"], q1["options"]),
                         ("Câu 1 (Phần I)", "B", "", "B", {"A": "3", "B": "4"}))
        self.assertEqual((q2["label"], q2["answer"], q2["solution"], q2["student_answer"], q2["options"]),
                         ("Bài 1a", "", "", "Chu vi = 16 cm", None))
        self.assertIn("Mô tả hình: Cạnh 4 cm", q2["question"])

        # Đề luyện vẫn có nhãn mặc định "Câu 1", "Câu 2".
        practice_body = self.call("GET", f"submissions/{self.add('graded', result=graded(), score=7.5)}")
        self.assertEqual([q["label"] for q in practice_body["questions"]], ["Câu 1", "Câu 2"])

        # Bài exam có tệp đáp án -> has_answer_key = True, không lộ answer_key_key.
        keyed_asg = self._add_exam_assignment(parsed_questions=parsed, answer_key_key="assignments/k/answer-key.pdf")
        keyed_sub = self.add("graded", assignment=keyed_asg, mode="paper", file_key="submissions/k.pdf", result=exam_result)
        keyed_body = self.call("GET", f"submissions/{keyed_sub}")
        self.assertTrue(keyed_body["has_answer_key"])
        self.assertNotIn("answer-key.pdf", str(keyed_body))

        # Sửa kết quả câu unknown -> giữ read_answer, tính lại điểm.
        patched = self.call("PATCH", path, {
            "questions": [{"exercise_id": "q2", "correctness": "partially_correct", "feedback": "Đúng phép tính $4 \\times 4$."}],
            "teacher_comment": "Cố gắng nhé.",
        })
        self.assertEqual((patched["score"], patched["teacher_comment"]), (7.5, "Cố gắng nhé."))
        self.assertEqual(patched["questions"][1]["student_answer"], "Chu vi = 16 cm")
        self.assertEqual(patched["questions"][1]["result"]["read_answer"], "Chu vi = 16 cm")

        # Chưa xác nhận câu hỏi máy đọc từ đề thì chưa công bố được, kể cả công bố cả lớp.
        for url in (f"{path}/publish", f"{exam_asg}/publish"):
            self.assertEqual(self.call("POST", url, status=409)["detail"], assignments.UNREVIEWED_EXAM)
        self.assertEqual(self.row(sub)["status"], "graded")
        self.confirm_questions(exam_asg)

        # Công bố, gỡ công bố, rồi chấm lại.
        pub = self.call("POST", f"{path}/publish")
        self.assertEqual(pub["status"], "published")
        unpub = self.call("POST", f"{path}/unpublish")
        self.assertEqual((unpub["status"], unpub["published_at"]), ("graded", None))
        with patch.object(assignments.grading_worker, "wake") as wake:
            regraded = self.call("POST", f"{path}/regrade")
            wake.assert_called_once_with()
        self.assertEqual((regraded["status"], regraded["score"]), ("submitted", None))

    def test_exam_with_null_parsed_questions_and_publish_all_skips_unknown(self):
        unparsed_exam = self._add_exam_assignment(parsed_questions=None)
        waiting = self.add("submitted", assignment=unparsed_exam, mode="paper", file_key="submissions/wait.pdf")
        body = self.call("GET", f"submissions/{waiting}")
        self.assertEqual((body["kind"], body["questions"], body["score"], body["suggested_score"], body["has_file"]),
                         ("exam", [], None, None, True))

        parsed = [{"id": "q1", "label": "Câu 1", "question_type": "written", "text": "Tính 2 + 2", "options": [],
                   "diagram_description": "", "reference_answer": "4"}]
        exam_asg = self._add_exam_assignment(parsed_questions=parsed)
        ready_res = {"questions": [{"exercise_id": "q1", "number": 1, "correctness": "correct", "completion": "complete",
                                    "errors": [], "feedback": "Tốt", "graded_by": "ai", "read_answer": "4"}]}
        unknown_res = {"questions": [{"exercise_id": "q1", "number": 1, "correctness": "unknown", "completion": "unknown",
                                      "errors": [], "feedback": "", "graded_by": "code", "read_answer": ""}]}
        s_ready = self.add("graded", assignment=exam_asg, mode="paper", file_key="submissions/r.pdf",
                           result=ready_res, score=10, name="An")
        s_unknown = self.add("graded", assignment=exam_asg, mode="paper", file_key="submissions/u.pdf",
                             result=unknown_res, score=None, name="Bình")
        s_wait = self.add("submitted", assignment=exam_asg, mode="paper", file_key="submissions/w.pdf", name="Chi")

        self.confirm_questions(exam_asg)
        res = self.call("POST", f"{exam_asg}/publish")
        self.assertEqual(res["published"], 1)
        self.assertEqual([(item["full_name"], item["reason"]) for item in res["skipped"]], [
            ("Bình", assignments.UNKNOWN_RESULT),
            ("Chi", "Đang chờ chấm."),
        ])
        self.assertEqual([self.row(s)["status"] for s in (s_ready, s_unknown, s_wait)],
                         ["published", "graded", "submitted"])

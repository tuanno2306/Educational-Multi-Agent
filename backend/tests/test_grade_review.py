from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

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

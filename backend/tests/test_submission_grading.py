import unittest
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from app import submission_grading
from app.agents.submission_grader import GradedAnswer
from app.submission_grading import grade_online, suggest_score


def exercise(exercise_id, answer, **extra):
    return {"exercise_id": exercise_id, "question": f"Đề {exercise_id}", "answer": answer, "solution": "Lời giải", **extra}


PAPER = {"sections": [
    {"question_type": "multiple_choice", "exercises": [
        exercise("mc:1", "B", options={"A": "1", "B": "2", "C": "3", "D": "4"}), exercise("mc:2", "A")]},
    {"question_type": "short_answer", "exercises": [exercise("sa:1", "3,5"), exercise("sa:2", "16 cm")]},
    {"question_type": "written", "exercises": [exercise("w:1", "300 m²"), exercise("w:2", "5")]},
]}
ERROR = {"error_type": "Lỗi chuyển đổi đơn vị", "description": "Sai đơn vị", "possible_cause": None,
         "evidence": "16 dm", "severity": "low"}


def ai(question_id, correctness, errors=()):
    return GradedAnswer.model_validate({"question_id": question_id, "student_result": "16", "errors": list(errors), "feedback": "Em xem lại đơn vị.",
                                        "performance": {"correctness": correctness, "completion": "complete"}})


def marks(*values):
    return {"questions": [{"correctness": value} for value in values]}


class SubmissionGradingTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_undecided_answers_reach_the_model_and_paper_order_is_kept(self):
        answers = {"w:1": "20 x 15 = 300", "sa:2": "16 dm", "sa:1": "3.50", "mc:2": "C", "mc:1": "B", "w:2": "  "}
        with patch.object(submission_grading, "grade_answers", new=AsyncMock(
                return_value=[ai("sa:2", "partially_correct", [ERROR]), ai("w:1", "unknown")])) as call:
            result = await grade_online({"answers": answers}, {"paper": PAPER, "grade_level": 5}, None, None)
        call.assert_awaited_once()
        self.assertEqual(call.await_args.kwargs["grade_level"], 5)
        self.assertEqual([item["question_id"] for item in call.await_args.kwargs["items"]], ["sa:2", "w:1"])
        self.assertEqual(call.await_args.kwargs["items"][0], {
            "question_id": "sa:2", "question_type": "short_answer", "question": "Đề sa:2",
            "reference_answer": "16 cm", "solution": "Lời giải", "student_answer": "16 dm"})
        rows = result["questions"]
        self.assertEqual([(r["exercise_id"], r["number"], r["correctness"], r["completion"], r["graded_by"]) for r in rows], [
            ("mc:1", 1, "correct", "complete", "code"), ("mc:2", 2, "incorrect", "complete", "code"),
            ("sa:1", 3, "correct", "complete", "code"), ("sa:2", 4, "partially_correct", "complete", "ai"),
            ("w:1", 5, "unknown", "complete", "ai"), ("w:2", 6, "incorrect", "not_attempted", "code")])
        self.assertEqual([r["feedback"] for r in rows[:3]], ["", "Em xem lại lời giải nhé.", ""])
        self.assertEqual(rows[5]["feedback"], "Em chưa làm câu này.")
        self.assertEqual(rows[3]["errors"], [ERROR])

    async def test_model_is_not_called_when_code_decides_everything(self):
        with patch.object(submission_grading, "grade_answers", new=AsyncMock()) as call:
            result = await grade_online({"answers": {"mc:1": "B", "sa:1": 7}}, {"paper": PAPER}, None, None)
        call.assert_not_awaited()
        self.assertEqual(suggest_score(result), Decimal("1.67"))

    def test_suggested_score(self):
        for values, expected in (
            (("correct", "correct"), "10.00"), (("incorrect",), "0.00"), (("correct", "partially_correct"), "7.50"),
            (("correct", "incorrect", "incorrect"), "3.33"), (("correct", "correct", "incorrect"), "6.67"),
            (("partially_correct", *["incorrect"] * 7), "0.63"),  # 0,625 làm tròn lên
        ):
            with self.subTest(values=values):
                self.assertEqual(suggest_score(marks(*values)), Decimal(expected))
        for result in (marks("correct", "unknown"), marks("lạ"), marks(), None, {"questions": "hỏng"}):
            self.assertIsNone(suggest_score(result))


if __name__ == "__main__":
    unittest.main()

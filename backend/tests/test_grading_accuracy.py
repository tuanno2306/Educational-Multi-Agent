import asyncio
from collections import Counter
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import grading_accuracy as accuracy, submission_grading
from app.agents.submission_grader import GradedAnswer
from app.grading_accuracy import Verdict


class GradingAccuracyTests(unittest.TestCase):
    def test_summary_counts_direction_and_leaves_unknown_apart(self):
        summary = accuracy.summarize([
            Verdict("a", "correct", "correct"), Verdict("a", "correct", "incorrect"), Verdict("b", "partially_correct", "incorrect"),
            Verdict("b", "incorrect", "partially_correct"), Verdict("b", "unknown", "correct")])
        self.assertEqual(summary["Tất cả"], {"total": 5, "match": 1, "too_lenient": 2, "too_harsh": 1, "unknown": 1})
        self.assertEqual(summary["b"], {"total": 3, "match": 0, "too_lenient": 1, "too_harsh": 1, "unknown": 1})
        self.assertEqual(list(summary)[-1], "Tất cả")
        self.assertIn("1 (20%)", accuracy.format_summary(summary))

    def test_published_work_compares_the_original_machine_result(self):
        def item(correctness, graded_by, **extra):
            return {"exercise_id": "x", "correctness": correctness, "graded_by": graded_by, **extra}
        rows = [
            {"mode": "paper", "result": {"model": "m1", "questions": [
                item("incorrect", "teacher", machine={"correctness": "correct", "graded_by": "ai"}),
                item("correct", "ai"), item("correct", "code"), item("correct", "teacher")]}},  # câu cuối: đã sửa trước khi giữ bản gốc
            {"mode": "online", "result": {"questions": [item("correct", "ai")]}},
            {"mode": "online", "result": None},
        ]
        verdicts, lost = accuracy.published_verdicts(rows)
        self.assertEqual(lost, 1)
        self.assertEqual(verdicts, [
            Verdict("bài giấy, m1", "correct", "incorrect"), Verdict("bài giấy, m1", "correct", "correct"),
            Verdict("bài giấy, code", "correct", "correct"), Verdict("bài gõ, AI, không rõ model", "correct", "correct")])

    def test_sample_cases_are_well_formed_and_cover_every_outcome(self):
        cases = accuracy.load_cases()
        self.assertEqual(len({case["id"] for case in cases}), len(cases))
        self.assertEqual({case["expected"] for case in cases}, set(accuracy.RANK))
        self.assertGreaterEqual(min(Counter(case["expected"] for case in cases).values()), 8)
        for case in cases:
            self.assertEqual(case["question_type"] == "multiple_choice", "options" in case, case["id"])
            self.assertTrue(case["student_answer"].strip() and case["note"], case["id"])
        for submission, assignment in accuracy.build_submissions(cases):
            questions = [section["exercises"][0]["question"] for section in assignment["paper"]["sections"]]
            self.assertEqual(len(set(questions)), len(questions))
            self.assertEqual(len(submission["answers"]), len(questions))

    def test_samples_go_through_the_real_grading_path(self):
        cases, sent = accuracy.load_cases(), []

        async def fake_grader(_client, _settings, *, grade_level, items):
            sent.extend(items)
            return [GradedAnswer.model_validate({
                "question_id": item["question_id"], "student_result": None, "errors": [], "feedback": "x",
                "performance": {"correctness": "correct", "completion": "complete"}}) for item in items]

        with patch.object(submission_grading, "grade_answers", new=fake_grader):
            results = asyncio.run(accuracy.grade_cases(cases, SimpleNamespace(assessment_concurrency=2), None))
        self.assertEqual(set(results), {case["id"] for case in cases})
        by_id = {case["id"]: case for case in cases}
        for key, row in results.items():  # phần chấm bằng code phải luôn đúng với bộ mẫu
            if row["graded_by"] == "code":
                self.assertEqual(row["correctness"], by_id[key]["expected"], key)
        self.assertTrue(all("expected" not in item and "note" not in item for item in sent))


if __name__ == "__main__":
    unittest.main()

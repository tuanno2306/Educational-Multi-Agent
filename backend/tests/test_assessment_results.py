import base64
import copy
import json
from pathlib import Path
import tempfile
import unittest

from app.assessment_results import save_result


class ResultStorageTests(unittest.TestCase):
    def test_question_batch_debug_extracts_images_and_preserves_original(self):
        record = {"debug": {
            "question_assessments": [{"question_id": "q1", "raw_output": "grade-output", "request": {
                "messages": [{"content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,dGVzdA=="}}]}]}}],
            "recommendation_agent": {"raw_output": "recommendation-output", "request": {
                "messages": [{"content": [{"type": "text", "text": "summary-context"}]}]}},
        }}
        original = copy.deepcopy(record)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(save_result(record, {}, "abc", 1, Path(temp)))
            grades = json.loads((folder / "question_assessments.json").read_text(encoding="utf-8"))
            self.assertEqual(grades[0]["request"]["messages"][0]["content"][0]["image_url"]["url"], "input-image-001.jpg")
            self.assertEqual((folder / "input-image-001.jpg").read_bytes(), b"test")
            self.assertEqual(json.loads((folder / "recommendation_agent.json").read_text())["raw_output"], "recommendation-output")
            self.assertNotIn("data:image/", (folder / "result.json").read_text())
        self.assertEqual(record, original)

    def test_reader_input_images_and_raw_output_saved_separately(self):
        record = {"readback": [{"student_answer": ["90,00"]}], "debug": {"answer_reader": {
            "request": {"messages": [{"content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,dGVzdA=="}}]}]},
            "raw_output": "reader-output"}}}
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(save_result(record, {}, "abc", 1, Path(temp)))
            self.assertTrue((folder / "readback.json").exists())
            self.assertEqual((folder / "reader_raw_output.txt").read_text(), "reader-output")
            self.assertIn("input-image-001.jpg", (folder / "reader_input.json").read_text())
            self.assertEqual((folder / "input-image-001.jpg").read_bytes(), b"test")

    def test_roundtrip_preserves_unicode_and_separates_images_without_mutating_ui(self):
        image = b"synthetic-image-test"
        record = {"assessment": {"student_id": "s1"}, "student_name": "Nguyễn Minh Anh", "debug": {
            "request": {"messages": [{"content": [{"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(image).decode()}}]}]},
            "readback": [{"student_answer": ["46"]}], "raw_output": "output"}}
        original = copy.deepcopy(record)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(save_result(record, {"model": "test"}, "abc-123", 1, Path(temp)))
            self.assertEqual(json.loads((folder / "result.json").read_text(encoding="utf-8"))["student_name"], "Nguyễn Minh Anh")
            self.assertEqual((folder / "input-image-001.jpg").read_bytes(), image)
            self.assertIn("input-image-001.jpg", (folder / "input.json").read_text())
            self.assertEqual((folder / "raw_output.txt").read_text(), "output")
            self.assertTrue((folder / "assessment.json").exists())
            self.assertTrue((folder / "readback.json").exists())
            with self.assertRaises(FileExistsError):
                save_result(record, {}, "abc-123", 1, Path(temp))
        self.assertEqual(record, original)

    def test_error_record_without_debug_is_saved(self):
        with tempfile.TemporaryDirectory() as temp:
            questions = [{"id": "q1", "text": "Bài 1: Tính", "diagram_description": "", "references": []}]
            record = {"error": "grading failed", "debug": None, "parsed_questions": questions,
                      "readback": [{"question_id": "q1", "student_answer": ["90,00"]}],
                      "answer_reader": {"mode": "questions_and_answers", "raw_output": "worksheet-output"}}
            folder = Path(save_result(record, {}, "def", 1, Path(temp)))
            self.assertTrue((folder / "result.json").exists())
            self.assertFalse((folder / "assessment.json").exists())
            self.assertEqual(json.loads((folder / "parsed_questions.json").read_text(encoding="utf-8")), questions)
            self.assertEqual(json.loads((folder / "readback.json").read_text(encoding="utf-8")), record["readback"])
            self.assertEqual((folder / "reader_raw_output.txt").read_text(), "worksheet-output")

    def test_plan_and_learning_profile_saved_without_debug(self):
        record = {"generation_plan": {"multiple_choice": []}, "learning_profile": {"abilities": [{"score": 2}]}}
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(save_result(record, {}, "abc", 1, Path(temp)))
            self.assertEqual(json.loads((folder / "generation_plan.json").read_text()), record["generation_plan"])
            self.assertEqual(json.loads((folder / "learning_profile.json").read_text()), record["learning_profile"])

    def test_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            save_result({}, {}, "../other", 1)


if __name__ == "__main__":
    unittest.main()

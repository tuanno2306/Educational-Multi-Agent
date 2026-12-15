import copy
import json
import unittest
from types import SimpleNamespace

import httpx

from app.agents.assessment_baseline import run_baseline, validate_assessment


def sample():
    return {"test_id": "t1", "student_id": "s1", "questions": [
        {"question_id": "q1", "performance": {"correctness": "unknown", "completion": "not_attempted"}, "errors": []}
    ], "recommendations": []}


class ContractTests(unittest.TestCase):
    def test_blank_answer_is_valid_without_invented_errors(self):
        self.assertEqual(validate_assessment(sample(), "t1", "s1", ["q1"]), sample())

    def test_rejects_id_coverage_duplicates_and_extra_fields(self):
        for mutate in (
            lambda p: p.update(student_id="other"),
            lambda p: p["questions"].clear(),
            lambda p: p["questions"].append(copy.deepcopy(p["questions"][0])),
            lambda p: p.update(score=10),
            lambda p: p["questions"][0]["errors"].append({"error_type": "knowledge_error", "description": "Sai", "possible_cause": None, "evidence": "x=1", "severity": "high"}),
            lambda p: p["questions"][0]["errors"].append({"error_type": "Thiếu hoặc sai kiến thức", "description": "Sai", "possible_cause": None, "evidence": "", "severity": "high"}),
            lambda p: p["recommendations"].append({"target_question_ids": ["q2"], "recommend_type": "scaffolding", "reason": "r", "recommendation": "r"}),
        ):
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                payload = sample()
                mutate(payload)
                validate_assessment(payload, "t1", "s1", ["q1"])


class ModelCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_call_structured_output_and_usage(self):
        requests = []
        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(sample())}}], "usage": {"total_tokens": 123}})
        settings = SimpleNamespace(nvidia_base_url="https://example.test/v1", nvidia_api_key="test", assessment_model="test")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result, usage = await run_baseline(client, settings, test_id="t1", student_id="s1", questions=[{"id": "q1"}], profile={}, teacher_feedback="Giáo viên: 5 điểm", materials=[], exam=[], answer=[])
        self.assertEqual(len(requests), 1)
        self.assertEqual(result, sample())
        self.assertEqual(usage["total_tokens"], 123)
        self.assertEqual(requests[0]["temperature"], 0)
        self.assertEqual(requests[0]["response_format"]["type"], "json_schema")
        self.assertIn("Giáo viên: 5 điểm", requests[0]["messages"][1]["content"][0]["text"])

    async def test_truncated_output_is_rejected(self):
        def handler(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": json.dumps(sample())}}]})
        settings = SimpleNamespace(nvidia_base_url="https://example.test/v1", nvidia_api_key="test", assessment_model="test")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(ValueError, "giới hạn output"):
                await run_baseline(client, settings, test_id="t1", student_id="s1", questions=[{"id": "q1"}], profile={}, teacher_feedback=None, materials=[], exam=[], answer=[])


if __name__ == "__main__":
    unittest.main()

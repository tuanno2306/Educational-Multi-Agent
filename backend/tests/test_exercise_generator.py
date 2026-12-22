import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.routers import generator


def generator_input():
    quota = {"multiple_choice": 2, "fill_blank": 1, "short_answer": 2, "written": 1}
    def slot(qid):
        return {"target_question_ids": [qid], "learning_objective": "Củng cố " + qid,
                "difficulty": "foundation", "difficulty_reason": "Theo hồ sơ năng lực", "support": "Gợi ý từng bước"}
    return {
        "grade_level": 5, "learning_profile": {"plain_text_profile": "private-learner-profile", "abilities": [{"score": 2}]},
        "practice_config": quota,
        "generation_plan": {kind: [slot(f"q{1 + i % 2}") for i in range(count)] for kind, count in quota.items()},
        "groups": [
            {"group_id": "g1", "source_question_ids": ["q1"], "query": "đề bài câu sai q1: Đổi đơn vị - recommendation: Củng cố quy đổi", "recommend_type": "knowledge_focus", "recommendation": "Củng cố quy đổi"},
            {"group_id": "g2", "source_question_ids": ["q2"], "query": "đề bài câu sai q2: Tính diện tích - recommendation: Củng cố công thức", "recommend_type": "knowledge_focus", "recommendation": "Củng cố công thức"},
            {"group_id": "g3", "source_question_ids": ["q3"], "query": "đề bài câu sai q3: Tính giá trị biểu thức", "recommend_type": None, "recommendation": ""},
        ],
    }


class GeneratorTests(unittest.TestCase):
    def post_with_model(self, body, *, fail_type=None, wrong_count=False, lookup_error=False):
        calls = []
        active = peak = 0
        async def handler(request):
            nonlocal active, peak
            self.assertEqual(request.url.path, "/v1/models/gemini-3.5-flash-lite:generateContent")
            self.assertEqual(request.headers["x-goog-api-key"], "test")
            payload = json.loads(request.content)
            calls.append(payload)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            kind = context["section_type"]
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(.02 if kind == "multiple_choice" else .005)
            finally:
                active -= 1
            exercise = {"question": "Tính diện tích hình chữ nhật dài 5 cm, rộng 2 cm.",
                        "hints": [], "answer": "10 cm²", "solution": "5 × 2 = 10 (cm²)."}
            if kind == "multiple_choice":
                exercise.update(answer="A", options={"A": "10 cm²", "B": "7 cm²", "C": "14 cm²", "D": "25 cm²"})
            if kind == "fill_blank":
                exercise["question"] = "5 × 2 = ____"
            count = context["requested_count"] - int(wrong_count)
            output = {} if kind == fail_type else {"exercises": [exercise] * count}
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(output)}]}}], "usageMetadata": {"totalTokenCount": 10}})
        model_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        settings = SimpleNamespace(gemini_api_key="test", gemini_base_url="https://example.test/v1", assessment_model="gemini-3.5-flash-lite", generator_concurrency=2)
        with patch.object(generator, "get_settings", return_value=settings), \
             patch.object(generator, "retrieve_reference_exams_batch") as lookup, \
             patch.object(generator.httpx, "AsyncClient", return_value=model_client):
            if lookup_error:
                lookup.side_effect = HTTPException(503, "Kho đề không khả dụng")
            else:
                lookup.side_effect = lambda queries, **kwargs: [[{"text": "Mẫu cho " + query}] for query in queries]
            response = TestClient(app).post("/api/generator/run", json=body)
        return response, calls, lookup, peak

    def test_batches_all_recommendations_once_and_generates_formats_concurrently(self):
        body = generator_input()
        response, calls, lookup, peak = self.post_with_model(body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(peak, 2)
        self.assertEqual(len(calls), 4)
        lookup.assert_called_once_with([group["query"] for group in body["groups"]], grade_level=5, top_k=10)
        for payload in calls:
            self.assertEqual(payload["generationConfig"]["thinkingConfig"]["thinkingLevel"], "MEDIUM")
            self.assertEqual(payload["generationConfig"]["maxOutputTokens"], 32768)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            kind = context["section_type"]
            self.assertEqual(context["learning_profile"], body["learning_profile"])
            self.assertEqual(context["paper_plan"], body["generation_plan"])
            self.assertEqual(context["section_plan"], body["generation_plan"][kind])
            ids = {qid for slot in context["section_plan"] for qid in slot["target_question_ids"]}
            expected_groups = [group for group in body["groups"] if ids.intersection(group["source_question_ids"])]
            self.assertEqual([group["query"] for group in context["reference_groups"]], [group["query"] for group in expected_groups])
            self.assertTrue(all(group["reference_excerpts"] == ["Mẫu cho " + group["query"]] for group in context["reference_groups"]))
            schema = payload["generationConfig"]["responseJsonSchema"]
            self.assertEqual(schema["required"], ["exercises"])
            self.assertNotIn("minItems", schema["properties"]["exercises"])
            self.assertNotIn("maxItems", schema["properties"]["exercises"])
        output = response.json()
        self.assertTrue(output["complete"])
        self.assertEqual(output["counts"], body["practice_config"])
        self.assertEqual([section["question_type"] for section in output["sections"]], list(body["practice_config"]))
        self.assertEqual(sum(len(section["exercises"]) for section in output["sections"]), 6)
        for section in output["sections"]:
            slots = body["generation_plan"][section["question_type"]]
            for exercise, slot in zip(section["exercises"], slots):
                self.assertEqual(exercise["source_question_ids"], slot["target_question_ids"])
                self.assertEqual(exercise["difficulty"], slot["difficulty"])

    def test_zero_quotas_skip_formats_and_same_question_can_cover_multiple_types(self):
        body = generator_input()
        for kind in ("fill_blank", "short_answer"):
            body["practice_config"][kind] = 0
            body["generation_plan"][kind] = []
        response, calls, _, peak = self.post_with_model(body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(calls), 2)
        self.assertEqual(peak, 2)
        self.assertTrue(response.json()["complete"])
        self.assertEqual([s["question_type"] for s in response.json()["sections"]], ["multiple_choice", "written"])

    def test_partial_failure_preserves_other_formats_and_marks_paper_incomplete(self):
        response, calls, _, _ = self.post_with_model(generator_input(), fail_type="fill_blank")
        self.assertEqual(response.status_code, 200)
        output = response.json()
        self.assertFalse(output["complete"])
        self.assertEqual(len(calls), 4)
        self.assertEqual(output["counts"]["fill_blank"], 0)
        self.assertEqual([section["question_type"] for section in output["sections"]], ["multiple_choice", "short_answer", "written"])
        self.assertEqual(len(output["warnings"]), 1)

    def test_wrong_output_count_never_appears_as_a_complete_paper(self):
        response, _, _, _ = self.post_with_model(generator_input(), wrong_count=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sections"], [])
        self.assertFalse(response.json()["complete"])
        self.assertEqual(len(response.json()["warnings"]), 4)

    def test_rag_failure_preserves_generation_from_original_queries(self):
        response, calls, _, _ = self.post_with_model(generator_input(), lookup_error=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(calls), 4)
        self.assertTrue(response.json()["complete"])
        self.assertEqual(len(response.json()["warnings"]), 1)
        self.assertTrue(all(section["reference_count"] == 0 for section in response.json()["sections"]))

    def test_invalid_teacher_counts_or_plan_are_rejected_before_api_calls(self):
        for invalid in ("negative", "fraction", "too_many", "mismatch", "unknown_question"):
            body = generator_input()
            if invalid == "negative": body["practice_config"]["written"] = -1
            if invalid == "fraction": body["practice_config"]["written"] = 1.5
            if invalid == "too_many": body["practice_config"]["written"] = 100
            if invalid == "mismatch": body["generation_plan"]["written"] = []
            if invalid == "unknown_question": body["generation_plan"]["written"][0]["target_question_ids"] = ["q99"]
            with self.subTest(invalid=invalid), patch.object(generator, "get_settings") as settings:
                response = TestClient(app).post("/api/generator/run", json=body)
            self.assertEqual(response.status_code, 422, response.text)
            settings.assert_not_called()

    def test_no_questions_or_all_counts_zero_skips_work(self):
        for mode in ("empty", "zero"):
            body = generator_input()
            if mode == "empty": body["groups"] = []
            else:
                body["practice_config"] = {kind: 0 for kind in body["practice_config"]}
                body["generation_plan"] = {kind: [] for kind in body["generation_plan"]}
            with patch.object(generator, "get_settings") as settings:
                response = TestClient(app).post("/api/generator/run", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            settings.assert_not_called()
            self.assertEqual(response.json()["sections"], [])


if __name__ == "__main__":
    unittest.main()

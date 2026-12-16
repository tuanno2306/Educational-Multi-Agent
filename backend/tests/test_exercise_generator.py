import json
import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.agents.exercise_generator import ExerciseGroup
from app.main import app
from app.routers import generator


def generator_input():
    return {
        "grade_level": 4,
        "groups": [
            {"group_id": "q1", "source_question_ids": ["q1"], "recommend_type": "knowledge_focus", "recommendation": "Ôn số thập phân",
             "query": "đề bài câu sai q1: Đề 1\nMô tả hình: Sơ đồ phân số - loại lỗi cần chú ý: Sai giá trị chữ số - recommendation: Ôn số thập phân"},
            {"group_id": "q3_q5", "source_question_ids": ["q3", "q5"], "recommend_type": "knowledge_focus", "recommendation": "Luyện đổi đơn vị",
             "query": "đề bài câu sai q3: Đề 3 - đề bài câu sai q5: Đề 5 - loại lỗi cần chú ý: Sai đổi đơn vị - recommendation: Luyện đổi đơn vị"},
            {"group_id": "q6_q12", "source_question_ids": ["q6", "q12"], "recommend_type": "knowledge_focus", "recommendation": "Luyện tính diện tích",
             "query": "đề bài câu sai q6: Đề 6 - đề bài câu sai q12: Đề 12 - loại lỗi cần chú ý: Sai công thức - recommendation: Luyện tính diện tích"},
            {"group_id": "q7_q9_q11", "source_question_ids": ["q7", "q9", "q11"], "recommend_type": "problem_context", "recommendation": "Luyện bài toán có lời văn",
             "query": "đề bài câu sai q7: Đề 7 - đề bài câu sai q9: Đề 9 - đề bài câu sai q11: Đề 11 - loại lỗi cần chú ý: Sai bài nhiều bước - recommendation: Luyện bài toán có lời văn"},
        ],
    }


class GeneratorTests(unittest.TestCase):
    def post_with_model(self, body, lookup_result, invalid_call=None, response_limit=None):
        calls = []

        def handle(request):
            self.assertEqual(request.url.path, "/v1beta/models/gemini-3.5-flash-lite:generateContent")
            self.assertEqual(request.headers["x-goog-api-key"], "test")
            payload = json.loads(request.content)
            calls.append(payload)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            counts = context["requested_counts"]
            if response_limit is not None:
                counts = {kind: min(count, response_limit) for kind, count in counts.items()}
            written = {
                "question": f"Bài {len(calls)}: Tính $1/3+1/6$.", "hints": ["Đưa về mẫu số 6."],
                "answer": "$1/2$", "solution": "$1/3+1/6=2/6+1/6=3/6=1/2$.",
            }
            multiple_choice = {**written, "answer": "A", "options": {"A": "1/2", "B": "1/3", "C": "1/6", "D": "1/9"}}
            output = {} if len(calls) == invalid_call else {
                "multiple_choice": [multiple_choice] * counts["multiple_choice"],
                "written": [written] * counts["written"],
            }
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(output)}]}}]})

        model_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        settings = SimpleNamespace(gemini_api_key="test", gemini_base_url="https://example.test/v1beta", gemini_model="gemini-3.5-flash-lite")
        with patch.object(generator, "get_settings", return_value=settings), \
             patch.object(generator, "retrieve_reference_exams") as lookup, \
             patch.object(generator.httpx, "AsyncClient", return_value=model_client):
            if isinstance(lookup_result, Exception):
                lookup.side_effect = lookup_result
            else:
                lookup.return_value = lookup_result
            response = TestClient(app).post("/api/generator/run", json=body)
        return response, calls, lookup

    def test_one_rag_and_one_model_call_per_recommendation(self):
        body = generator_input()
        response, calls, lookup = self.post_with_model(body, [{"text": "Mẫu trong kho đề"}])
        self.assertEqual(response.status_code, 200, response.text)
        queries = {group["group_id"]: group["query"] for group in body["groups"]}
        self.assertEqual(lookup.call_args_list, [call(query, grade_level=4, top_k=10) for query in queries.values()])
        self.assertEqual(len(calls), 4)
        schema = calls[0]["generationConfig"]["responseJsonSchema"]
        self.assertEqual(schema["required"], ["multiple_choice", "written"])
        self.assertEqual(set(schema["properties"]), {"multiple_choice", "written"})
        local_schema = ExerciseGroup.model_json_schema()
        for kind, count in (("multiple_choice", 5), ("written", 3)):
            self.assertNotIn("minItems", schema["properties"][kind])
            self.assertNotIn("maxItems", schema["properties"][kind])
            self.assertEqual(local_schema["properties"][kind]["minItems"], count)
            self.assertEqual(local_schema["properties"][kind]["maxItems"], count)
        self.assertEqual(schema["$defs"]["MultipleChoiceExercise"]["properties"]["answer"]["enum"], ["A", "B", "C", "D"])
        self.assertFalse(schema["additionalProperties"])
        for payload, expected_query in zip(calls, queries.values(), strict=True):
            config = payload["generationConfig"]
            self.assertEqual(config["maxOutputTokens"], 32768)
            self.assertEqual(config["thinkingConfig"], {"thinkingLevel": "MEDIUM"})
            self.assertEqual(config["responseMimeType"], "application/json")
            [part] = payload["contents"][0]["parts"]
            self.assertEqual(set(part), {"text"})
            context = json.loads(part["text"])
            self.assertEqual(set(context), {"grade_level", "query", "recommend_type", "reference_excerpts", "requested_counts"})
            self.assertEqual(context["grade_level"], 4)
            self.assertEqual(context["query"], expected_query)
            self.assertEqual(context["reference_excerpts"], ["Mẫu trong kho đề"])
            self.assertEqual(context["requested_counts"], {"multiple_choice": 5, "written": 3})
            self.assertEqual(config["responseJsonSchema"], schema)
        groups = response.json()["groups"]
        self.assertEqual([group["group_id"] for group in groups], list(queries))
        self.assertEqual(groups[1]["source_question_ids"], ["q3", "q5"])
        self.assertTrue(groups[1]["written"][0]["question"].startswith("Bài 2:"))
        self.assertEqual(groups[0]["reference_count"], 1)
        self.assertEqual([len(group["multiple_choice"]) for group in groups], [5, 5, 5, 5])
        self.assertEqual([len(group["written"]) for group in groups], [3, 3, 3, 3])

    def test_generator_skips_all_work_when_there_are_no_incorrect_questions(self):
        body = {"grade_level": 4, "groups": []}
        with patch.object(generator, "get_settings") as settings:
            response = TestClient(app).post("/api/generator/run", json=body)
        settings.assert_not_called()
        self.assertEqual(response.json(), {"groups": [], "warnings": []})

    def test_generator_accepts_a_group_containing_only_a_wrong_question(self):
        body = generator_input()
        original_question = "đề bài câu sai q1: Đề 1\nMô tả hình: Sơ đồ phân số"
        body["groups"] = body["groups"][1:] + [{"group_id": "q1", "source_question_ids": ["q1"], "query": original_question}]
        response, calls, lookup = self.post_with_model(body, [{"text": "Bài cùng dạng"}])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(calls), 4)
        self.assertEqual(lookup.call_count, 4)
        self.assertEqual(lookup.call_args, call(original_question, grade_level=4, top_k=10))
        context = json.loads(calls[-1]["contents"][0]["parts"][0]["text"])
        self.assertEqual(context["query"], original_question)
        self.assertIsNone(context["recommend_type"])
        result = response.json()
        self.assertEqual(result["groups"][-1]["source_question_ids"], ["q1"])
        self.assertEqual(result["groups"][-1]["recommendation"], "")
        self.assertEqual(result["warnings"], [])

    def test_generator_returns_a_warning_and_continues_if_reference_search_fails(self):
        response, calls, _ = self.post_with_model(generator_input(), HTTPException(503, "Kho đề không khả dụng"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(calls), 4)
        self.assertEqual(response.json()["groups"][0]["reference_count"], 0)
        self.assertTrue(response.json()["warnings"])

    def test_generator_keeps_other_group_quotas_when_one_call_fails(self):
        response, calls, _ = self.post_with_model(generator_input(), [], invalid_call=2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(calls), 4)
        result = response.json()
        self.assertEqual([group["group_id"] for group in result["groups"]], ["q1", "q6_q12", "q7_q9_q11"])
        self.assertIn("q3_q5", result["warnings"][0])
        self.assertEqual([len(group["multiple_choice"]) for group in result["groups"]], [5, 5, 5])
        self.assertEqual([len(group["written"]) for group in result["groups"]], [3, 3, 3])

    def test_generator_reports_a_group_with_the_wrong_exercise_count(self):
        body = generator_input()
        body["groups"] = body["groups"][:1]
        response, calls, _ = self.post_with_model(body, [], response_limit=2)
        self.assertEqual(response.status_code, 200)
        context = json.loads(calls[0]["contents"][0]["parts"][0]["text"])
        self.assertEqual(context["requested_counts"], {"multiple_choice": 5, "written": 3})
        result = response.json()
        self.assertEqual(result["groups"], [])
        self.assertTrue(any("nhóm q1" in warning and "đúng 5 câu trắc nghiệm và 3 câu tự luận" in warning for warning in result["warnings"]))

    def test_recommendations_with_the_same_question_ids_get_separate_calls(self):
        body = generator_input()
        body["groups"].append({**body["groups"][0], "group_id": "q1_r2", "recommendation": "Luyện nhận biết hàng phần nghìn",
                               "query": "đề bài câu sai q1: Đề 1 - recommendation: Luyện nhận biết hàng phần nghìn"})
        response, calls, lookup = self.post_with_model(body, [])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(lookup.call_count, 5)
        self.assertEqual(len(calls), 5)
        last_group = response.json()["groups"][-1]
        self.assertEqual(last_group["group_id"], "q1_r2")
        self.assertEqual(last_group["source_question_ids"], ["q1"])

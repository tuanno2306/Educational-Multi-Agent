import json
import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.routers import generator


def assessment_input():
    incorrect = {1, 3, 5, 6, 7, 9, 11, 12}
    return {
        "grade_level": 4,
        "parsed_questions": [
            {"id": f"q{i}", "text": f"Đề {i}", "diagram_description": "Sơ đồ phân số" if i == 1 else ""}
            for i in range(1, 13)
        ],
        "questions": [
            {"question_id": f"q{i}", "performance": {"correctness": "incorrect" if i in incorrect else "partially_correct", "completion": "complete"}}
            for i in range(1, 13)
        ],
        "recommendations": [
            {"target_question_ids": ["q1"], "recommend_type": "knowledge_focus", "reason": "Sai giá trị chữ số", "recommendation": "Ôn số thập phân"},
            {"target_question_ids": ["q3", "q5", "q10"], "recommend_type": "knowledge_focus", "reason": "Sai đổi đơn vị", "recommendation": "Luyện đổi đơn vị"},
            {"target_question_ids": ["q6", "q12"], "recommend_type": "knowledge_focus", "reason": "Sai công thức", "recommendation": "Luyện tính diện tích"},
            {"target_question_ids": ["q7", "q9", "q11"], "recommend_type": "problem_context", "reason": "Sai bài nhiều bước", "recommendation": "Luyện bài toán có lời văn"},
        ],
    }


class GeneratorTests(unittest.TestCase):
    def post_with_model(self, body, lookup_result, invalid_call=None, response_limit=None):
        calls = []

        def handle(request):
            payload = json.loads(request.content)
            calls.append(payload)
            context = json.loads(payload["messages"][1]["content"][0]["text"])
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
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}]})

        model_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        settings = SimpleNamespace(nvidia_api_key="test", nvidia_base_url="https://example.test/v1", assessment_model="assessment-model")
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
        response, calls, lookup = self.post_with_model(assessment_input(), [{"text": "Mẫu trong kho đề"}])
        self.assertEqual(response.status_code, 200, response.text)
        queries = {
            "q1": "đề bài câu sai q1: Đề 1\nMô tả hình: Sơ đồ phân số - loại lỗi cần chú ý: Sai giá trị chữ số - recommendation: Ôn số thập phân",
            "q3_q5": "đề bài câu sai q3: Đề 3 - đề bài câu sai q5: Đề 5 - loại lỗi cần chú ý: Sai đổi đơn vị - recommendation: Luyện đổi đơn vị",
            "q6_q12": "đề bài câu sai q6: Đề 6 - đề bài câu sai q12: Đề 12 - loại lỗi cần chú ý: Sai công thức - recommendation: Luyện tính diện tích",
            "q7_q9_q11": "đề bài câu sai q7: Đề 7 - đề bài câu sai q9: Đề 9 - đề bài câu sai q11: Đề 11 - loại lỗi cần chú ý: Sai bài nhiều bước - recommendation: Luyện bài toán có lời văn",
        }
        self.assertEqual(lookup.call_args_list, [call(query, grade_level=4, top_k=10) for query in queries.values()])
        self.assertEqual(len(calls), 4)
        schema = calls[0]["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["required"], ["multiple_choice", "written"])
        self.assertEqual(set(schema["properties"]), {"multiple_choice", "written"})
        for kind, count in (("multiple_choice", 5), ("written", 3)):
            self.assertEqual(schema["properties"][kind]["minItems"], count)
            self.assertEqual(schema["properties"][kind]["maxItems"], count)
        self.assertEqual(schema["$defs"]["MultipleChoiceExercise"]["properties"]["answer"]["enum"], ["A", "B", "C", "D"])
        self.assertFalse(schema["additionalProperties"])
        for payload, expected_query in zip(calls, queries.values(), strict=True):
            self.assertEqual(payload["model"], "assessment-model")
            self.assertEqual(payload["max_tokens"], 32768)
            self.assertTrue(payload["chat_template_kwargs"]["enable_thinking"])
            context = json.loads(payload["messages"][1]["content"][0]["text"])
            self.assertEqual(context["grade_level"], 4)
            self.assertEqual(context["query"], expected_query)
            self.assertEqual(context["reference_excerpts"], ["Mẫu trong kho đề"])
            self.assertEqual(context["requested_counts"], {"multiple_choice": 5, "written": 3})
            self.assertEqual(payload["response_format"]["json_schema"]["schema"], schema)
        groups = response.json()["groups"]
        self.assertEqual([group["group_id"] for group in groups], list(queries))
        self.assertEqual(groups[1]["source_question_ids"], ["q3", "q5"])
        self.assertTrue(groups[1]["written"][0]["question"].startswith("Bài 2:"))
        self.assertEqual(groups[0]["reference_count"], 1)
        self.assertEqual([len(group["multiple_choice"]) for group in groups], [5, 5, 5, 5])
        self.assertEqual([len(group["written"]) for group in groups], [3, 3, 3, 3])

    def test_generator_skips_all_work_when_there_are_no_incorrect_questions(self):
        body = assessment_input()
        for item in body["questions"]:
            item["performance"]["correctness"] = "partially_correct"
        with patch.object(generator, "get_settings") as settings:
            response = TestClient(app).post("/api/generator/run", json=body)
        settings.assert_not_called()
        self.assertEqual(response.json(), {"groups": [], "warnings": []})

    def test_incorrect_question_without_recommendation_gets_its_own_group(self):
        body = assessment_input()
        body["recommendations"] = body["recommendations"][1:]
        response, calls, lookup = self.post_with_model(body, [{"text": "Bài cùng dạng"}])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(calls), 4)
        self.assertEqual(lookup.call_count, 4)
        original_question = "đề bài câu sai q1: Đề 1\nMô tả hình: Sơ đồ phân số"
        self.assertEqual(lookup.call_args, call(original_question, grade_level=4, top_k=10))
        context = json.loads(calls[-1]["messages"][1]["content"][0]["text"])
        self.assertEqual(context["query"], original_question)
        self.assertIsNone(context["recommend_type"])
        result = response.json()
        self.assertEqual(result["groups"][-1]["source_question_ids"], ["q1"])
        self.assertEqual(result["groups"][-1]["recommendation"], "")
        self.assertEqual(result["warnings"], [])

    def test_generator_returns_a_warning_and_continues_if_reference_search_fails(self):
        response, calls, _ = self.post_with_model(assessment_input(), HTTPException(503, "Kho đề không khả dụng"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(calls), 4)
        self.assertEqual(response.json()["groups"][0]["reference_count"], 0)
        self.assertTrue(response.json()["warnings"])

    def test_generator_keeps_other_group_quotas_when_one_call_fails(self):
        response, calls, _ = self.post_with_model(assessment_input(), [], invalid_call=2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(calls), 4)
        result = response.json()
        self.assertEqual([group["group_id"] for group in result["groups"]], ["q1", "q6_q12", "q7_q9_q11"])
        self.assertIn("q3_q5", result["warnings"][0])
        self.assertEqual([len(group["multiple_choice"]) for group in result["groups"]], [5, 5, 5])
        self.assertEqual([len(group["written"]) for group in result["groups"]], [3, 3, 3])

    def test_generator_reports_a_group_with_the_wrong_exercise_count(self):
        body = assessment_input()
        body["recommendations"] = body["recommendations"][:1]
        for item in body["questions"][1:]:
            item["performance"]["correctness"] = "partially_correct"
        response, calls, _ = self.post_with_model(body, [], response_limit=2)
        self.assertEqual(response.status_code, 200)
        context = json.loads(calls[0]["messages"][1]["content"][0]["text"])
        self.assertEqual(context["requested_counts"], {"multiple_choice": 5, "written": 3})
        result = response.json()
        self.assertEqual(result["groups"], [])
        self.assertTrue(any("nhóm q1" in warning and "đúng 5 câu trắc nghiệm và 3 câu tự luận" in warning for warning in result["warnings"]))

    def test_recommendations_with_the_same_question_ids_get_separate_calls(self):
        body = assessment_input()
        body["recommendations"].append({**body["recommendations"][0], "recommendation": "Luyện nhận biết hàng phần nghìn"})
        response, calls, lookup = self.post_with_model(body, [])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(lookup.call_count, 5)
        self.assertEqual(len(calls), 5)
        last_group = response.json()["groups"][-1]
        self.assertEqual(last_group["group_id"], "q1_r2")
        self.assertEqual(last_group["source_question_ids"], ["q1"])

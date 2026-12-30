import asyncio
import copy
import json
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app import practice_reviews
from app.agents import gemini
from app.assessment_results import INCORRECT_QUESTION_MATERIALS_FILE, load_incorrect_question_materials, save_result
from app.routers import generator, practice_review
from tests.auth_helpers import signed_in


def generator_input():
    quota = {"multiple_choice": 2, "fill_blank": 1, "short_answer": 2, "written": 1}
    def slot(qid):
        return {"target_question_ids": [qid], "learning_objective": "Củng cố " + qid,
                "difficulty": "foundation", "difficulty_reason": "Theo hồ sơ năng lực", "support": "Gợi ý từng bước"}
    return {
        "student_profile_id": "00000000-0000-0000-0000-000000000001",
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
    def test_revised_evaluation_reuses_other_formats_and_supports_another_revision(self):
        from app.agents import exercise_evaluator as evaluator
        from app.agents.practice import GenerationPlan

        plan_data = generator_input()["generation_plan"]
        plan_data["fill_blank"] = []
        plan_data["short_answer"] = []
        plan = GenerationPlan.model_validate(plan_data)
        sections = [
            {"question_type": "multiple_choice", "exercises": [
                {"exercise_id": "multiple_choice:1", "source_question_ids": ["q1"], "question": "Bản đầu 1", "options": {}},
                {"exercise_id": "multiple_choice:2", "source_question_ids": ["q2"], "question": "Bản đầu 2", "options": {}},
            ]},
            {"question_type": "written", "exercises": [
                {"exercise_id": "written:1", "source_question_ids": ["q1"], "question": "Tự luận"},
            ]},
        ]
        materials = {"nodes_by_id": {"node-a": "Học liệu"}, "node_ids_by_question": {"q1": ["node-a"]}}

        async def reply(_client, _settings, _instruction, context, _schema):
            return evaluator.EvaluationSection.model_validate({"exercises": [
                {"exercise_id": exercise["exercise_id"], "checks": {
                    name: {"status": "pass", "observation": None, "suggestion": None}
                    for name in evaluator.ExerciseChecks.model_fields
                }} for exercise in context["exercises"]
            ]})

        async def run():
            settings = SimpleNamespace(assessment_model="test", generator_concurrency=10)
            inputs = dict(plan=plan, learning_profile={}, materials=materials)
            with patch.object(evaluator, "_structured_reply", side_effect=reply) as call:
                first = await evaluator.evaluate_paper(None, settings, version_id="v1", sections=sections, **inputs)
                self.assertEqual(call.await_count, 2)
                previous = {"paper": {"sections": copy.deepcopy(sections)}, "evaluation": first.model_dump()}
                sections[0]["exercises"][1]["question"] = "Đã sửa câu 2"
                call.reset_mock()
                second = await evaluator.evaluate_paper(
                    None, settings, version_id="v2", sections=sections, previous_version=previous,
                    revision_targets=["multiple_choice:2"], **inputs,
                )
                self.assertEqual(call.await_count, 1)
                context = call.await_args.args[3]
                self.assertEqual([e["exercise_id"] for e in context["exercises"]], ["multiple_choice:2"])
                self.assertEqual(context["section_plan"], [plan.multiple_choice[1].model_dump()])
                self.assertEqual(len(second.exercises), 3)
                self.assertEqual(second.exercises[0], first.exercises[0])
                self.assertEqual(second.exercises[2], first.exercises[2])
                self.assertEqual(second.paper_structure.status, "pass")
                previous = {"paper": {"sections": copy.deepcopy(sections)}, "evaluation": second.model_dump()}
                sections[1]["exercises"][0]["question"] = "Tự luận đã sửa"
                call.reset_mock()
                third = await evaluator.evaluate_paper(
                    None, settings, version_id="v3", sections=sections, previous_version=previous,
                    revision_targets=["written:1"], **inputs,
                )
                self.assertEqual(call.await_count, 1)
                self.assertEqual(call.await_args.args[3]["question_type"], "written")
                self.assertEqual(third.exercises[:2], second.exercises[:2])
                self.assertEqual(len(third.exercises), 3)
                self.assertEqual(third.version_id, "v3")

        asyncio.run(run())

    def test_evaluation_clears_unused_citations_and_preserves_scope_evidence(self):
        from app.agents.exercise_evaluator import EvaluationSection, EvaluationOutputError, _validate_section

        checks = {name: {"status": "pass", "observation": None, "suggestion": None,
                         "evidence_node_ids": ["node-a"]} for name in (
            "math_correctness", "question_clarity", "knowledge_scope", "learner_fit", "plan_alignment",
        )}
        result = EvaluationSection.model_validate({
            "exercises": [{"exercise_id": "written:1", "checks": checks}],
        })
        exercises = [{"exercise_id": "written:1", "source_question_ids": ["q1"]}]
        materials = {"nodes_by_id": {"node-a": "Học liệu"}, "node_ids_by_question": {"q1": ["node-a"]}}
        reviewed = _validate_section(result, exercises, materials)
        for name, check in reviewed[0].checks:
            self.assertEqual(check.evidence_node_ids, ["node-a"] if name == "knowledge_scope" else [])
        reviewed[0].checks.knowledge_scope.evidence_node_ids = ["foreign"]
        with self.assertRaises(EvaluationOutputError):
            _validate_section(result, exercises, materials)

    def setUp(self):
        # Không gọi Gemini thật nên không chờ hạn mức 70 giây; bộ giới hạn được kiểm tra ở test_gemini.py.
        limiter = patch.object(gemini, "_reserve_request", new_callable=AsyncMock)
        limiter.start()
        self.addCleanup(limiter.stop)

    def test_review_replaces_only_confirmed_exercises_and_keeps_old_version_on_failure(self):
        body = generator_input()
        body.update(assessment_run_id="abc", student_profile_id="student-a")
        body["practice_config"] = dict.fromkeys(body["practice_config"], 0) | {"short_answer": 7}
        plans = body["generation_plan"]["short_answer"]
        body["generation_plan"] = {kind: [] for kind in body["generation_plan"]}
        body["generation_plan"]["short_answer"] = [plans[index % 2] for index in range(7)]
        generation_calls = []
        evaluation_calls = []
        bad_report = "foreign_node"
        fail_revision = True
        single_instruction = "Câu 5 chỉ gợi ý cách làm, đừng ghi phép tính."
        confirmed_instruction = "Câu 3 và câu 7 chỉ gợi ý cách làm, đừng ghi phép tính."

        async def handler(request):
            payload = json.loads(request.content)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            title = payload["generationConfig"]["responseJsonSchema"]["title"]
            if title == "EvaluationSection":
                evaluation_calls.append(context)
                checks = {key: {"status": "pass", "observation": None, "suggestion": None} for key in (
                    "math_correctness", "question_clarity", "knowledge_scope", "learner_fit", "plan_alignment",
                )}
                output = {"exercises": [
                    {"exercise_id": exercise["exercise_id"], "checks": {
                        **checks, "knowledge_scope": {
                            **checks["knowledge_scope"],
                            "evidence_node_ids": (["node-a"] if exercise["source_question_ids"] == ["q1"] else []),
                        },
                    }} for exercise in context["exercises"]
                ]}
                if bad_report == "foreign_node":
                    output["exercises"][0]["checks"]["knowledge_scope"]["evidence_node_ids"] = ["foreign"]
                elif bad_report == "duplicate":
                    output["exercises"][1]["exercise_id"] = output["exercises"][0]["exercise_id"]
                elif bad_report == "missing":
                    output["exercises"].pop()
            elif title == "RevisionScope":
                teacher_instruction = context["teacher_instruction"]
                if teacher_instruction == "Sửa lại cho hợp hơn":
                    output = {"targets": [], "clarification": "Bạn muốn sửa câu nào?"}
                else:
                    indices = {single_instruction: (4,), confirmed_instruction: (2, 6)}[teacher_instruction]
                    output = {
                        "targets": [{"exercise_id": context["exercises"][index]["exercise_id"]} for index in indices],
                        "clarification": None,
                    }
            else:
                generation_calls.append(context)
                revised = "revision" in context
                count = context["requested_count"] - int(revised and fail_revision)
                output = {"exercises": [{"question": f"{'Bản sửa' if revised else 'Bản đầu'} {i}",
                                         "hints": [], "answer": "10", "solution": "5 × 2 = 10"}
                                        for i in range(count)]}
            return httpx.Response(200, json={"candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(output)}]}},
            ]})

        model_client = httpx.AsyncClient
        settings = SimpleNamespace(gemini_api_key="test", gemini_base_url="https://example.test",
                                   assessment_model="test-model", generator_concurrency=2)
        materials = {"nodes_by_id": {"node-a": "Tính diện tích"}, "node_ids_by_question": {"q1": ["node-a"]}}
        review_store = {}

        def fake_save_review(item):
            review_store[UUID(str(item["review_id"])).hex] = copy.deepcopy(item)

        def fake_load_review(review_id):
            key = review_id.hex if isinstance(review_id, UUID) else UUID(str(review_id)).hex
            if key not in review_store:
                raise FileNotFoundError(key)
            return copy.deepcopy(review_store[key])

        with patch.object(practice_reviews, "save_review", side_effect=fake_save_review), \
             patch.object(practice_reviews, "load_review", side_effect=fake_load_review), \
             patch.object(practice_review, "_check_review_access"), \
             patch.object(generator, "load_incorrect_question_materials", return_value=materials) as load_materials, \
             patch.object(practice_review, "get_settings", return_value=settings), \
             patch.object(generator, "get_settings", return_value=settings), \
             patch.object(generator, "retrieve_reference_exams_batch", side_effect=lambda queries, **_: [[] for _ in queries]), \
             patch.object(generator, "ensure_profile_access"), \
             patch.object(gemini, "_reserve_request"), \
             patch.object(httpx, "AsyncClient", side_effect=lambda **_: model_client(transport=httpx.MockTransport(handler))), \
             signed_in(app):
            client = TestClient(app)
            response = client.post("/api/practice-reviews", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            review = response.json()["review"]
            original = review["versions"][0]
            base = f"/api/practice-reviews/{review['review_id']}"
            version = f"{base}/versions/{original['version_id']}"
            self.assertEqual(client.post(f"{version}/approve").status_code, 409)
            for bad_report in ("foreign_node", "duplicate", "missing"):
                response = client.post(f"{version}/evaluate")
                self.assertEqual(response.status_code, 502, response.text)
            bad_report = ""
            response = client.post(f"{version}/evaluate")
            self.assertEqual(response.status_code, 200, response.text)
            report = response.json()["versions"][0]["evaluation"]
            self.assertEqual(report["paper_structure"]["status"], "pass")
            self.assertEqual(report["exercises"][1]["checks"]["knowledge_scope"]["status"], "insufficient_evidence")
            ambiguous = client.post(f"{version}/proposal", json={"instruction": "Sửa lại cho hợp hơn"})
            self.assertEqual(ambiguous.status_code, 200, ambiguous.text)
            pending = ambiguous.json()["pending_proposal"]
            self.assertEqual(pending["targets"], [])
            self.assertTrue(pending["clarification"])
            self.assertEqual(client.post(f"{version}/revise", json={"proposal_id": pending["proposal_id"]}).status_code, 409)
            single_proposal = client.post(f"{version}/proposal", json={"instruction": single_instruction})
            self.assertEqual(single_proposal.status_code, 200, single_proposal.text)
            single_pending = single_proposal.json()["pending_proposal"]
            self.assertEqual(single_pending["instruction"], single_instruction)
            self.assertEqual(single_pending["targets"], [{"exercise_id": "short_answer:5"}])
            proposal = client.post(f"{version}/proposal", json={"instruction": confirmed_instruction})
            self.assertEqual(proposal.status_code, 200, proposal.text)
            self.assertEqual(len(generation_calls), 1)
            pending = proposal.json()["pending_proposal"]
            self.assertEqual(pending["instruction"], confirmed_instruction)
            self.assertEqual(pending["targets"], [{"exercise_id": "short_answer:3"}, {"exercise_id": "short_answer:7"}])

            saved_review = practice_reviews.load_review(UUID(review["review_id"]))
            saved_review["pending_proposal"]["targets"][0]["reason"] = "Diễn giải của phiên cũ"
            practice_reviews.save_review(saved_review)
            reopened = client.get(base)
            self.assertEqual(reopened.status_code, 200, reopened.text)
            self.assertEqual(reopened.json()["pending_proposal"]["instruction"], confirmed_instruction)
            confirmation = {"proposal_id": pending["proposal_id"]}
            self.assertEqual(client.post(f"{version}/revise", json=confirmation).status_code, 502)
            self.assertEqual(len(client.get(base).json()["versions"]), 1)
            fail_revision = False
            revised = client.post(f"{version}/revise", json=confirmation)
            self.assertEqual(revised.status_code, 200, revised.text)
            self.assertEqual(generation_calls[-1]["requested_count"], 2)
            self.assertEqual(generation_calls[-1]["revision"]["teacher_instruction"], confirmed_instruction)
            self.assertEqual(client.post(f"{version}/revise", json=confirmation).status_code, 409)
            updated = revised.json()["versions"][-1]
            old_items = original["paper"]["sections"][0]["exercises"]
            new_items = updated["paper"]["sections"][0]["exercises"]
            self.assertEqual([i for i, (a, b) in enumerate(zip(old_items, new_items, strict=True)) if a != b], [2, 6])
            self.assertEqual([item["exercise_id"] for item in old_items], [item["exercise_id"] for item in new_items])
            revised_path = f"{base}/versions/{updated['version_id']}"
            before_evaluation = len(evaluation_calls)
            response = client.post(f"{revised_path}/evaluate")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(evaluation_calls) - before_evaluation, 1)
            sent = evaluation_calls[-1]
            self.assertEqual([item["exercise_id"] for item in sent["exercises"]],
                             ["short_answer:3", "short_answer:7"])
            self.assertEqual(sent["section_plan"], [
                body["generation_plan"]["short_answer"][2], body["generation_plan"]["short_answer"][6],
            ])
            revised_report = response.json()["versions"][-1]["evaluation"]
            self.assertEqual(len(revised_report["exercises"]), 7)
            old_checks = {item["exercise_id"]: item["checks"] for item in report["exercises"]}
            for item in revised_report["exercises"]:
                if item["exercise_id"] not in ("short_answer:3", "short_answer:7"):
                    self.assertEqual(item["checks"], old_checks[item["exercise_id"]])
            self.assertEqual(revised_report["version_id"], updated["version_id"])
            self.assertEqual(revised_report["paper_structure"]["status"], "pass")
            approved = client.post(f"{revised_path}/approve")
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertEqual(approved.json()["approved_version_id"], updated["version_id"])
            load_materials.assert_called_once_with("abc", "student-a")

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
             patch.object(generator, "ensure_profile_access"), \
             patch.object(generator.httpx, "AsyncClient", return_value=model_client), \
             signed_in(app):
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
            self.assertEqual(payload["generationConfig"]["thinkingConfig"]["thinkingLevel"], "MINIMAL")
            self.assertEqual(payload["generationConfig"]["maxOutputTokens"], 32768)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            kind = context["section_type"]
            self.assertEqual(context["learning_profile"], body["learning_profile"])
            self.assertEqual(context["paper_plan"], body["generation_plan"])
            self.assertEqual(context["section_plan"], body["generation_plan"][kind])
            self.assertNotIn("assessment_materials", context)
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

    def test_reads_only_the_students_materials_and_sends_each_node_once_per_section(self):
        body = generator_input()
        body.update(assessment_run_id="abc", student_profile_id="student-b")
        materials = {
            "node_ids_by_question": {"q1": ["a"], "q2": ["a", "b"], "q3": ["c"]},
            "nodes_by_id": {"a": "Đoạn chung", "b": "Đoạn riêng của q2", "c": "Đoạn của q3"},
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_result({}, {"profile_id": "student-a"}, "abc", 1, root,
                        incorrect_question_materials={"node_ids_by_question": {}, "nodes_by_id": {}})
            save_result({}, {"profile_id": "student-b"}, "abc", 2, root, incorrect_question_materials=materials)
            with patch.object(generator, "load_incorrect_question_materials",
                              wraps=partial(load_incorrect_question_materials, root=root)) as load:
                response, calls, _, _ = self.post_with_model(body)
            load.assert_called_once_with("abc", "student-b")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["warnings"], [])
        self.assertEqual(len(calls), 4)
        for payload in calls:
            self.assertIn("Chỉ dùng assessment_materials để xác định phạm vi kiến thức của các câu nguồn.",
                          payload["systemInstruction"]["parts"][0]["text"])
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            selected = context["assessment_materials"]
            if context["section_type"] in ("multiple_choice", "short_answer"):
                self.assertEqual(selected["node_ids_by_question"], {"q1": ["a"], "q2": ["a", "b"]})
                self.assertEqual(selected["nodes_by_id"], {"a": "Đoạn chung", "b": "Đoạn riêng của q2"})
            else:
                self.assertEqual(selected["node_ids_by_question"], {"q1": ["a"]})
                self.assertEqual(selected["nodes_by_id"], {"a": "Đoạn chung"})

    def test_empty_missing_or_invalid_materials_still_allow_generation(self):
        body = generator_input()
        body.update(assessment_run_id="abc", student_profile_id="student-a")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = Path(save_result({}, {"profile_id": "student-a"}, "abc", 1, root))
            materials_path = folder / INCORRECT_QUESTION_MATERIALS_FILE
            empty_materials = {"node_ids_by_question": {}, "nodes_by_id": {}}
            for content, expected_warnings in ((None, 1), ("{", 1), (json.dumps(empty_materials), 0)):
                with self.subTest(content=content):
                    if content is not None:
                        materials_path.write_text(content, encoding="utf-8")
                    with patch.object(generator, "load_incorrect_question_materials",
                                      wraps=partial(load_incorrect_question_materials, root=root)):
                        response, calls, lookup, _ = self.post_with_model(body)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertTrue(response.json()["complete"])
                    self.assertEqual(len(response.json()["warnings"]), expected_warnings)
                    lookup.assert_called_once()
                    for payload in calls:
                        context = json.loads(payload["contents"][0]["parts"][0]["text"])
                        self.assertNotIn("assessment_materials", context)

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
            with self.subTest(invalid=invalid), patch.object(generator, "get_settings") as settings, patch.object(generator, "ensure_profile_access"), signed_in(app):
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
            with patch.object(generator, "get_settings") as settings, patch.object(generator, "ensure_profile_access"), signed_in(app):
                response = TestClient(app).post("/api/generator/run", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            settings.assert_not_called()
            self.assertEqual(response.json()["sections"], [])


if __name__ == "__main__":
    unittest.main()

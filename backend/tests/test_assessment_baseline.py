import copy
import json
import unittest
from types import SimpleNamespace
import httpx
from app.agents.assessment_baseline import ANSWER_READER_MAX_TOKENS, ASSESSMENT_MAX_TOKENS, AssessmentOutputError, answer_plan, run_baseline, validate_assessment, validate_readback


def sample():
    return {"test_id": "t1", "student_id": "s1", "questions": [{"question_id": "q1", "performance": {"correctness": "unknown", "completion": "not_attempted"}, "errors": []}], "recommendations": []}


def written(part=""):
    return {"question_id": "q1", "part_id": part, "part_label": part or "Bài 1", "question_type": "written_solution", "question_text": "Đặt tính", "options": [], "selection_mark": None, "student_selection": None,
            "student_answer": ["3,75", "× 2,4", "1500", "7500", "90,00"], "answer_completion": "complete", "reading_status": "readable"}


class ContractTests(unittest.TestCase):
    def test_assessment_ids_and_references(self):
        self.assertEqual(validate_assessment(sample(), "t1", "s1", ["q1"]), sample())
        for change in (lambda p: p.update(student_id="other"), lambda p: p["questions"].clear(), lambda p: p["questions"].append(copy.deepcopy(p["questions"][0])), lambda p: p.update(score=10)):
            with self.assertRaises(ValueError):
                payload = sample(); change(payload)
                validate_assessment(payload, "t1", "s1", ["q1"])

    def test_recommendation_part_references_collapse_to_the_verified_parent(self):
        payload = sample()
        payload["recommendations"] = [{
            "target_question_ids": ["q1a", "q1b"], "recommend_type": "knowledge_focus",
            "reason": "Hai ý chưa đạt", "recommendation": "Ôn tập phép chia",
        }]
        readback = validate_readback(
            {"readback": [written("a"), written("b")]},
            answer_plan([{"id": "q1", "text": "Bài 1: a) chia b) thử lại"}]),
        )
        result = validate_assessment(payload, "t1", "s1", ["q1"], readback=readback)
        self.assertEqual(result["recommendations"][0]["target_question_ids"], ["q1"])
        payload["recommendations"][0]["target_question_ids"] = ["q1c"]
        with self.assertRaisesRegex(AssessmentOutputError, "mã câu hoặc ý"):
            validate_assessment(payload, "t1", "s1", ["q1"], readback=readback)

    def test_plan_requires_all_subparts(self):
        plan = answer_plan([{"id": "q1", "text": "Bài 1: a) cộng b) trừ c) nhân d) chia"}])
        self.assertEqual(plan[0]["expected_part_ids"], ["a", "b", "c", "d"])
        with self.assertRaises(ValueError):
            validate_readback({"readback": [written("d")]}, plan)
        self.assertEqual(len(validate_readback({"readback": [written(x) for x in "abcd"]}, plan)), 4)

    def test_written_transcript_is_preserved_without_a_separate_final_answer(self):
        plan = answer_plan([{"id": "q1", "text": "Bài 1"}])
        item = {**written(), "student_answer": ["48 × 0,5 = 24 (kg)"]}
        self.assertEqual(validate_readback({"readback": [item]}, plan), [item])

    def test_multiple_choice_keeps_the_copied_option_as_recorded(self):
        plan = answer_plan([{"id": "q1", "text": "Câu 1: Chọn đáp án"}])
        item = {
            **written(), "question_type": "multiple_choice", "options": ["A. 2", "B. 4"],
            "selection_mark": "khoanh", "student_selection": "B. 4",
            "student_answer": ["Khoanh B. 4"],
        }
        self.assertEqual(validate_readback({"readback": [item]}, plan), [item])


class ModelCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_reader_precedes_grader_and_owns_readback(self):
        for invalid in (False, True):
            with self.subTest(invalid=invalid):
                calls = []
                def handler(request):
                    payload = json.loads(request.content); calls.append(payload)
                    output = {"readback": [written(part="b" if invalid else "")]} if len(calls) == 1 else sample()
                    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}], "usage": {"total_tokens": 10}})
                settings = SimpleNamespace(nvidia_base_url="https://example.test/v1", nvidia_api_key="secret-test-key", assessment_model="test")
                debug, sink = {}, {}
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    parsed_question = {"id": "q1", "text": "Bài 1: Quan sát hình và đặt tính", "diagram_description": "Hai cột phép tính", "references": []}
                    args = dict(test_id="t1", student_id="s1", questions=[parsed_question], profile={"teacher": "private-profile"}, teacher_feedback="5 điểm", materials=[], exam=[], answer=[{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}], debug=debug, readback_sink=sink)
                    if invalid:
                        with self.assertRaises(ValueError):
                            await run_baseline(client, settings, **args)
                        self.assertEqual(len(calls), 1)
                        self.assertIn("raw_output", sink["answer_reader"])
                        continue
                    result, usage = await run_baseline(client, settings, **args)
                self.assertEqual(len(calls), 2)
                self.assertTrue(all(call["chat_template_kwargs"]["enable_thinking"] for call in calls))
                self.assertEqual(calls[0]["max_tokens"], ANSWER_READER_MAX_TOKENS)
                self.assertEqual(calls[1]["max_tokens"], ASSESSMENT_MAX_TOKENS)
                self.assertEqual(result, sample())
                self.assertNotIn("private-profile", json.dumps(calls[0]))
                reader_content = calls[0]["messages"][1]["content"]
                self.assertEqual([p["type"] for p in reader_content], ["text", "image_url"])
                self.assertEqual(json.loads(reader_content[0]["text"]), [{
                    "question_id": "q1", "text": parsed_question["text"],
                    "diagram_description": "Hai cột phép tính", "references": [], "expected_part_ids": [""],
                }])
                schema = calls[0]["response_format"]["json_schema"]["schema"]
                self.assertNotIn("final_answer", schema["$defs"]["ReadbackItem"]["properties"])
                content = calls[1]["messages"][1]["content"]
                self.assertEqual([p["type"] for p in content], ["text"])
                self.assertEqual(json.loads(content[0]["text"])["student_readback"], [written()])
                self.assertEqual(sink["readback"], [written()])
                self.assertEqual(debug["readback"], [written()])
                self.assertNotIn("secret-test-key", json.dumps(debug))
                self.assertEqual(usage["answer_reader"]["total_tokens"], 10)

    async def test_truncated_grading_preserves_successful_readback_and_reports_stage(self):
        calls = []
        def handler(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop" if len(calls) == 1 else "length", "message": {
                "content": json.dumps({"readback": [written()]}) if len(calls) == 1 else ""}}], "usage": {"completion_tokens": 8192}})
        settings = SimpleNamespace(nvidia_base_url="https://example.test/v1", nvidia_api_key="test", assessment_model="test")
        debug, sink = {}, {}
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(AssessmentOutputError, "Agent chấm"):
                await run_baseline(client, settings, test_id="t1", student_id="s1", questions=[{"id": "q1", "text": "Bài 1"}], profile={}, teacher_feedback=None, materials=[], exam=[], answer=[], debug=debug, readback_sink=sink)
        self.assertEqual(sink["readback"], [written()])
        self.assertEqual(debug["finish_reason"], "length")
        self.assertEqual(debug["assessment_usage"]["completion_tokens"], 8192)


if __name__ == "__main__":
    unittest.main()

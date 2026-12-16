import copy
import json
import unittest
from types import SimpleNamespace
import httpx
from app.agents.assessment_baseline import ANSWER_READER_MAX_TOKENS, ASSESSMENT_MAX_TOKENS, AnswerReaderError, AssessmentOutputError, WorksheetOutput, answer_plan, read_answers, run_baseline, validate_assessment, validate_readback, validate_worksheet


def sample():
    return {"test_id": "t1", "student_id": "s1", "questions": [{"question_id": "q1", "performance": {"correctness": "unknown", "completion": "not_attempted"}, "errors": []}], "recommendations": []}


def written(part=""):
    return {"question_id": "q1", "part_id": part, "part_label": part or "Bài 1", "question_type": "written_solution", "question_text": "Đặt tính", "options": [], "selection_mark": None, "student_selection": None,
            "student_answer": ["3,75", "× 2,4", "1500", "7500", "90,00"], "answer_completion": "complete", "reading_status": "readable"}


def worksheet():
    return {"questions": [{"id": "q1", "text": "Bài 1: Quan sát hình và đặt tính", "diagram_description": "Hai cột phép tính", "references": []}], "readback": [written()]}


class ContractTests(unittest.TestCase):
    def test_assessment_ids_and_references(self):
        self.assertEqual(validate_assessment(sample(), "t1", "s1", ["q1"]), sample())
        for change in (lambda p: p.update(student_id="other"), lambda p: p.update(score=10)):
            with self.assertRaises(ValueError):
                payload = sample(); change(payload)
                validate_assessment(payload, "t1", "s1", ["q1"])
        question = sample()["questions"][0]
        for rows in ([], [question, question], [{**question, "question_id": "q3"}]):
            with self.subTest(rows=rows):
                payload = {**sample(), "questions": rows}
                self.assertEqual(validate_assessment(payload, "t1", "s1", ["q1"]), payload)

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
        payload["recommendations"][0]["target_question_ids"] = ["q1a", "q1c"]
        result = validate_assessment(payload, "t1", "s1", ["q1"], readback=readback)
        self.assertEqual(result["recommendations"][0]["target_question_ids"], ["q1", "q1c"])

    def test_assessment_combines_complete_part_results_into_the_parent_question(self):
        payload = sample()
        error = {"error_type": "Lỗi chuyển đổi đơn vị", "description": "Sai hệ số đổi.",
                 "possible_cause": None, "evidence": "1 ha = 100 m²", "severity": "medium"}
        payload["questions"] = [
            {"question_id": "q1a", "performance": {"correctness": "correct", "completion": "complete"}, "errors": []},
            {"question_id": "q1b", "performance": {"correctness": "incorrect", "completion": "complete"}, "errors": [error]},
            {"question_id": "q1c", "performance": {"correctness": "unknown", "completion": "not_attempted"}, "errors": []},
            {**sample()["questions"][0], "question_id": "q2"},
        ]
        readback = [written("a"), written("b"), written("c"), {**written(), "question_id": "q2"}]
        result = validate_assessment(payload, "t1", "s1", ["q1", "q2"], readback=readback)
        self.assertEqual(result["questions"], [
            {"question_id": "q1", "performance": {"correctness": "partially_correct", "completion": "incomplete"}, "errors": [error]},
            payload["questions"][3],
        ])

        extra = {**payload["questions"][2], "question_id": "q1d"}
        with_extra = {**payload, "questions": [*payload["questions"], extra]}
        self.assertEqual(validate_assessment(with_extra, "t1", "s1", ["q1", "q2"], readback=readback)["questions"],
                         [*result["questions"], extra])
        for replacement in ([], [extra], [sample()["questions"][0]], [payload["questions"][0], payload["questions"][2]]):
            with self.subTest(replacement=replacement):
                partial = {**payload, "questions": [*payload["questions"][:2], *replacement, payload["questions"][3]]}
                self.assertEqual(validate_assessment(partial, "t1", "s1", ["q1", "q2"], readback=readback), partial)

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

    def test_worksheet_keeps_all_options_blank_answers_and_partial_work(self):
        options = ["A. 2", "B. 4", "C. 6", "D. 8"]
        payload = worksheet()
        payload["questions"][0]["text"] = "Câu 1: Chọn đáp án\n" + "\n".join(options)
        payload["readback"][0].update(question_type="multiple_choice", question_text="Chọn đáp án", options=options,
                                      selection_mark="khoanh B", student_selection="B. 4", student_answer=["B. 4"])
        payload["questions"].append({"id": "q2", "text": "Bài 2: a) Tính b) Thử lại", "diagram_description": "", "references": ["q1"]})
        payload["readback"].extend([
            {**written("a"), "question_id": "q2", "student_answer": ["3,75", "× 2,4"], "answer_completion": "incomplete"},
            {**written("b"), "question_id": "q2", "student_answer": [], "reading_status": "blank", "answer_completion": "not_attempted"},
        ])
        questions, readback = validate_worksheet(payload)
        self.assertEqual(questions, payload["questions"])
        self.assertEqual(readback, payload["readback"])
        unclear = copy.deepcopy(payload)
        unclear["readback"][0].update(selection_mark=None, student_selection=None, student_answer=[], reading_status="unclear", answer_completion="unknown")
        self.assertEqual(validate_worksheet(unclear)[1], unclear["readback"])

    def test_worksheet_rejects_invalid_ids_references_and_missing_parts(self):
        changes = (
            lambda p: p["questions"][0].update(id="q2"),
            lambda p: p["questions"].append(copy.deepcopy(p["questions"][0])),
            lambda p: p["questions"][0].update(references=["q3"]),
            lambda p: p["questions"][0].update(text="a) Tính"),
            lambda p: p["questions"][0].update(text=" "),
            lambda p: p["questions"][0].update(text="Bài 1: a) Tính b) Thử lại"),
            lambda p: p["readback"].append(copy.deepcopy(p["readback"][0])),
            lambda p: p.update(extra="invalid"),
        )
        for change in changes:
            payload = worksheet()
            change(payload)
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                validate_worksheet(payload)


class ModelCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_reader_precedes_grader_and_owns_readback(self):
        for extract, invalid in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(extract=extract, invalid=invalid):
                calls = []
                def handler(request):
                    self.assertEqual(request.url.path, "/v1beta/models/gemini-3.5-flash-lite:generateContent")
                    self.assertEqual(request.headers["x-goog-api-key"], "secret-test-key")
                    self.assertNotIn("Authorization", request.headers)
                    payload = json.loads(request.content); calls.append(payload)
                    output = {"readback": [written(part="b" if invalid else "")]} if len(calls) == 1 else sample()
                    if len(calls) == 1 and extract:
                        output["questions"] = worksheet()["questions"]
                    return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [
                        {"text": "internal reasoning", "thought": True}, {"text": json.dumps(output)},
                    ]}}], "usageMetadata": {"totalTokenCount": 10, "thoughtsTokenCount": 3}})
                settings = SimpleNamespace(gemini_base_url="https://example.test/v1beta", gemini_api_key="secret-test-key", gemini_model="gemini-3.5-flash-lite")
                debug = {}
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    parsed_question = worksheet()["questions"][0]
                    exam = [{"type": "text", "text": "original-exam"},
                            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}]
                    answer = [{"type": "text", "text": "1. 9,00"},
                              {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,BBBB"}}]
                    read_args = (client, settings, None if extract else [parsed_question])
                    if invalid:
                        with self.assertRaises(ValueError):
                            await read_answers(*read_args, exam=exam, answer=answer, debug=debug)
                        self.assertEqual(len(calls), 1)
                        self.assertIn("raw_output", debug["answer_reader"])
                        continue
                    questions, readback, reader_usage = await read_answers(*read_args, exam=exam, answer=answer, debug=debug)
                    result, usage = await run_baseline(client, settings, test_id="t1", student_id="s1", questions=questions,
                        profile={"teacher": "private-profile"}, teacher_feedback="5 điểm", materials=[],
                        exam=[{"type": "text", "text": "original-exam"}], readback=readback, debug=debug)
                self.assertEqual(len(calls), 2)
                reader_config, grade_config = [call["generationConfig"] for call in calls]
                self.assertEqual(reader_config["thinkingConfig"], {"thinkingLevel": "LOW"})
                self.assertEqual(grade_config["thinkingConfig"], {"thinkingLevel": "MEDIUM"})
                self.assertEqual(reader_config["maxOutputTokens"], ANSWER_READER_MAX_TOKENS)
                self.assertEqual(grade_config["maxOutputTokens"], ASSESSMENT_MAX_TOKENS)
                self.assertNotIn("temperature", reader_config)
                self.assertEqual(reader_config["responseMimeType"], "application/json")
                self.assertEqual(result, sample())
                self.assertNotIn("private-profile", json.dumps(calls[0]))
                reader_content = calls[0]["contents"][0]["parts"]
                self.assertEqual(reader_content[1:], [
                    {"text": "Tệp PDF đề kiểm tra:"}, {"text": "original-exam"},
                    {"inlineData": {"mimeType": "image/jpeg", "data": "AAAA"}},
                    {"text": "Tệp PDF bài làm học sinh:"}, {"text": "1. 9,00"},
                    {"inlineData": {"mimeType": "image/jpeg", "data": "BBBB"}},
                ])
                self.assertEqual(questions, [parsed_question])
                if not extract:
                    self.assertEqual(json.loads(reader_content[0]["text"]), [{
                        "question_id": "q1", "text": parsed_question["text"],
                        "diagram_description": "Hai cột phép tính", "references": [], "expected_part_ids": [""],
                    }])
                schema = reader_config["responseJsonSchema"]
                self.assertNotIn("final_answer", schema["$defs"]["ReadbackItem"]["properties"])
                if extract:
                    question_schema = schema["properties"]["questions"]
                    self.assertEqual(question_schema["items"], {"$ref": "#/$defs/ParsedQuestion"})
                    self.assertNotIn("minItems", question_schema)
                    self.assertNotIn("maxItems", question_schema)
                    self.assertEqual(WorksheetOutput.model_json_schema()["properties"]["questions"]["maxItems"], 100)
                content = calls[1]["contents"][0]["parts"]
                self.assertTrue(all(set(part) == {"text"} for part in content))
                self.assertEqual(content[-1]["text"], "original-exam")
                self.assertEqual(json.loads(content[0]["text"])["student_readback"], [written()])
                self.assertEqual(debug["readback"], [written()])
                self.assertNotIn("secret-test-key", json.dumps(debug))
                self.assertEqual(reader_usage["total_tokens"], 10)
                self.assertEqual(reader_usage["reasoning_tokens"], 3)
                self.assertEqual(usage["total_tokens"], 10)

    async def test_truncated_or_invalid_worksheet_is_not_retried(self):
        for finish, content in (("MAX_TOKENS", ""), ("STOP", "not JSON"), ("STOP", '{"readback": []}'), ("SAFETY", "")):
            calls = []
            def handler(request):
                calls.append(request)
                result = {"promptFeedback": {"blockReason": finish}} if finish == "SAFETY" else {
                    "candidates": [{"finishReason": finish, "content": {"parts": [{"text": content}]}}],
                }
                return httpx.Response(200, json=result)
            settings = SimpleNamespace(gemini_base_url="https://example.test/v1beta", gemini_api_key="test", gemini_model="test")
            debug = {}
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(AnswerReaderError):
                    await read_answers(client, settings, None, exam=[], answer=[], debug=debug)
            self.assertEqual(len(calls), 1)
            self.assertEqual(debug["answer_reader"]["raw_output"], content)
            self.assertEqual(debug["answer_reader"]["finish_reason"], finish)

    async def test_truncated_grading_preserves_successful_readback_and_reports_stage(self):
        calls = []
        def handler(request):
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP" if len(calls) == 1 else "MAX_TOKENS",
                "content": {"parts": [{"text": json.dumps(worksheet()) if len(calls) == 1 else ""}]}}],
                "usageMetadata": {"candidatesTokenCount": 8192}})
        settings = SimpleNamespace(gemini_base_url="https://example.test/v1beta", gemini_api_key="test", gemini_model="test")
        debug = {}
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            questions, readback, _ = await read_answers(client, settings, None, exam=[], answer=[], debug=debug)
            with self.assertRaisesRegex(AssessmentOutputError, "Agent chấm"):
                await run_baseline(client, settings, test_id="t1", student_id="s1", questions=questions, profile={}, teacher_feedback=None, materials=[], exam=[], readback=readback, debug=debug)
        self.assertEqual(debug["readback"], [written()])
        self.assertEqual(debug["finish_reason"], "MAX_TOKENS")
        self.assertEqual(debug["assessment_usage"]["completion_tokens"], 8192)


if __name__ == "__main__":
    unittest.main()

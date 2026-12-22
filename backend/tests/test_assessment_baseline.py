import copy
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from app.agents.practice import PracticeConfig
from app.agents.assessment_baseline import ANSWER_READER_MAX_TOKENS, ASSESSMENT_MAX_TOKENS, AnswerReaderError, AssessmentOutputError, WorksheetOutput, answer_plan, read_answers, run_baseline, validate_assessment, validate_readback, validate_worksheet


def wire_parts(parts):
    return [{"text": part["text"]} if part["type"] == "text" else {
        "inlineData": {"mimeType": "image/jpeg", "data": part["image_url"]["url"].split(",", 1)[1]}
    } for part in parts]


def sample():
    return {"test_id": "t1", "student_id": "s1", "questions": [{"question_id": "q1", "performance": {"correctness": "unknown", "completion": "not_attempted"}, "errors": []}], "recommendations": []}


def written(part=""):
    return {"question_id": "q1", "part_id": part, "part_label": part or "Bài 1", "question_type": "written_solution", "question_text": "Đặt tính", "options": [], "selection_mark": None, "student_selection": None,
            "student_answer": ["3,75", "× 2,4", "1500", "7500", "90,00"], "answer_completion": "complete", "reading_status": "readable"}


def worksheet():
    return {"questions": [{"id": "q1", "text": "Bài 1: Quan sát hình và đặt tính", "diagram_description": "Hai cột phép tính", "references": [], "source_pages": []}], "readback": [written()]}


class ModelCallTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        limiter = patch("app.agents.gemini._reserve_request", new_callable=AsyncMock)
        limiter.start()
        self.addCleanup(limiter.stop)

    async def test_split_parts_reach_independent_grading_and_summary_unchanged(self):
        from app.agents.exercise_generator import GeneratorGroupInput
        split = {"questions": [
            {"id": qid, "text": label, "diagram_description": "", "references": [], "source_pages": []}
            for qid, label in (("q11a", "a) Tính tổng"), ("q11b", "b) Đổi đơn vị"))],
            "readback": [{**written(label), "question_id": qid}
                         for qid, label in (("q11a", "a"), ("q11b", "b"))]}
        recommendation = {"target_question_ids": ["q11b"], "recommend_type": "knowledge_focus",
                          "reason": "Đổi đơn vị sai", "recommendation": "Ôn đổi đơn vị"}
        contexts = []
        def handler(request):
            payload = json.loads(request.content)
            schema = payload["generationConfig"]["responseJsonSchema"]["title"]
            if schema == "WorksheetOutput":
                return self.response(split)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            contexts.append(context)
            if schema == "QuestionResult":
                self.assertEqual(len(context["student_readback"]), 1)
                qid = context["question"]["id"]
                self.assertEqual(context["student_readback"][0]["question_id"], qid)
                return self.response({"performance": {"correctness": "incorrect" if qid == "q11b" else "correct",
                                                       "completion": "complete"}, "errors": []})
            return self.response({"recommendations": [recommendation]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            questions, readback, _ = await read_answers(client, self.settings(), None, exam=[], answer=[], debug={})
            result, _, _ = await run_baseline(client, self.settings(), test_id="t1", student_id="s1",
                questions=questions, readback=readback, profile={}, teacher_feedback=None, materials={}, exam=[])
        self.assertEqual(questions, split["questions"])
        self.assertEqual(readback, split["readback"])
        self.assertEqual([row["question_id"] for row in result["questions"]], ["q11a", "q11b"])
        self.assertEqual(contexts[-1]["assessments"], result["questions"])
        self.assertEqual(result["recommendations"], [recommendation])
        group = GeneratorGroupInput(group_id="q11b", source_question_ids=["q11b"], query="Đổi đơn vị")
        self.assertEqual(group.source_question_ids, ["q11b"])

    async def test_summary_plans_whole_paper_in_same_low_thinking_call(self):
        profile = {"grade_level": 5, "plain_text_profile": "private-learner-profile", "abilities": [{"score": 2}]}
        quota = PracticeConfig(multiple_choice=2, fill_blank=1, short_answer=1, written=0)
        slot = {"target_question_ids": ["q1"], "learning_objective": "Cộng số thập phân",
                "difficulty": "foundation", "difficulty_reason": "Cần củng cố từng bước", "support": "Gợi ý đặt tính"}
        plan = {kind: [slot] * count for kind, count in quota.model_dump().items()}
        recommendation = {"target_question_ids": ["q1"], "recommend_type": "scaffolding", "reason": "Tính sai", "recommendation": "Luyện đặt tính"}
        calls = []
        def handler(request):
            payload = json.loads(request.content)
            calls.append(payload)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            if payload["generationConfig"]["responseJsonSchema"]["title"] == "QuestionResult":
                self.assertNotIn("profile", context)
                self.assertNotIn("learning_profile", context)
                self.assertNotIn("private-learner-profile", json.dumps(payload))
                self.assertEqual(context["grade_level"], 5)
                return self.response({"performance": {"correctness": "incorrect", "completion": "complete"}, "errors": []})
            self.assertEqual(context["learning_profile"], profile)
            self.assertEqual(context["practice_config"], quota.model_dump())
            self.assertEqual(payload["generationConfig"]["thinkingConfig"]["thinkingLevel"], "LOW")
            schema = payload["generationConfig"]["responseJsonSchema"]
            schema = schema["$defs"]["GenerationPlan"]
            self.assertTrue(all("minItems" not in schema["properties"][kind] for kind in quota.model_dump()))
            return self.response({"recommendations": [recommendation], "generation_plan": plan})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result, _, actual_plan = await run_baseline(client, self.settings(), test_id="t1", student_id="s1",
                questions=worksheet()["questions"], profile=profile, teacher_feedback=None, materials={}, exam=[],
                readback=[written()], practice_config=quota)
        self.assertEqual(len(calls), 2)
        self.assertEqual(actual_plan, plan)
        self.assertEqual(result["recommendations"], [recommendation])

    async def test_invalid_plan_keeps_grades_and_valid_recommendations(self):
        recommendation = {"target_question_ids": ["q1"], "recommend_type": "scaffolding", "reason": "Tính sai", "recommendation": "Luyện đặt tính"}
        def handler(request):
            name = json.loads(request.content)["generationConfig"]["responseJsonSchema"]["title"]
            output = {"performance": {"correctness": "incorrect", "completion": "complete"}, "errors": []} if name == "QuestionResult" else {"recommendations": [recommendation], "generation_plan": {}}
            return self.response(output)
        warnings = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result, _, plan = await run_baseline(client, self.settings(), test_id="t1", student_id="s1",
                questions=worksheet()["questions"], profile={}, teacher_feedback=None, materials={}, exam=[],
                readback=[written()], practice_config=PracticeConfig(), warnings=warnings)
        self.assertEqual(result["recommendations"], [recommendation])
        self.assertEqual(len(result["questions"]), 1)
        self.assertIsNone(plan)
        self.assertEqual(len(warnings), 1)

    def settings(self, concurrency=3):
        return SimpleNamespace(gemini_base_url="https://example.test/v1", gemini_api_key="secret-test-key",
                               assessment_model="gemini-3.5-flash-lite", assessment_concurrency=concurrency)

    def response(self, output, finish="stop"):
        return httpx.Response(200, json={"candidates": [{"finishReason": {"stop": "STOP", "length": "MAX_TOKENS"}.get(finish, finish), "content": {"parts": [{"text": json.dumps(output)}]}}],
                                        "usageMetadata": {"totalTokenCount": 10}})

    async def test_reader_precedes_grades_and_recommendations(self):
        for extract in (False, True):
            calls = []
            def handler(request):
                self.assertEqual(request.url.path, "/v1/models/gemini-3.5-flash-lite:generateContent")
                self.assertEqual(request.headers["x-goog-api-key"], "secret-test-key")
                payload = json.loads(request.content)
                calls.append(payload)
                name = payload["generationConfig"]["responseJsonSchema"]["title"]
                output = {
                    "WorksheetOutput": worksheet(), "ReaderOutput": {"readback": [written()]},
                    "QuestionResult": {"performance": sample()["questions"][0]["performance"], "errors": []},
                    "RecommendationOutput": {"recommendations": []},
                }[name]
                return self.response(output)

            debug = {}
            exam = [{"type": "text", "text": "original-exam"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}]
            answer = [{"type": "text", "text": "1. 9,00"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,BBBB"}}]
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                questions, readback, reader_usage = await read_answers(
                    client, self.settings(), None if extract else worksheet()["questions"],
                    exam=exam, answer=answer, debug=debug)
                result, usage, plan = await run_baseline(client, self.settings(), test_id="t1", student_id="s1", questions=questions,
                    profile={"teacher": "private-profile"}, teacher_feedback="5", materials={"q1": []},
                    exam=exam, readback=readback, debug=debug)
            self.assertEqual(result, sample())
            self.assertEqual([call["generationConfig"]["thinkingConfig"]["thinkingLevel"] for call in calls], ["LOW", "MEDIUM", "LOW"])
            self.assertEqual([call["generationConfig"]["maxOutputTokens"] for call in calls], [ANSWER_READER_MAX_TOKENS, ASSESSMENT_MAX_TOKENS, ASSESSMENT_MAX_TOKENS])
            self.assertEqual(calls[0]["contents"][0]["parts"][1:], wire_parts([
                {"type": "text", "text": "Tệp PDF đề kiểm tra:"}, *exam,
                {"type": "text", "text": "Tệp PDF bài làm học sinh:"}, *answer]))
            self.assertNotIn("private-profile", json.dumps(calls[0]))
            self.assertNotIn("private-profile", json.dumps(calls[1]))
            self.assertEqual(json.loads(calls[2]["contents"][0]["parts"][0]["text"])["learning_profile"], {"teacher": "private-profile"})
            self.assertNotIn("secret-test-key", json.dumps(debug))
            context = json.loads(calls[1]["contents"][0]["parts"][0]["text"])
            self.assertEqual(context["student_readback"], [written()])
            self.assertEqual(calls[1]["contents"][0]["parts"][1:], wire_parts(exam))
            self.assertEqual(len(debug["question_assessments"]), 1)
            self.assertEqual(reader_usage["total_tokens"], 10)
            self.assertEqual(usage["questions"][0]["usage"]["total_tokens"], 10)
            self.assertEqual(usage["recommendations"]["total_tokens"], 10)

    async def test_reader_invalid_or_truncated_output_does_not_start_grading(self):
        for finish, content in (("length", ""), ("stop", "invalid JSON"), ("content_filter", "")):
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(200, json={"candidates": [{"finishReason": {"stop": "STOP", "length": "MAX_TOKENS"}.get(finish, finish), "content": {"parts": [{"text": content}]}}]})
            debug = {}
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(AnswerReaderError):
                    await read_answers(client, self.settings(), None, exam=[], answer=[], debug=debug)
            self.assertEqual(len(calls), 1)
            self.assertEqual(debug["answer_reader"]["raw_output"], content)

    async def test_question_concurrency_context_isolation_order_and_grouping(self):
        active = peak = completed = 0
        calls = []
        questions = [{"id": f"q{i}", "text": f"Bài {i}", "diagram_description": "", "references": [], "source_pages": [i]} for i in range(1, 6)]
        readback = [{**written(), "question_id": question["id"]} for question in questions]
        materials = {q["id"]: [{"type": "text", "text": "material-" + q["id"]}] for q in questions}
        exam = [part for i in range(1, 6) for part in (
            {"type": "text", "text": f"Đề — trang {i}:"}, {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,aW1hZ2U{i}"}})]

        async def handler(request):
            nonlocal active, peak, completed
            payload = json.loads(request.content)
            calls.append(payload)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            if payload["generationConfig"]["responseJsonSchema"]["title"] == "RecommendationOutput":
                self.assertEqual(completed, 5)
                self.assertEqual([q["question_id"] for q in context["assessments"]], [q["id"] for q in questions])
                return self.response({"recommendations": [{"target_question_ids": ["q1", "q3"], "recommend_type": "knowledge_focus",
                    "reason": "Cùng lỗi", "recommendation": "Luyện cùng dạng"}]})
            q = context["question"]
            index = int(q["id"][1:])
            self.assertEqual([r["question_id"] for r in context["student_readback"]], [q["id"]])
            self.assertEqual(payload["contents"][0]["parts"][1:], wire_parts([*materials[q["id"]], *exam[(index - 1) * 2:index * 2]]))
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(.004 * (6 - index))
            active -= 1
            completed += 1
            return self.response({"performance": {"correctness": "incorrect", "completion": "complete"}, "errors": []})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result, _, _ = await run_baseline(client, self.settings(concurrency=5), test_id="t1", student_id="s1",
                questions=questions, readback=readback, profile={}, teacher_feedback=None, materials=materials, exam=exam)
        self.assertEqual(peak, 5)
        self.assertEqual([q["question_id"] for q in result["questions"]], [q["id"] for q in questions])
        self.assertEqual(result["recommendations"][0]["target_question_ids"], ["q1", "q3"])
        self.assertEqual(len(calls), 6)

    async def test_partial_grading_and_summary_failure_preserve_completed_questions(self):
        def handler(request):
            payload = json.loads(request.content)
            if payload["generationConfig"]["responseJsonSchema"]["title"] == "RecommendationOutput":
                return self.response({}, "length")
            question = json.loads(payload["contents"][0]["parts"][0]["text"])["question"]
            if question["id"] == "q2":
                return self.response({}, "length")
            return self.response({"performance": {"correctness": "incorrect", "completion": "complete"}, "errors": []})
        warnings = []
        debug = {}
        questions = [*worksheet()["questions"], {**worksheet()["questions"][0], "id": "q2"}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result, _, _ = await run_baseline(client, self.settings(), test_id="t1", student_id="s1",
                questions=questions, readback=[written(), {**written(), "question_id": "q2"}], profile={},
                teacher_feedback=None, materials={}, exam=[], warnings=warnings, debug=debug)
        self.assertEqual([q["question_id"] for q in result["questions"]], ["q1"])
        self.assertEqual(result["recommendations"], [])
        self.assertEqual(len(warnings), 2)
        self.assertTrue(debug["question_assessments"][1]["error"])
        self.assertTrue(debug["recommendation_agent"]["error"])

    async def test_cancellation_cancels_every_active_question_request(self):
        active = 0
        entered = asyncio.Event()
        async def handler(request):
            nonlocal active
            active += 1
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                active -= 1
        questions = [{**worksheet()["questions"][0], "id": f"q{i}"} for i in range(1, 7)]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            task = asyncio.create_task(run_baseline(client, self.settings(), test_id="t1", student_id="s1",
                questions=questions, readback=[], profile={}, teacher_feedback=None, materials={}, exam=[]))
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(active, 0)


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

    def test_recommendation_part_references_are_preserved(self):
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
        self.assertEqual(result["recommendations"][0]["target_question_ids"], ["q1a", "q1b"])
        payload["recommendations"][0]["target_question_ids"] = ["q1a", "q1c"]
        result = validate_assessment(payload, "t1", "s1", ["q1"], readback=readback)
        self.assertEqual(result["recommendations"][0]["target_question_ids"], ["q1a", "q1c"])

    def test_assessment_does_not_combine_or_rewrite_split_part_results(self):
        payload = sample()
        payload["questions"] = [
            {**sample()["questions"][0], "question_id": qid}
            for qid in ("q1a", "q1b", "q1b", "q2")]
        readback = [written("a"), written("b")]
        self.assertEqual(validate_assessment(payload, "t1", "s1", ["q1", "q2"], readback=readback), payload)

    def test_readback_is_not_compared_with_regex_inferred_subparts(self):
        plan = answer_plan([{"id": "q1", "text": "Bài 1: a) cộng b) trừ c) nhân d) chia"}])
        self.assertNotIn("expected_part_ids", plan[0])
        for rows in ([], [written("d")], [written("a"), written("a")],
                     [{**written("b"), "question_id": "q9b"}]):
            with self.subTest(rows=rows):
                self.assertEqual(validate_readback({"readback": rows}, plan), rows)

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
        payload["questions"].append({"id": "q2", "text": "Bài 2: a) Tính b) Thử lại", "diagram_description": "", "references": ["q1"], "source_pages": []})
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

    def test_worksheet_keeps_split_missing_duplicate_and_out_of_order_parts(self):
        changes = (
            lambda p: p["questions"][0].update(id="q2"),
            lambda p: p["questions"].append(copy.deepcopy(p["questions"][0])),
            lambda p: p["questions"][0].update(references=["q3"]),
            lambda p: p["questions"][0].update(text="a) Tính"),
            lambda p: p["questions"][0].update(text="Bài 1: a) Tính b) Thử lại"),
            lambda p: p["readback"].append(copy.deepcopy(p["readback"][0])),
            lambda p: p["questions"][0].update(id="q11a"),
        )
        for change in changes:
            payload = worksheet()
            change(payload)
            with self.subTest(payload=payload):
                questions, readback = validate_worksheet(payload)
                self.assertEqual(questions, payload["questions"])
                self.assertEqual(readback, payload["readback"])
        with self.assertRaises(ValueError):
            validate_worksheet({**worksheet(), "extra": "invalid"})





if __name__ == "__main__":
    unittest.main()

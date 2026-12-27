import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app.agents.assessment_baseline import (
    ASSESSMENT_INSTRUCTION,
    ASSESSMENT_WITH_ANSWER_KEY_INSTRUCTION,
    AssessmentOutputError,
    grade_questions,
    recommend_and_plan,
    run_baseline,
)
from app.agents.practice import PracticeConfig


def _settings():
    return SimpleNamespace(
        gemini_base_url="https://example.test/v1beta",
        gemini_api_key="fake-key",
        assessment_model="gemini-3.5-flash-lite",
        assessment_concurrency=3,
    )


def _gemini_response(payload: dict, *, finish_reason: str = "STOP", total_tokens: int = 12) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": finish_reason,
                    "content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]},
                }
            ],
            "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 5, "totalTokenCount": total_tokens},
        },
    )


def _sample_questions() -> list[dict]:
    return [
        {"id": "q1", "text": "Bài 1: Tính 12 + 8", "diagram_description": "", "references": [], "source_pages": []},
        {"id": "q2", "text": "Bài 2: Dùng kết quả bài 1 nhân với 3", "diagram_description": "", "references": ["q1"], "source_pages": []},
    ]


def _sample_readback() -> list[dict]:
    return [
        {
            "question_id": "q1",
            "part_id": "",
            "part_label": "Bài 1",
            "question_type": "written_solution",
            "question_text": "Tính 12 + 8",
            "options": [],
            "selection_mark": None,
            "student_selection": None,
            "student_answer": ["12 + 8 = 20"],
            "answer_completion": "complete",
            "reading_status": "readable",
        },
        {
            "question_id": "q2",
            "part_id": "",
            "part_label": "Bài 2",
            "question_type": "written_solution",
            "question_text": "Dùng kết quả bài 1 nhân với 3",
            "options": [],
            "selection_mark": None,
            "student_selection": None,
            "student_answer": ["20 × 3 = 50"],
            "answer_completion": "complete",
            "reading_status": "readable",
        },
    ]


class BaselineSplitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        limiter = patch("app.agents.gemini._reserve_request", new_callable=AsyncMock)
        limiter.start()
        self.addCleanup(limiter.stop)

    async def test_grade_questions_partial_failure_keeps_completed_question(self):
        questions = _sample_questions()
        readback = _sample_readback()
        question_debug: list[dict] = []
        warnings: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            context = json.loads(payload["contents"][0]["parts"][0]["text"])
            qid = context["question"]["id"]
            if qid == "q2":
                return _gemini_response({"performance": {"correctness": "incorrect", "completion": "complete"}, "errors": []}, finish_reason="MAX_TOKENS")
            return _gemini_response({"performance": {"correctness": "correct", "completion": "complete"}, "errors": []})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            outputs = await grade_questions(
                client,
                _settings(),
                questions=questions,
                profile={"grade_level": 5},
                teacher_feedback=None,
                materials={},
                exam=[],
                readback=readback,
                question_debug=question_debug,
                warnings=warnings,
            )

        self.assertEqual([item["question_id"] for item in outputs], ["q1"])
        self.assertEqual(outputs[0]["performance"]["correctness"], "correct")
        self.assertEqual([entry["question_id"] for entry in question_debug], ["q1", "q2"])
        self.assertNotIn("error", question_debug[0])
        self.assertIn("error", question_debug[1])
        self.assertEqual(len(warnings), 1)
        self.assertIn("q2", warnings[0])

    async def test_grade_questions_all_failed_raises_and_collects_all_warnings(self):
        questions = _sample_questions()
        readback = _sample_readback()
        question_debug: list[dict] = []
        warnings: list[str] = []

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": {"message": "bad request"}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(AssessmentOutputError) as ctx:
                await grade_questions(
                    client,
                    _settings(),
                    questions=questions,
                    profile={"grade_level": 5},
                    teacher_feedback=None,
                    materials={},
                    exam=[],
                    readback=readback,
                    question_debug=question_debug,
                    warnings=warnings,
                )

        self.assertIn("chưa hoàn tất câu nào", str(ctx.exception))
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("q1" in msg for msg in warnings))
        self.assertTrue(any("q2" in msg for msg in warnings))
        self.assertEqual([entry["question_id"] for entry in question_debug], ["q1", "q2"])
        self.assertTrue(all(entry.get("error") for entry in question_debug))

    async def test_grade_questions_switches_prompt_with_use_answer_key_and_resolves_references(self):
        questions = _sample_questions()
        readback = _sample_readback()

        for use_key, expected_instruction in (
            (False, ASSESSMENT_INSTRUCTION),
            (True, ASSESSMENT_WITH_ANSWER_KEY_INSTRUCTION),
        ):
            with self.subTest(use_answer_key=use_key):
                seen_instructions: list[str] = []
                seen_refs: dict[str, list[str]] = {}

                def handler(request: httpx.Request) -> httpx.Response:
                    payload = json.loads(request.content)
                    seen_instructions.append(payload["systemInstruction"]["parts"][0]["text"])
                    context = json.loads(payload["contents"][0]["parts"][0]["text"])
                    qid = context["question"]["id"]
                    seen_refs[qid] = [ref["id"] for ref in context["referenced_questions"]]
                    return _gemini_response(
                        {"performance": {"correctness": "correct", "completion": "complete"}, "errors": []}
                    )

                q_debug: list[dict] = []
                warnings: list[str] = []
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    outputs = await grade_questions(
                        client,
                        _settings(),
                        questions=questions,
                        profile={"grade_level": 5},
                        teacher_feedback="Chú ý phép nhân",
                        materials={},
                        exam=[],
                        readback=readback,
                        question_debug=q_debug,
                        use_answer_key=use_key,
                        warnings=warnings,
                    )

                self.assertEqual(len(outputs), 2)
                self.assertEqual(warnings, [])
                self.assertEqual(seen_instructions, [expected_instruction, expected_instruction])
                self.assertEqual(seen_refs, {"q1": [], "q2": ["q1"]})

    async def test_recommend_and_plan_success_and_failure_fallback(self):
        questions = _sample_questions()
        outputs = [
            {"question_id": "q1", "performance": {"correctness": "correct", "completion": "complete"}, "errors": []},
            {"question_id": "q2", "performance": {"correctness": "incorrect", "completion": "complete"}, "errors": []},
        ]
        quota = PracticeConfig(multiple_choice=1, fill_blank=0, short_answer=1, written=0)
        slot = {
            "target_question_ids": ["q2"],
            "learning_objective": "Củng cố nhân nhẩm",
            "difficulty": "foundation",
            "difficulty_reason": "Sai phép nhân đơn giản",
            "support": "Gợi ý tách phép nhân",
        }
        expected_rec = {
            "target_question_ids": ["q2"],
            "recommend_type": "scaffolding",
            "reason": "Nhân sai 20 × 3",
            "recommendation": "Luyện nhân số tròn chục",
        }
        expected_plan = {
            "multiple_choice": [slot],
            "fill_blank": [],
            "short_answer": [slot],
            "written": [],
        }

        def ok_handler(_request: httpx.Request) -> httpx.Response:
            return _gemini_response({"recommendations": [expected_rec], "generation_plan": expected_plan})

        rec_debug: dict = {}
        warnings: list[str] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
            grouped, plan = await recommend_and_plan(
                client,
                _settings(),
                questions=questions,
                outputs=outputs,
                profile={"grade_level": 5, "plain_text_profile": "Hồ sơ học sinh"},
                teacher_feedback=None,
                practice_config=quota,
                warnings=warnings,
                debug=rec_debug,
            )

        self.assertEqual(grouped, [expected_rec])
        self.assertEqual(plan, expected_plan)
        self.assertEqual(warnings, [])
        self.assertIn("usage", rec_debug)
        self.assertNotIn("error", rec_debug)

        # Khi subagent lỗi: không ném ngoại lệ, trả ([], None) và thêm đúng cảnh báo.
        def bad_handler(_request: httpx.Request) -> httpx.Response:
            return _gemini_response({"recommendations": []}, finish_reason="MAX_TOKENS")

        fail_debug: dict = {}
        fail_warnings: list[str] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(bad_handler)) as client:
            grouped_fail, plan_fail = await recommend_and_plan(
                client,
                _settings(),
                questions=questions,
                outputs=outputs,
                profile={"grade_level": 5},
                teacher_feedback=None,
                practice_config=quota,
                warnings=fail_warnings,
                debug=fail_debug,
            )

        self.assertEqual(grouped_fail, [])
        self.assertIsNone(plan_fail)
        self.assertEqual(fail_debug.get("error"), "AssessmentOutputError")
        self.assertEqual(
            fail_warnings,
            ["Chưa hoàn tất tổng hợp đề xuất/kế hoạch bài luyện. Kết quả chấm từng câu đã được giữ lại."],
        )

    async def test_run_baseline_wires_both_stages_and_populates_debug_and_usage(self):
        questions = _sample_questions()
        readback = _sample_readback()
        rec = {
            "target_question_ids": ["q2"],
            "recommend_type": "knowledge_focus",
            "reason": "Nhân nhầm",
            "recommendation": "Ôn bảng nhân",
        }

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            title = payload["generationConfig"]["responseJsonSchema"]["title"]
            if title == "QuestionResult":
                qid = json.loads(payload["contents"][0]["parts"][0]["text"])["question"]["id"]
                corr = "correct" if qid == "q1" else "incorrect"
                return _gemini_response({"performance": {"correctness": corr, "completion": "complete"}, "errors": []})
            return _gemini_response({"recommendations": [rec]})

        debug: dict = {}
        warnings: list[str] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result, usage, plan = await run_baseline(
                client,
                _settings(),
                test_id="t-split",
                student_id="s-split",
                questions=questions,
                profile={"grade_level": 5},
                teacher_feedback=None,
                materials={},
                exam=[],
                readback=readback,
                debug=debug,
                warnings=warnings,
            )

        self.assertEqual(warnings, [])
        self.assertIsNone(plan)
        self.assertEqual([q["question_id"] for q in result["questions"]], ["q1", "q2"])
        self.assertEqual(result["recommendations"], [rec])
        self.assertEqual([item["question_id"] for item in usage["questions"]], ["q1", "q2"])
        self.assertIsNotNone(usage["recommendations"])
        self.assertEqual(len(debug["question_assessments"]), 2)
        self.assertIn("usage", debug["recommendation_agent"])
        self.assertEqual(json.loads(debug["raw_output"]), result)
        self.assertEqual(debug["assessment_usage"], usage)
        self.assertIn("assessment_latency_seconds", debug)


if __name__ == "__main__":
    unittest.main()

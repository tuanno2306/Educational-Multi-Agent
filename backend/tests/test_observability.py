import asyncio
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import httpx

from app.agents.assessment_baseline import QuestionResult
from app.agents.gemini import generate_json
from app.observability import RequestTimingMiddleware, bind_log_context, event, log_step


class ObservabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_context_is_isolated_between_parallel_questions_and_copied_to_threads(self):
        async def question(qid):
            with bind_log_context(question_id=qid):
                await asyncio.sleep(.001)
                await asyncio.to_thread(event, "thread.event", index=qid)
        from app.observability import ContextFilter
        contexts = []
        class Capture(ContextFilter):
            def filter(self, record):
                result = super().filter(record)
                contexts.append(record.context)
                return result
        import logging
        capture = Capture()
        logger = logging.getLogger("eduagent")
        logger.addFilter(capture)
        try:
            with self.assertLogs("eduagent", level="INFO"):
                with bind_log_context(run_id="run-test"):
                    await asyncio.gather(question("q1"), question("q2"))
                event("outside.event")
        finally:
            logger.removeFilter(capture)
        self.assertEqual(set(contexts[:2]), {"run_id=run-test question_id=q1", "run_id=run-test question_id=q2"})
        self.assertEqual(contexts[-1], "")

    async def test_model_logs_counts_tokens_and_time_without_prompts_answers_or_key(self):
        def handler(request):
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "private-answer"}]}}],
                "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 5, "totalTokenCount": 14, "thoughtsTokenCount": 3}})
        settings = SimpleNamespace(assessment_model="test-model", gemini_api_key="private-api-key", gemini_base_url="https://example.test")
        with self.assertLogs("eduagent", level="INFO") as logs:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                await generate_json(client, settings, instruction="private-instruction", parts=[{"type": "text", "text": "private-question"}],
                                    schema=QuestionResult, thinking_level="LOW", max_tokens=1024)
        output = "\n".join(logs.output)
        for secret in ("private-api-key", "private-instruction", "private-question", "private-answer"):
            self.assertNotIn(secret, output)
        for field in ('reasoning_tokens=3', 'total_tokens=14', 'seconds=', 'schema="QuestionResult"', 'finish_reason="stop"'):
            self.assertIn(field, output)

    async def test_step_records_cancellation_and_propagates_it(self):
        with self.assertLogs("eduagent", level="INFO") as logs:
            with self.assertRaises(asyncio.CancelledError):
                with log_step("cancel-test"):
                    raise asyncio.CancelledError()
        self.assertIn('status="cancelled"', "\n".join(logs.output))

    async def test_http_timer_covers_full_response_and_returns_correlation_header(self):
        clock = [1.0]
        messages = []
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            clock[0] = 4.0
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})
        async def send(message): messages.append(message)
        with patch("app.observability.time.monotonic", side_effect=lambda: clock[0]), self.assertLogs("eduagent", level="INFO") as logs:
            await RequestTimingMiddleware(app)({"type": "http", "method": "POST", "path": "/api/test"}, None, send)
        self.assertIn('seconds=3.0', "\n".join(logs.output))
        self.assertTrue(any(key == b"x-request-id" for key, value in messages[0]["headers"]))

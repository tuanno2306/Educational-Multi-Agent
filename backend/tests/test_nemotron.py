import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import httpx

from app.agents.assessment_baseline import QuestionResult
from app.agents.nemotron import generate_json


TEMPORARY_ERROR = "content safety screening is temporarily unavailable"


class ScreeningRetryTests(unittest.IsolatedAsyncioTestCase):
    def settings(self):
        return SimpleNamespace(assessment_model="test-model", nvidia_api_key="test-secret", nvidia_base_url="https://example.test")

    async def request(self, handler, debug):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await generate_json(client, self.settings(), instruction="Read the synthetic image", parts=[
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,dGVzdA=="}},
            ], schema=QuestionResult, thinking_level="LOW", max_tokens=2048, debug=debug)

    async def test_temporary_503_retries_same_payload_and_preserves_attempts(self):
        payloads = []
        def handler(request):
            payloads.append(json.loads(request.content))
            if len(payloads) < 3:
                return httpx.Response(503, json={"error": {"message": TEMPORARY_ERROR}})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "done"}}]})
        debug = {}
        with patch("app.agents.nemotron.asyncio.sleep", new_callable=AsyncMock) as sleep:
            reply = await self.request(handler, debug)
        self.assertEqual(reply.text, "done")
        self.assertEqual(payloads, [payloads[0]] * 3)
        self.assertEqual(sleep.await_args_list, [call(2.0), call(5.0)])
        self.assertEqual([item["status"] for item in debug["attempts"]], ["error", "error", "ok"])
        self.assertTrue(all("seconds" in item for item in debug["attempts"]))
        self.assertGreaterEqual(debug["latency_seconds"], 0)

    async def test_exhaustion_stops_after_three_calls_with_actionable_error(self):
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(503, headers={"nvcf-reqid": "provider-id"}, json={"error": {"message": TEMPORARY_ERROR}})
        debug = {}
        with patch("app.agents.nemotron.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(httpx.HTTPStatusError) as error:
                await self.request(handler, debug)
        self.assertEqual(len(calls), 3)
        self.assertEqual(error.exception.response.extensions["llm_attempts"], 3)
        self.assertEqual(debug["attempts"][-1]["provider_request_id"], "provider-id")

    async def test_content_rejections_other_errors_and_timeouts_are_not_retried(self):
        cases = [(422, "input rejected by content safety screening"),
                 (503, "input rejected by content safety screening"), (503, "unrelated outage"),
                 (400, "invalid schema"), (401, "bad key"), (429, "quota exceeded")]
        for status, message in cases:
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(status, json={"error": {"message": message}})
            with self.subTest(status=status, message=message), patch("app.agents.nemotron.asyncio.sleep", new_callable=AsyncMock) as sleep:
                with self.assertRaises(httpx.HTTPStatusError):
                    await self.request(handler, {})
            self.assertEqual(len(calls), 1)
            sleep.assert_not_awaited()
        def timeout(request):
            raise httpx.ReadTimeout("test timeout", request=request)
        with patch("app.agents.nemotron.asyncio.sleep", new_callable=AsyncMock) as sleep:
            with self.assertRaises(httpx.ReadTimeout):
                await self.request(timeout, {})
        sleep.assert_not_awaited()

    async def test_retry_after_is_respected_and_long_delay_is_not_shortened(self):
        for header, expected_calls in (("3", 3), ("120", 1)):
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(503, headers={"Retry-After": header}, json={"error": {"message": TEMPORARY_ERROR}})
            with self.subTest(header=header), patch("app.agents.nemotron.asyncio.sleep", new_callable=AsyncMock) as sleep:
                with self.assertRaises(httpx.HTTPStatusError):
                    await self.request(handler, {})
            self.assertEqual(len(calls), expected_calls)
            self.assertEqual(sleep.await_args_list, [call(3.0), call(3.0)] if expected_calls == 3 else [])

    async def test_cancellation_during_backoff_stops_without_another_api_call(self):
        calls = []
        waiting = asyncio.Event()
        real_sleep = asyncio.sleep
        async def backoff(seconds):
            waiting.set()
            await real_sleep(30)
        def handler(request):
            calls.append(request)
            return httpx.Response(503, json={"error": {"message": TEMPORARY_ERROR}})
        debug = {}
        with patch("app.agents.nemotron.asyncio.sleep", side_effect=backoff):
            task = asyncio.create_task(self.request(handler, debug))
            await waiting.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(len(calls), 1)
        self.assertIn("latency_seconds", debug)

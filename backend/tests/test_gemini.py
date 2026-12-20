import json
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch
from collections import defaultdict, deque

import httpx
from pydantic import BaseModel, Field

from app.agents.gemini import ModelResponseError, generate_json
from app.agents import gemini


class Row(BaseModel):
    lines: list[str] = Field(min_length=1, max_length=100)


class Output(BaseModel):
    rows: list[Row] = Field(min_length=1, max_length=100)


class GeminiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(gemini, "_request_times", defaultdict(deque))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_rolling_budget_waits_only_remaining_time(self):
        clock = [0.]
        async def advance(seconds):
            clock[0] += seconds
        with patch.object(gemini.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(gemini.asyncio, "sleep", side_effect=advance) as sleep:
            for _ in range(15):
                await gemini._reserve_request(self.settings())
            sleep.assert_not_awaited()
            clock[0] = 50.
            await gemini._reserve_request(self.settings())
        self.assertEqual(sleep.await_args_list, [call(20.)])
        self.assertEqual(clock[0], 70.)

    async def test_retry_uses_same_budget_as_other_agents(self):
        clock = [0.]
        sent = []
        async def advance(seconds):
            clock[0] += seconds
        def handler(request):
            sent.append(clock[0])
            if len(sent) == 1:
                return httpx.Response(503, json={"error": {"message": "temporary"}})
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "ok"}]}}]})
        with patch.object(gemini.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(gemini.asyncio, "sleep", side_effect=advance) as sleep:
            for _ in range(14):
                await gemini._reserve_request(self.settings())
            await self.request(handler)
        self.assertEqual(sent, [0., 70.])
        self.assertEqual(sleep.await_args_list, [call(2.), call(68.)])

    async def test_cancelling_quota_wait_does_not_reserve_or_send(self):
        for _ in range(15):
            await gemini._reserve_request(self.settings())
        with patch.object(gemini.asyncio, "sleep", side_effect=asyncio.CancelledError), \
             patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
            with self.assertRaises(asyncio.CancelledError):
                await self.request(lambda request: self.fail("No request may be sent"))
        post.assert_not_awaited()
        self.assertEqual(len(next(iter(gemini._request_times.values()))), 15)

    def settings(self):
        # No NVIDIA credentials: every online generation call must use Gemini.
        return SimpleNamespace(assessment_model="gemini-3.5-flash-lite", gemini_api_key="test-secret",
                               gemini_base_url="https://example.test/v1beta")

    async def request(self, handler, debug=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await generate_json(client, self.settings(), instruction="Read this image", parts=[
                {"type": "text", "text": "synthetic-question"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,dGVzdA=="}},
            ], schema=Output, thinking_level="LOW", max_tokens=32768, debug=debug)

    async def test_native_online_schema_image_usage_and_debug(self):
        requests = []
        def handler(request):
            requests.append(request)
            self.assertEqual(request.url.path, "/v1beta/models/gemini-3.5-flash-lite:generateContent")
            self.assertEqual(request.headers["x-goog-api-key"], "test-secret")
            self.assertNotIn("authorization", request.headers)
            payload = json.loads(request.content)
            self.assertEqual(payload["contents"][0]["parts"][1], {"inlineData": {"mimeType": "image/jpeg", "data": "dGVzdA=="}})
            config = payload["generationConfig"]
            self.assertEqual(config["thinkingConfig"], {"thinkingLevel": "LOW"})
            self.assertEqual(config["maxOutputTokens"], 32768)
            self.assertEqual(config["responseMimeType"], "application/json")
            wire_schema = config["responseJsonSchema"]
            self.assertNotIn("maxItems", wire_schema["properties"]["rows"])
            self.assertNotIn("minItems", wire_schema["$defs"]["Row"]["properties"]["lines"])
            self.assertEqual(Output.model_json_schema()["properties"]["rows"]["maxItems"], 100)
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"text": "thought-summary", "thought": True}, {"text": '{"rows": []}'},
            ]}}], "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 5,
                "thoughtsTokenCount": 3, "cachedContentTokenCount": 7, "totalTokenCount": 28}})
        debug = {}
        reply = await self.request(handler, debug)
        self.assertEqual(len(requests), 1)
        self.assertEqual(reply.text, '{"rows": []}')
        self.assertEqual(reply.finish_reason, "stop")
        self.assertEqual(reply.usage["completion_tokens_details"], {"reasoning_tokens": 3})
        self.assertEqual(reply.usage["prompt_tokens_details"], {"cached_tokens": 7})
        self.assertEqual(reply.usage["total_tokens"], 28)
        self.assertEqual(debug["request"]["provider"], "gemini")
        self.assertNotIn("test-secret", json.dumps(debug))
        self.assertEqual(debug["attempts"][0]["status"], "ok")

    async def test_finish_reasons_are_normalized_without_losing_block_details(self):
        for finish, expected in (("STOP", "stop"), ("MAX_TOKENS", "length"),
                                 ("CONTINUATION", "length"), ("SAFETY", "SAFETY")):
            def handler(request):
                return httpx.Response(200, json={"candidates": [{"finishReason": finish, "content": {"parts": []}}]})
            with self.subTest(finish=finish):
                reply = await self.request(handler)
                self.assertEqual(reply.finish_reason, expected)
                self.assertEqual(reply.truncated, expected == "length")
        def blocked(request):
            return httpx.Response(200, json={"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}})
        self.assertEqual((await self.request(blocked)).finish_reason, "PROHIBITED_CONTENT")

    async def test_http_errors_are_preserved_without_replays_or_other_provider(self):
        for status in (400, 429):
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(status, json={"error": {"message": "provider detail"}})
            debug = {}
            with self.subTest(status=status), self.assertRaises(httpx.HTTPStatusError):
                await self.request(handler, debug)
            self.assertEqual(len(calls), 1)
            self.assertEqual(debug["attempts"][0]["detail"], "provider detail")
            self.assertGreaterEqual(debug["latency_seconds"], 0)

    async def test_unavailable_retries_same_request_and_records_every_attempt(self):
        calls = []
        def handler(request):
            calls.append(json.loads(request.content))
            if len(calls) < 3:
                return httpx.Response(503, json={"error": {"message": "high demand"}})
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "done"}]}}]})
        debug = {}
        with patch("app.agents.gemini.asyncio.sleep", new_callable=AsyncMock) as sleep:
            self.assertEqual((await self.request(handler, debug)).text, "done")
        self.assertEqual(calls, [calls[0]] * 3)
        self.assertEqual(sleep.await_args_list, [call(2.0), call(5.0)])
        self.assertEqual([entry["status"] for entry in debug["attempts"]], ["error", "error", "ok"])

    async def test_unavailable_stops_at_limit_and_honors_retry_after(self):
        for retry_after, count, delays in ((None, 3, [2.0, 5.0]), ("3", 3, [3.0, 3.0]), ("120", 1, [])):
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(503, headers={"Retry-After": retry_after} if retry_after else {}, json={"error": {"message": "unavailable"}})
            with self.subTest(header=retry_after), patch("app.agents.gemini.asyncio.sleep", new_callable=AsyncMock) as sleep:
                with self.assertRaises(httpx.HTTPStatusError):
                    await self.request(handler)
            self.assertEqual(len(calls), count)
            self.assertEqual(sleep.await_args_list, [call(delay) for delay in delays])

    async def test_cancellation_during_backoff_does_not_send_another_request(self):
        calls = []
        waiting = asyncio.Event()
        async def backoff(seconds):
            waiting.set()
            await asyncio.Event().wait()
        def handler(request):
            calls.append(request)
            return httpx.Response(503, json={"error": {"message": "high demand"}})
        with patch("app.agents.gemini.asyncio.sleep", side_effect=backoff):
            task = asyncio.create_task(self.request(handler))
            await waiting.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(len(calls), 1)

    async def test_malformed_envelopes_fail_as_model_response_errors(self):
        for body in ({}, {"candidates": []}, {"candidates": [None]}, {"candidates": [{"content": {"parts": [None]}}]}):
            def handler(request):
                return httpx.Response(200, json=body)
            with self.subTest(body=body), self.assertRaises(ModelResponseError):
                await self.request(handler)

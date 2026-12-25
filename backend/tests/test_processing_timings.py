import asyncio
import heapq
import itertools
import json
import logging
import unittest
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from pydantic import BaseModel

from app import processing_timings as timing
from app import embeddings
from app.agents import gemini
from app.agents.batches import bounded_map


class Reply(BaseModel):
    answer: str


class VirtualClock:
    def __init__(self):
        self.now = 0.
        self.pending = []
        self.ids = itertools.count()

    async def sleep(self, seconds):
        future = asyncio.get_running_loop().create_future()
        heapq.heappush(self.pending, (self.now + seconds, next(self.ids), future))
        await future

    async def drive(self, task, real_sleep):
        for _ in range(1000):
            # Let newly runnable tasks reach their next virtual wait first.
            for _ in range(10):
                await real_sleep(0)
            if task.done():
                return await task
            self.pending = [item for item in self.pending if not item[2].done()]
            heapq.heapify(self.pending)
            if not self.pending:
                continue
            self.now = self.pending[0][0]
            while self.pending and self.pending[0][0] <= self.now:
                _, _, future = heapq.heappop(self.pending)
                if not future.done():
                    future.set_result(None)
        raise AssertionError("Virtual scheduler stalled")


class ProcessingTimingTests(unittest.IsolatedAsyncioTestCase):
    def settings(self, limit=15):
        return SimpleNamespace(assessment_model="test", gemini_base_url="https://example.test",
                               gemini_api_key="fake-key", gemini_requests_per_window=limit)

    async def call(self, client, settings):
        return await gemini.generate_json(client, settings, instruction="mock", parts=[],
                                          schema=Reply, max_tokens=30, thinking_level="LOW")

    def response(self):
        return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": json.dumps({"answer": "ok"})}]}}]})

    def test_first_full_batch_is_kept_without_averaging_or_summing(self):
        collector = timing.TimingCollector()
        collector.record("step", 1, items=2, capacity=5)
        collector.record("step", 10, items=5, capacity=5)
        collector.record("step", 100, items=5, capacity=5)
        collector.record("other", 3, items=3, capacity=40, unit="nodes")
        rows = collector.report()["steps"]
        self.assertEqual([(r["step"], r["seconds"], r["batch_items"]) for r in rows],
                         [("step", 10, 5), ("other", 3, 3)])
        self.assertNotIn("total_seconds", collector.report())

    async def test_five_requests_in_three_quota_waves_report_one_ten_second_batch(self):
        clock = VirtualClock()
        real_sleep = asyncio.sleep
        sent = []
        async def handler(request):
            sent.append(clock.now)
            await clock.sleep(10)
            return self.response()
        with patch.object(gemini, "_request_times", defaultdict(deque)), \
             patch.object(gemini, "_cooldown_until", {}), \
             patch.object(timing.time, "monotonic", side_effect=lambda: clock.now), \
             patch.object(gemini.asyncio, "sleep", side_effect=clock.sleep), \
             timing.collect_timings("test") as collector:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                task = asyncio.create_task(bounded_map(range(5), lambda _: self.call(client, self.settings(2)),
                                                       5, label="assessment.questions"))
                await clock.drive(task, real_sleep)
        row = collector.report()["steps"][0]
        self.assertEqual(sorted(sent), [0., 0., 70., 70., 140.])
        self.assertEqual(clock.now, 150.)
        self.assertEqual(row["seconds"], 10.)
        self.assertEqual((row["batch_items"], row["batch_capacity"]), (5, 5))

    async def test_retry_backoff_and_failed_attempt_are_excluded_from_agent_step(self):
        clock, calls = [0.], []
        async def sleep(seconds):
            clock[0] += seconds
        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                clock[0] += 1
                return httpx.Response(503, json={"error": {"message": "temporary"}})
            clock[0] += 6
            return self.response()
        with patch.object(gemini, "_request_times", defaultdict(deque)), \
             patch.object(gemini, "_cooldown_until", {}), \
             patch.object(timing.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(gemini.asyncio, "sleep", side_effect=sleep), \
             timing.collect_timings("test") as collector:
            with timing.processing_step("assessment.reader"):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    await self.call(client, self.settings())
        self.assertEqual(clock[0], 9.)
        self.assertEqual(collector.report()["steps"][0]["seconds"], 6.)

    async def test_report_is_carried_to_threads_and_failed_steps_are_not_zero(self):
        with timing.collect_timings("test") as collector:
            await asyncio.to_thread(timing.record_batch, "thread.query", 3., items=20, capacity=40)
            with self.assertRaises(ValueError):
                with timing.processing_step("failed"):
                    raise ValueError("mock")
        rows = collector.report()["steps"]
        self.assertEqual(rows[0]["seconds"], 3.)
        self.assertIsNone(rows[1]["seconds"])
        self.assertEqual(rows[1]["status"], "error")

    def test_embedding_reports_first_40_nodes_without_quota_wait_or_later_batches(self):
        clock, sizes = [0.], []
        settings = SimpleNamespace(embedding_model="test", embedding_dimensions=2, embedding_batch_size=40,
                                   embedding_items_per_minute=100, embedding_timeout_seconds=10,
                                   gemini_api_key="fake", gemini_base_url="https://example.test")
        def sleep(seconds):
            clock[0] += seconds
        def handler(request):
            size = len(json.loads(request.content)["requests"])
            sizes.append(size)
            clock[0] += 2
            return httpx.Response(200, json={"embeddings": [{"values": [1., 0.]}] * size})
        client = httpx.Client
        with patch.object(embeddings, "get_settings", return_value=settings), \
             patch.object(embeddings, "_reservations", defaultdict(deque)), \
             patch.object(embeddings.httpx, "Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(handler), **kw)), \
             patch.object(timing.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(embeddings.time, "sleep", side_effect=sleep), \
             timing.collect_timings("indexing") as collector:
            embeddings._reserve(settings, 90)
            embeddings.embed_texts([f"Node {i}" for i in range(121)], "passage")
        self.assertEqual(sizes, [40, 40, 40, 1])
        row = collector.report()["steps"][0]
        self.assertEqual((row["seconds"], row["batch_items"], row["batch_capacity"]), (2., 40, 40))
        self.assertEqual(clock[0], 126.)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()

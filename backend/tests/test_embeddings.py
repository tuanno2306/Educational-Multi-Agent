import json
import unittest
from collections import defaultdict, deque
from types import SimpleNamespace
from unittest.mock import call, patch

import httpx

from app import embeddings


class GeminiEmbeddingTests(unittest.TestCase):
    def settings(self, **changes):
        return SimpleNamespace(**{**dict(embedding_model="gemini-embedding-2", embedding_dimensions=2,
            embedding_batch_size=40, embedding_timeout_seconds=30, embedding_items_per_minute=0,
            gemini_api_key="test-secret", gemini_base_url="https://example.test/v1beta"), **changes})

    def run_request(self, texts, kind, handler):
        client_type = httpx.Client
        with patch.object(embeddings, "get_settings", return_value=self.settings()), \
             patch.object(embeddings.httpx, "Client", side_effect=lambda **kw: client_type(transport=httpx.MockTransport(handler), **kw)):
            return embeddings.embed_texts(texts, kind)

    def test_online_batch_preserves_order_and_uses_query_document_prefixes(self):
        calls = []
        def handler(request):
            self.assertEqual(request.url.path, "/v1beta/models/gemini-embedding-2:batchEmbedContents")
            self.assertEqual(request.headers["x-goog-api-key"], "test-secret")
            body = json.loads(request.content)
            calls.append(body)
            return httpx.Response(200, json={"embeddings": [{"values": [3., 4.]} for _ in body["requests"]]})
        passages = self.run_request(["Đổi đơn vị", "Area of a circle"], "passage", handler)
        query = self.run_request(["Cách tính diện tích"], "query", handler)
        self.assertEqual(calls[0]["requests"][0]["content"]["parts"][0]["text"], "title: none | text: Đổi đơn vị")
        self.assertEqual(calls[1]["requests"][0]["content"]["parts"][0]["text"], "task: search result | query: Cách tính diện tích")
        for vector in [*passages, *query]:
            self.assertAlmostEqual(vector[0], .6)
            self.assertAlmostEqual(vector[1], .8)

    def test_splits_forty_requests_without_aggregating_texts(self):
        sizes = []
        def handler(request):
            items = json.loads(request.content)["requests"]
            sizes.append(len(items))
            return httpx.Response(200, json={"embeddings": [{"values": [1., 0.]} for _ in items]})
        self.assertEqual(len(self.run_request([f"Câu {i}" for i in range(53)], "query", handler)), 53)
        self.assertEqual(sizes, [40, 13])

    def test_nvidia_query_uses_native_input_type_and_preserves_vector_order(self):
        settings = self.settings(llm_provider="nvidia", nvidia_base_url="https://example.test/v1",
                                 nvidia_api_key="nvidia-test", embedding_model="nvidia/test")

        def handler(request):
            self.assertEqual(request.url.path, "/v1/embeddings")
            self.assertEqual(request.headers["Authorization"], "Bearer nvidia-test")
            self.assertEqual(json.loads(request.content), {
                "model": "nvidia/test", "input": ["first", "second"], "input_type": "query",
                "encoding_format": "float", "dimensions": 2,
            })
            return httpx.Response(200, json={"data": [
                {"index": 1, "embedding": [0, 4]}, {"index": 0, "embedding": [3, 0]},
            ]})

        client_type = httpx.Client
        with patch.object(embeddings, "get_settings", return_value=settings), \
             patch.object(embeddings.httpx, "Client", side_effect=lambda **kw: client_type(transport=httpx.MockTransport(handler), **kw)):
            self.assertEqual(embeddings.embed_texts(["first", "second"], "query"), [[1, 0], [0, 1]])

    def test_more_than_100_nodes_waits_and_shares_budget_with_queries(self):
        clock = [0.]
        requests = []
        def handler(request):
            items = json.loads(request.content)["requests"]
            requests.append((clock[0], len(items)))
            return httpx.Response(200, json={"embeddings": [{"values": [1., 0.]} for _ in items]})
        def sleep(seconds):
            clock[0] += seconds
        client_type = httpx.Client
        with patch.object(embeddings, "get_settings", return_value=self.settings(embedding_items_per_minute=100)), \
             patch.object(embeddings.httpx, "Client", side_effect=lambda **kw: client_type(transport=httpx.MockTransport(handler), **kw)), \
             patch.object(embeddings, "_reservations", defaultdict(deque)), \
             patch.object(embeddings.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(embeddings.time, "sleep", side_effect=sleep):
            embeddings.embed_texts([f"Node {i}" for i in range(121)], "passage")
            embeddings.embed_texts([f"Query {i}" for i in range(60)], "query")
        self.assertEqual(requests, [(0., 40), (0., 40), (61., 40), (61., 1), (61., 40), (122., 20)])
        for sent_at, _ in requests:
            self.assertLessEqual(sum(count for at, count in requests if sent_at - 60 < at <= sent_at), 100)

    def test_item_quota_counts_batch_elements_and_waits_for_window(self):
        clock = [0.]
        def sleep(seconds): clock[0] += seconds
        with patch.object(embeddings, "_reservations", defaultdict(deque)), \
             patch.object(embeddings.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(embeddings.time, "sleep", side_effect=sleep) as waiting:
            settings = self.settings(embedding_items_per_minute=100)
            embeddings._reserve(settings, 50)
            embeddings._reserve(settings, 50)
            self.assertEqual(clock[0], 0)
            embeddings._reserve(settings, 1)
        self.assertEqual(waiting.call_args_list, [call(60), call(1)])

    def test_retries_temporary_503_and_retryinfo_but_not_daily_quota(self):
        for status, detail, delays in ((503, [], [2., 5.]),
                (429, [{"@type": "google.rpc.RetryInfo", "retryDelay": "0s"}], [1., 1.]),
                (429, [{"@type": "google.rpc.QuotaFailure", "violations": [{"quotaValue": "0"}]}], [])):
            calls = []
            def handler(request):
                calls.append(request.content)
                if len(calls) < 3 or not delays:
                    return httpx.Response(status, json={"error": {"message": "provider error", "details": detail}})
                return httpx.Response(200, json={"embeddings": [{"values": [1., 0.]}]})
            with self.subTest(status=status, detail=detail), patch.object(embeddings.time, "sleep") as wait:
                if delays:
                    self.run_request(["Bài toán"], "query", handler)
                else:
                    with self.assertRaises(httpx.HTTPStatusError): self.run_request(["Bài toán"], "query", handler)
                self.assertEqual(wait.call_args_list, [call(seconds) for seconds in delays])
                self.assertTrue(all(payload == calls[0] for payload in calls))

    def test_rejects_images_and_bad_provider_vectors(self):
        with patch.object(embeddings.httpx, "Client") as client:
            self.assertEqual(embeddings.embed_texts([], "query"), [])
            with self.assertRaises(ValueError): embeddings.embed_texts(["data:image/png;base64,dGVzdA=="], "passage")
        client.assert_not_called()
        for output in ({}, {"embeddings": []}, {"embeddings": [{"values": [0., 0.]}]}, {"embeddings": [{"values": [1.]}]}):
            with self.subTest(output=output), self.assertRaises(RuntimeError):
                self.run_request(["Bài toán"], "query", lambda request: httpx.Response(200, json=output))

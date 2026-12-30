import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from pydantic import BaseModel

from app.agents import provider
from app import embeddings


class Answer(BaseModel):
    answer: int


class OpenRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_parent_reference_requires_rereading_common_context(self):
        from app.agents.assessment_baseline import WorksheetOutput
        settings = SimpleNamespace(llm_provider="openrouter", assessment_model="qwen/test",
                                   openrouter_api_key="test-key", openrouter_base_url="https://example.test")
        requests = []
        first = {"questions": [{
            "id": "q11a", "text": "a) Còn lại bao nhiêu?",
            "diagram_description": "", "references": ["Bài 3"], "source_pages": [2],
        }], "readback": []}
        corrected = {"questions": [{
            "id": "q11a", "text": "Bài 3: Có 10 kg, dùng 3 kg. a) Còn lại bao nhiêu?",
            "diagram_description": "", "references": [], "source_pages": [2],
        }], "readback": []}

        def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{
                "message": {"content": json.dumps(first if len(requests) == 1 else corrected)},
                "finish_reason": "stop",
            }]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            with patch("app.agents.openrouter.record_usage"):
                reply = await provider.generate_json(
                    client, settings, instruction="Read exam", parts=[], schema=WorksheetOutput,
                    max_tokens=256, thinking_level="LOW",
                )
        self.assertEqual(len(requests), 2)
        self.assertIn("Bài 3", requests[1]["messages"][0]["content"])
        self.assertEqual(json.loads(reply.text), corrected)

    async def test_empty_error_and_wrong_schema_each_get_one_corrective_retry(self):
        settings = SimpleNamespace(llm_provider="openrouter", assessment_model="qwen/test",
                                   openrouter_api_key="test-key", openrouter_base_url="https://example.test")
        for first in ("", '{"wrong_field":5}'):
            requests = []

            def handle(request):
                requests.append(json.loads(request.content))
                return httpx.Response(200, json={"choices": [{
                    "message": {"content": first if len(requests) == 1 else '{"answer":5}'},
                    "finish_reason": "error" if first == "" and len(requests) == 1 else "stop",
                }]})

            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                with patch("app.agents.openrouter.record_usage"):
                    reply = await provider.generate_json(
                        client, settings, instruction="Compute", parts=[],
                        schema=Answer, max_tokens=256, thinking_level="LOW",
                    )
            self.assertEqual(len(requests), 2)
            self.assertEqual(Answer.model_validate_json(reply.text).answer, 5)

    async def test_json_mode_keeps_images_and_schema_without_nvidia_parameters(self):
        settings = SimpleNamespace(llm_provider="openrouter", assessment_model="qwen/test",
                                   openrouter_api_key="test-key",
                                   openrouter_base_url="https://example.test/api/v1")
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,test"}}

        def handle(request):
            self.assertEqual(request.url.path, "/api/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            body = json.loads(request.content)
            self.assertEqual(body["messages"][1]["content"], [image])
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertEqual(body["reasoning"], {"effort": "minimal"})
            self.assertIn('"answer"', body["messages"][0]["content"])
            self.assertNotIn("chat_template_kwargs", body)
            return httpx.Response(200, json={"choices": [{
                "message": {"content": '{"answer":5}'}, "finish_reason": "stop",
            }]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            with patch("app.agents.openrouter.record_usage"):
                reply = await provider.generate_json(
                    client, settings, instruction="Compute", parts=[image],
                    schema=Answer, max_tokens=256, thinking_level="MINIMAL",
                )
        self.assertEqual(Answer.model_validate_json(reply.text).answer, 5)

    def test_query_embedding_uses_qwen_instruction_and_checks_dimensions(self):
        settings = SimpleNamespace(
            llm_provider="openrouter", openrouter_api_key="test-key",
            openrouter_base_url="https://example.test/api/v1",
            embedding_model="qwen/embed", embedding_dimensions=2,
            embedding_batch_size=40, embedding_items_per_minute=0, embedding_timeout_seconds=10,
        )

        def handle(request):
            body = json.loads(request.content)
            self.assertEqual(request.url.path, "/api/v1/embeddings")
            self.assertIn("Instruct:", body["input"][0])
            self.assertNotIn("input_type", body)
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3, 4]}]})

        client_type = httpx.Client
        with patch.object(embeddings, "get_settings", return_value=settings), patch.object(
            embeddings.httpx, "Client",
            side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(handle), **kwargs),
        ):
            vector = embeddings.embed_texts(["đơn vị diện tích"], "query")[0]
        self.assertAlmostEqual(vector[0], .6)
        self.assertAlmostEqual(vector[1], .8)

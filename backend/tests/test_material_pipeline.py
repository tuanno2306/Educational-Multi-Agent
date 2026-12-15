import asyncio
import threading
import unittest
import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.routers import vectors
from app import material_jobs
from app.routers import assessment
from app.main import app
from app.storage import SupabaseStorageService


class MaterialPipelineTests(unittest.TestCase):
    def test_image_limit_ranks_all_candidates_by_best_question_score(self):
        images = [{"node_id": f"img-{i}", "modality": "image", "page": i + 1} for i in range(12)]
        text = {"node_id": "text-1", "modality": "text"}
        stored = {f"img-{i}": [float(i + 1), float(12 - i)] for i in range(12)}
        def fetch(method, path, json):
            return {"result": [{"id": node_id, "vector": stored[node_id]} for node_id in json["ids"]]}
        with patch.object(vectors, "get_settings", return_value=SimpleNamespace(qdrant_materials_collection="materials")), patch.object(vectors, "qdrant_request", side_effect=fetch):
            selected = vectors.select_top_material_images([text, *images], [("q1", [1.0, 0.0]), ("q2", [0.0, 1.0])], limit=10)
        ids = {hit["node_id"] for hit in selected}
        self.assertEqual(len(ids), 11)
        self.assertIn("text-1", ids)
        self.assertIn("img-0", ids)
        self.assertIn("img-11", ids)
        self.assertNotIn("img-5", ids)
        self.assertNotIn("img-6", ids)

    def test_rag_returns_text_only(self):
        settings = SimpleNamespace(qdrant_materials_collection="materials")
        points = [{"id": "a", "score": .9, "payload": {"modality": "text"}}, {"id": "b", "score": .8, "payload": {"modality": "image"}}, {"id": "c", "score": .7, "payload": {"modality": "text"}}]
        with patch.object(vectors, "get_settings", return_value=settings), patch.object(vectors, "embed", return_value=[[1.0]]), patch.object(vectors, "qdrant_request", return_value={"result": {"points": points}}) as query:
            hits = vectors.retrieve_materials("query", ["doc"], limit=10)
        self.assertEqual([h["node_id"] for h in hits], ["a", "c"])
        self.assertEqual([h["similarity_score"] for h in hits], [.9, .7])
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args.kwargs["json"]["filter"]["must"][1]["match"]["any"], ["text", "table_text", "manual_text"])

    def test_rag_expands_each_document_page_once_and_handles_pagination(self):
        settings = SimpleNamespace(qdrant_materials_collection="materials")
        hits = [{"node_id": "a", "document_id": "doc1", "page": 1, "for_questions": ["q1"]}, {"node_id": "b", "document_id": "doc1", "page": 1, "for_questions": ["q2"]}, {"node_id": "c", "document_id": "doc2", "page": 1, "for_questions": ["q3"]}]
        def scroll(method, path, json):
            page_filter = json["filter"]["must"]
            doc = page_filter[0]["match"]["value"]
            if doc == "doc1" and "offset" not in json:
                return {"result": {"points": [{"id": "a", "payload": {"document_id": doc, "page": 1}}, {"id": "d", "payload": {"document_id": doc, "page": 1, "modality": "image"}}], "next_page_offset": "next"}}
            if doc == "doc1":
                return {"result": {"points": [{"id": "e", "payload": {"document_id": doc, "page": 1, "modality": "text"}}], "next_page_offset": None}}
            return {"result": {"points": [{"id": "f", "payload": {"document_id": doc, "page": 1, "modality": "text"}}], "next_page_offset": None}}
        with patch.object(vectors, "get_settings", return_value=settings), patch.object(vectors, "ensure_materials_collection"), patch.object(vectors, "qdrant_request", side_effect=scroll) as query:
            expanded = vectors.expand_materials(hits, ["doc1", "doc2"])
        self.assertEqual([hit["node_id"] for hit in expanded], ["e", "f"])
        self.assertEqual(expanded[0]["for_questions"], ["q1", "q2"])
        self.assertEqual(query.call_count, 3)

    def test_assessment_error_reports_nvidia_detail(self):
        response = httpx.Response(422, json={"error": {"message": "input rejected by content safety screening"}})
        message = assessment._model_error_message(response)
        self.assertIn("HTTP 422", message)
        self.assertIn("input rejected by content safety screening", message)
        self.assertNotIn("Kiểm tra key", message)

    def test_question_normalization_keeps_schema_and_content(self):
        result = assessment._normalize_exam_questions({"questions": [{"id": "q1", "text": "Bài 1: Tính 1 + 1", "diagram_description": "", "references": []}, {"id": "q2", "text": "Câu 2: Xem hình bài 1", "diagram_description": "Hình tam giác", "references": ["q1"]}]})
        self.assertEqual(result[0], {"id": "q1", "text": "Bài 1: Tính 1 + 1", "diagram_description": "", "references": []})
        self.assertEqual(result[1]["references"], ["q1"])
        self.assertEqual(result[1]["diagram_description"], "Hình tam giác")

    def test_question_normalization_merges_standalone_subpart(self):
        result = assessment._normalize_exam_questions({"questions": [
                {"id": "q1", "text": "Bài 1: Đặt tính rồi tính", "diagram_description": "", "references": []},
                {"id": "q2", "text": "a) 1 + 2", "diagram_description": "", "references": []},
                {"id": "q3", "text": "b) 3 - 1", "diagram_description": "Hình ý b", "references": ["q1"]},
                {"id": "q4", "text": "Bài 2: Xem ý a bài trước", "diagram_description": "", "references": ["q2"]},
            ]})
        self.assertEqual(len(result), 2)
        self.assertIn("a) 1 + 2\nb) 3 - 1", result[0]["text"])
        self.assertEqual(result[0]["diagram_description"], "Hình ý b")
        self.assertEqual(result[0]["references"], [])
        self.assertEqual(result[1]["id"], "q2")
        self.assertEqual(result[1]["references"], ["q1"])
        text = "Bài 1: Đặt tính rồi tính: a) 1 + 2; b) 3 - 1"
        result = assessment._normalize_exam_questions({"questions": [
            {"id": "q1", "text": text, "diagram_description": "", "references": []}]})
        self.assertEqual(result[0]["text"], text)

    def test_question_normalization_rejects_missing_content_and_duplicate_ids(self):
        with self.assertRaisesRegex(ValueError, "thiếu nội dung"):
            assessment._normalize_exam_questions({"questions": [{"id": "q1", "text": "", "diagram_description": "", "references": []}]})
        with self.assertRaisesRegex(ValueError, "bị trùng"):
            assessment._normalize_exam_questions({"questions": [{"id": "q1", "text": "a", "diagram_description": "", "references": []}, {"id": "q1", "text": "b", "diagram_description": "", "references": []}]})

    def test_question_references_must_resolve_to_machine_ids(self):
        with self.assertRaisesRegex(ValueError, "không có trong danh sách"):
            assessment._normalize_exam_questions({"questions": [{"id": "q1", "text": "Theo bài 3", "diagram_description": "", "references": ["q3"]}]})
        with self.assertRaisesRegex(ValueError, "tham chiếu phải dùng"):
            assessment._normalize_exam_questions({"questions": [{"id": "q1", "text": "Theo bài 1", "diagram_description": "", "references": ["Bài 1"]}]})

    def test_material_is_published_after_embedding_and_storage(self):
        job = {"id": str(uuid4()), "status": "pending", "message": "", "cancel": threading.Event(), "done": threading.Event()}
        payload = SimpleNamespace(extracted_text=None, title="Reference exam", doc_type="reference", grade_level=5, topic_name=None, metadata={"library": "reference_exams"})
        settings = SimpleNamespace(nvidia_embedding_model="test", qdrant_materials_collection="materials", qdrant_reference_exams_collection="reference_exams", qdrant_questions_collection="questions")
        parsed = SimpleNamespace(result=lambda: ([{"node_id": str(uuid4()), "modality": "text", "page": 1, "text": "test"}], 1, None))
        steps = []
        published = []
        indexed_in = []
        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def execute(self, sql, params):
                steps.append("database")
                if sql.startswith("INSERT INTO public.documents"):
                    published.append(params[-2].obj)
                if sql.startswith("INSERT INTO public.document_indexes"):
                    indexed_in.append(params[1])
        class Connection:
            def cursor(self): return Cursor()
            def commit(self): pass
        @contextmanager
        def conn(): yield Connection()
        def embed(inputs): steps.append("embedding"); return [[1.0]]
        with patch.object(material_jobs, "get_settings", return_value=settings), \
             patch.object(material_jobs._docling_worker, "submit", return_value=parsed), \
             patch.object(material_jobs, "_embedding_with_retry", side_effect=embed), \
             patch.object(material_jobs, "ensure_materials_collection") as ensure, \
             patch.object(material_jobs.storage_service, "put_object_bytes", side_effect=lambda *args: steps.append("storage")), \
             patch.object(material_jobs, "qdrant_request", side_effect=lambda *args, **kwargs: steps.append("qdrant")) as qdrant, \
             patch.object(material_jobs, "get_conn", conn):
            material_jobs._run(job, b"pdf", payload, {"filename": "test.pdf"})
        self.assertEqual(job["status"], "ready")
        self.assertEqual(steps, ["embedding", "storage", "qdrant", "database", "database"])
        self.assertEqual(published, [{"library": "reference_exams", "file_info": {"filename": "test.pdf"}}])
        self.assertEqual(indexed_in, ["reference_exams"])
        ensure.assert_called_once_with("reference_exams")
        self.assertEqual(qdrant.call_args.args, ("PUT", "/collections/reference_exams/points?wait=true"))

    def test_material_upload_creates_only_a_temporary_job(self):
        with patch("app.routers.materials.inspect_upload", return_value={"filename": "test.pdf", "kind": "pdf", "page_count": 1}), \
             patch.object(material_jobs, "start", return_value="test-job") as start:
            response = TestClient(app).post("/api/material-jobs", data={"title": "Test", "doc_type": "reference", "grade_level": "5", "library": "reference_exams"}, files={"file": ("test.pdf", b"fake PDF", "application/pdf")})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["id"], "test-job")
        start.assert_called_once()
        self.assertEqual(start.call_args.args[1].metadata["library"], "reference_exams")

    def test_reference_exam_search_limits_top_k_to_ready_text_in_the_selected_grade(self):
        exam_id, other_id = uuid4(), uuid4()
        sql_calls = []

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *_args): pass
            def execute(self, sql, params): sql_calls.append((sql, params))
            def fetchall(self):
                return [{"id": exam_id, "title": "Đề ôn", "grade_level": 4, "storage_path": "documents/exam.pdf"}]

        class Connection:
            def cursor(self): return Cursor()

        @contextmanager
        def conn(): yield Connection()

        settings = SimpleNamespace(qdrant_materials_collection="materials", qdrant_reference_exams_collection="reference_exams", qdrant_questions_collection="questions", nvidia_embedding_model="test")
        points = [
            {"id": "a", "score": .9, "payload": {"document_id": str(exam_id), "modality": "text", "text": "Cộng hai phân số", "page": 2}},
            {"id": "image", "score": .8, "payload": {"document_id": str(exam_id), "modality": "image"}},
            {"id": "b", "score": .7, "payload": {"document_id": str(other_id), "modality": "text", "text": "Ngoài kho"}},
        ]
        with patch.object(vectors, "get_settings", return_value=settings), \
             patch.object(vectors, "get_conn", conn), \
             patch.object(vectors, "embed", return_value=[[1.0]]) as embed, \
             patch.object(vectors, "qdrant_request", return_value={"result": {"points": points}}) as query:
            items = vectors.retrieve_reference_exams("phân số", grade_level=4, top_k=10)
        self.assertEqual(items, [{
            "node_id": "a", "document_id": str(exam_id), "title": "Đề ôn", "storage_path": "documents/exam.pdf",
            "grade_level": 4, "page": 2, "text": "Cộng hai phân số", "similarity_score": .9,
        }])
        self.assertIn("d.metadata->>'library' = 'reference_exams' AND i.status = 'ready'", sql_calls[0][0])
        self.assertIn("AND d.grade_level = %s", sql_calls[0][0])
        self.assertEqual(sql_calls[0][1], ["reference_exams", "test", 4])
        embed.assert_called_once_with(["phân số"], "query")
        body = query.call_args.kwargs["json"]
        self.assertEqual(body["limit"], 10)
        self.assertEqual(body["filter"]["must"][0]["match"]["any"], [str(exam_id)])
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args.args, ("POST", "/collections/reference_exams/points/query"))

    def test_reindex_moves_only_the_reference_exam_out_of_the_legacy_collection(self):
        document_id = uuid4()
        doc = {"title": "Đề cũ", "doc_type": "reference", "grade_level": 4, "topic_name": None, "storage_path": "documents/exam.pdf"}
        nodes = [{"node_id": str(uuid4()), "modality": "text", "page": 1, "text": "Bài 1: Cộng hai phân số"}]
        steps = []

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *_args): pass
            def execute(self, sql, params): steps.append(("publish", params[1]))

        class Connection:
            def cursor(self): return Cursor()
            def commit(self): pass

        @contextmanager
        def conn(): yield Connection()

        def qdrant(method, path, **kwargs):
            if method == "GET":
                return {"result": {"collections": [{"name": "materials"}, {"name": "reference_exams"}]}}
            steps.append((method, path, kwargs["json"]))

        with patch.object(vectors, "get_conn", conn), patch.object(vectors, "_index_progress"), \
             patch.object(vectors, "_embedding_with_retry", return_value=[[1.0]]), \
             patch.object(vectors, "qdrant_request", side_effect=qdrant):
            vectors._finish_index(document_id, doc, {}, nodes, 1, None, SimpleNamespace(nvidia_embedding_model="test"), "reference_exams", "materials")

        self.assertEqual([(op, path) for op, path, *_ in steps], [
            ("POST", "/collections/reference_exams/points/delete?wait=true"),
            ("PUT", "/collections/reference_exams/points?wait=true"),
            ("POST", "/collections/materials/points/delete?wait=true"),
            ("publish", "reference_exams"),
        ])
        self.assertEqual(steps[2][2]["filter"]["must"], [{"key": "document_id", "match": {"value": str(document_id)}}])

    def test_cancel_after_first_upload_cleans_staged_pdf_without_publishing(self):
        event = threading.Event()
        job = {"id": str(uuid4()), "status": "pending", "message": "", "cancel": event, "done": threading.Event()}
        payload = SimpleNamespace(extracted_text=None, title="Book", doc_type="textbook", grade_level=5, topic_name=None, metadata={})
        settings = SimpleNamespace(nvidia_embedding_model="test", qdrant_materials_collection="materials")
        parsed = SimpleNamespace(result=lambda: ([{"node_id": str(uuid4()), "modality": "text", "page": 1, "text": "test"}], 1, None))
        def upload(*args): event.set()
        with patch.object(material_jobs, "get_settings", return_value=settings), \
             patch.object(material_jobs._docling_worker, "submit", return_value=parsed), \
             patch.object(material_jobs, "_embedding_with_retry", return_value=[[1.0]]), \
             patch.object(material_jobs, "ensure_materials_collection"), \
             patch.object(material_jobs.storage_service, "put_object_bytes", side_effect=upload), \
             patch.object(material_jobs.storage_service, "delete_material_objects") as cleanup, \
             patch.object(material_jobs, "qdrant_request") as qdrant, \
             patch.object(material_jobs, "get_conn") as db:
            material_jobs._run(job, b"pdf", payload, {"filename": "test.pdf"})
        self.assertEqual(job["status"], "cancelled")
        cleanup.assert_called_once_with(job["id"], f"documents/{job['id']}.pdf")
        qdrant.assert_not_called()
        db.assert_not_called()

    def test_embedding_batch_limits_image_count_and_preserves_all_nodes(self):
        nodes = ([{"text": "x"}] * 16) + ([{"image_bytes": b"x"}] * 34) + ([{"text": "y"}] * 40)
        batches = list(vectors._embedding_batches(nodes))
        flattened = [node for _, _, _, batch in batches for node in batch]
        self.assertEqual(flattened, [node for node in nodes if "image_bytes" not in node] + [node for node in nodes if "image_bytes" in node])
        self.assertEqual([kind for kind, _, _, _ in batches], ["text", "text", "ảnh", "ảnh", "ảnh", "ảnh"])
        self.assertTrue(all(len(batch) <= (10 if kind == "ảnh" else 50) for kind, _, _, batch in batches))

    def test_nvidia_nested_error_message(self):
        response = httpx.Response(422, json={"error": {"message": "input rejected by content safety screening"}})
        self.assertEqual(vectors._nvidia_error_detail(response), "input rejected by content safety screening")

    def test_nvidia_validation_error_shows_reason_without_echoing_input(self):
        settings = SimpleNamespace(nvidia_api_key="nvapi-test", nvidia_base_url="https://example.test/v1", nvidia_embedding_model="model", nvidia_embedding_dimensions=2048)
        response = httpx.Response(422, request=httpx.Request("POST", "https://example.test/v1/embeddings"), json={"detail": [{"loc": ["body", "input", 4], "msg": "Invalid image", "input": "secret document text"}]})
        with patch.object(vectors, "get_settings", return_value=settings), patch.object(vectors.httpx, "post", return_value=response) as post:
            with self.assertRaises(HTTPException) as error:
                vectors._embedding_with_retry(["secret document text"])
        self.assertEqual(error.exception.status_code, 422)
        self.assertIn("body.input.4: Invalid image", error.exception.detail)
        self.assertNotIn("secret document text", error.exception.detail)
        self.assertEqual(post.call_count, 1)

    def test_docling_overlaps_embedding_without_running_twice(self):
        first, second = uuid4(), uuid4()
        first_embedding = threading.Event()
        second_parsed = threading.Event()
        active = 0
        guard = threading.Lock()

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def execute(self, sql, params): self.sql, self.id = sql, params[-1]
            def fetchone(self):
                if self.sql.startswith("SELECT id, title"):
                    return {"id": self.id, "storage_path": "documents/test.pdf", "metadata": {}}
                return {"document_id": self.id}

        class Connection:
            def cursor(self): return Cursor()
            def commit(self): pass

        @contextmanager
        def conn(): yield Connection()

        def parse(_data, doc_id, _progress):
            nonlocal active
            with guard:
                active += 1
                self.assertEqual(active, 1)
            if doc_id == second:
                self.assertTrue(first_embedding.wait(3))
                second_parsed.set()
            with guard:
                active -= 1
            return [], 1, None

        def finish(doc_id, *_args):
            if doc_id == first:
                first_embedding.set()
                self.assertTrue(second_parsed.wait(3))
            return {"status": "ready"}

        settings = SimpleNamespace(qdrant_materials_collection="materials", nvidia_embedding_model="test")
        with patch.object(vectors, "get_conn", conn), patch.object(vectors, "get_settings", return_value=settings), \
             patch.object(vectors.storage_service, "get_object_bytes", return_value=(b"pdf", "application/pdf")), \
             patch.object(vectors, "ensure_materials_collection"), patch.object(vectors, "_index_progress"), \
             patch.object(vectors, "parse_pdf", side_effect=parse), patch.object(vectors, "_finish_index", side_effect=finish):
            with ThreadPoolExecutor(max_workers=2) as workers:
                a = workers.submit(vectors.index_document, first)
                self.assertTrue(first_embedding.wait(3))
                b = workers.submit(vectors.index_document, second)
                self.assertEqual(a.result(timeout=5)["status"], "ready")
                self.assertEqual(b.result(timeout=5)["status"], "ready")

    def test_storage_deletion_paginates_and_removes_original_and_crops(self):
        service = SupabaseStorageService.__new__(SupabaseStorageService)
        service.settings = SimpleNamespace(supabase_storage_bucket="test")
        calls = []

        def request(method, path, **kwargs):
            calls.append((method, kwargs["json"]))
            if method == "POST":
                offset = kwargs["json"]["offset"]
                data = [{"id": str(i), "name": f"{i}.png"} for i in range(offset, min(offset + 1000, 1001))]
            else:
                data = []
            return SimpleNamespace(is_error=False, json=lambda: data)

        with patch.object(service, "_request", side_effect=request):
            service.delete_material_objects("abc", "documents/original.pdf")
        self.assertEqual([c[1]["offset"] for c in calls if c[0] == "POST"], [0, 1000])
        deleted = [key for method, payload in calls if method == "DELETE" for key in payload["prefixes"]]
        self.assertEqual(len(deleted), 1002)
        self.assertIn("documents/original.pdf", deleted)
        self.assertIn("materials/abc/regions/1000.png", deleted)


class AssessmentDisconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_question_output_is_retried_once(self):
        class Response:
            def __init__(self, content): self.content = content
            def raise_for_status(self): pass
            def json(self): return {"choices": [{"message": {"content": self.content}}]}
        class Client:
            calls = 0
            async def post(self, *args, **kwargs):
                self.calls += 1
                return Response('{"questions":[{"id":"q1","text":"","diagram_description":"","references":[]}]}' if self.calls == 1 else '{"questions":[{"id":"q1","text":"Tính 1+1","diagram_description":"","references":[]}]}')
        client = Client()
        settings = SimpleNamespace(nvidia_base_url="https://example.test/v1", nvidia_api_key="test", assessment_model="model")
        result = await assessment._parse_exam_questions(client, [], settings)
        self.assertEqual(client.calls, 2)
        self.assertEqual(result[0]["text"], "Tính 1+1")

    async def test_disconnect_cancels_the_assessment_task(self):
        event = asyncio.Event()

        async def run(_form, cancelled):
            try:
                await asyncio.Event().wait()
            finally:
                if cancelled.is_set():
                    event.set()

        class Request:
            async def form(self): return {}
            async def is_disconnected(self): return True

        with patch.object(assessment, "_run_assessment", side_effect=run):
            with self.assertRaises(HTTPException) as error:
                await assessment.run_assessment(Request())
        self.assertEqual(error.exception.status_code, 499)
        self.assertTrue(event.is_set())


if __name__ == "__main__":
    unittest.main()

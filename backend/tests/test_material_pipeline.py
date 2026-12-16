import asyncio
import base64
import copy
import json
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

    def test_assessment_error_reports_gemini_detail(self):
        response = httpx.Response(429, json={"error": {"message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}})
        message = assessment._model_error_message(response)
        self.assertIn("Gemini trả HTTP 429", message)
        self.assertIn("Quota exceeded", message)
        self.assertNotIn("Kiểm tra key", message)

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
    async def run_worksheets(self, mode, *, with_materials=True, failure=None):
        profile_ids = [str(uuid4()), str(uuid4())]
        doc_id = str(uuid4())
        profiles = [{"student_profile_id": pid, "full_name": f"student-{i}", "plain_text_profile": "private-profile"} for i, pid in enumerate(profile_ids)]
        config = {"test_id": "t1", "classroom_id": str(uuid4()), "mode": mode, "debug": True,
                  "students": [{"profile_id": pid} for pid in profile_ids],
                  "documents": [{"id": doc_id}] if with_materials else []}
        calls, events, saved = [], [], []

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, sql, params): self.sql = sql
            def fetchall(self):
                if "v_student_assessment_context" in self.sql:
                    return profiles
                if "public.documents" in self.sql:
                    return [{"id": doc_id, "title": "material", "doc_type": "textbook"}]
                return [{"document_id": doc_id}]

        @contextmanager
        def connection():
            yield SimpleNamespace(cursor=Cursor)

        async def uploaded(form, key, label, pages):
            data = base64.b64encode(key.encode()).decode()
            return [{"type": "text", "text": key}, {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}]

        def retrieve(questions, hint, doc_ids, documents, cache, cancelled):
            events.append(("rag", copy.deepcopy(questions)))
            if failure == "rag":
                raise HTTPException(400, "retrieval failed")
            return [{"type": "text", "text": f"material:{questions[0]['text']}"}], []

        def save(record, metadata, run_id, position):
            saved.append((copy.deepcopy(record), metadata))
            return f"saved/student-{position}"

        def handler(request):
            payload = json.loads(request.content)
            calls.append(payload)
            name = payload["generationConfig"]["responseJsonSchema"]["title"]
            content = payload["contents"][0]["parts"]
            if name == "Assessment":
                context = json.loads(content[0]["text"])
                events.append(("grade", context))
                output = {"test_id": context["test_id"], "student_id": context["student_id"],
                          "questions": [{"question_id": "q1", "performance": {"correctness": "unknown", "completion": "incomplete"}, "errors": []}], "recommendations": []}
                finish = "MAX_TOKENS" if failure == "grade" and context["student_id"] == profile_ids[0] else "STOP"
            else:
                key = next(part["text"] for part in content if part.get("text", "").startswith("answer_"))
                index = profile_ids.index(key.removeprefix("answer_"))
                exam_key = "shared_exam" if mode == "shared" else f"exam_{profile_ids[index]}"
                self.assertEqual([base64.b64decode(part["inlineData"]["data"]).decode() for part in content if "inlineData" in part],
                                 [exam_key, key])
                events.append(("read", index))
                row = {"question_id": "q1", "part_id": "", "part_label": "Bài 1", "question_type": "written_solution",
                       "question_text": "Tính", "options": [], "selection_mark": None, "student_selection": None,
                       "student_answer": [f"student-answer-{index}"], "answer_completion": "incomplete", "reading_status": "readable"}
                output = {"readback": [] if failure == "parse" and index == 0 else [row]}
                if name == "WorksheetOutput":
                    output["questions"] = [{"id": "q1", "text": f"Bài 1: {exam_key}", "diagram_description": "", "references": []}]
                finish = "STOP"
            return httpx.Response(200, json={"candidates": [{"finishReason": finish, "content": {"parts": [{"text": json.dumps(output)}]}}],
                                            "usageMetadata": {"totalTokenCount": 10}})

        settings = SimpleNamespace(gemini_base_url="https://example.test/v1beta", gemini_api_key="test", gemini_model="test",
                                   qdrant_materials_collection="materials", nvidia_embedding_model="embed")
        client_type = httpx.AsyncClient
        with patch.object(assessment, "get_settings", return_value=settings), patch.object(assessment, "get_conn", side_effect=connection), \
             patch.object(assessment, "_uploaded_parts", side_effect=uploaded), patch.object(assessment, "_retrieved_material_parts", side_effect=retrieve), \
             patch.object(assessment, "save_result", side_effect=save), \
             patch.object(assessment.httpx, "AsyncClient", side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs)):
            result = await assessment._run_assessment({"config": json.dumps(config)}, threading.Event())
        return result, calls, events, saved

    async def test_shared_worksheet_questions_and_rag_are_reused_without_reusing_answers(self):
        result, calls, events, saved = await self.run_worksheets("shared")
        self.assertEqual([event[0] for event in events], ["read", "rag", "grade", "read", "grade"])
        self.assertEqual([call["generationConfig"]["responseJsonSchema"]["title"] for call in calls],
                         ["WorksheetOutput", "Assessment", "ReaderOutput", "Assessment"])
        self.assertEqual(len(result["results"]), 2)
        first, second = result["results"]
        self.assertEqual(first["parsed_questions"], second["parsed_questions"])
        self.assertNotEqual(first["readback"], second["readback"])
        for index in (1, 3):
            content = calls[index]["contents"][0]["parts"]
            self.assertEqual([base64.b64decode(part["inlineData"]["data"]).decode() for part in content if "inlineData" in part], ["shared_exam"])
            self.assertIn("material:Bài 1: shared_exam", [part.get("text") for part in content])
        self.assertNotIn("student-answer", json.dumps(events[1][1]))
        self.assertNotIn("private-profile", json.dumps(calls[0]))
        self.assertEqual(saved[0][1]["question_source_profile_id"], saved[1][1]["question_source_profile_id"])
        self.assertTrue(all(record["error"] is None for record in result["results"]))

    async def test_individual_worksheets_retrieve_their_own_questions(self):
        result, calls, events, saved = await self.run_worksheets("individual")
        self.assertEqual([event[0] for event in events], ["read", "rag", "grade", "read", "rag", "grade"])
        self.assertEqual(len(calls), 4)
        first, second = result["results"]
        self.assertNotEqual(first["parsed_questions"], second["parsed_questions"])
        self.assertNotEqual(saved[0][1]["question_source_profile_id"], saved[1][1]["question_source_profile_id"])

    async def test_worksheets_without_materials_skip_rag(self):
        for mode in ("shared", "individual"):
            result, calls, events, saved = await self.run_worksheets(mode, with_materials=False)
            self.assertEqual([event[0] for event in events], ["read", "grade", "read", "grade"])
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(record["error"] is None for record in result["results"]))

    async def test_invalid_first_shared_worksheet_stops_without_retry_or_replacement(self):
        result, calls, events, saved = await self.run_worksheets("shared", failure="parse")
        self.assertEqual(len(calls), 1)
        self.assertEqual([event[0] for event in events], ["read"])
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["error_type"], "AnswerReaderError")
        self.assertIn("raw_output", saved[0][0]["answer_reader"])
        self.assertTrue(result["warnings"])

    async def test_individual_parse_error_does_not_block_next_worksheet(self):
        result, calls, events, saved = await self.run_worksheets("individual", failure="parse")
        self.assertEqual(len(calls), 3)
        self.assertEqual([event[0] for event in events], ["read", "read", "rag", "grade"])
        self.assertEqual(len(result["results"]), 2)
        self.assertIsNone(result["results"][1]["error"])

    async def test_later_failures_preserve_parse_and_do_not_grade_without_selected_materials(self):
        for failure in ("rag", "grade"):
            result, calls, events, saved = await self.run_worksheets("shared", failure=failure)
            first = result["results"][0]
            self.assertTrue(first["error"])
            self.assertTrue(saved[0][0]["parsed_questions"])
            self.assertTrue(saved[0][0]["readback"])
            if failure == "rag":
                self.assertEqual(len(calls), 1)
                self.assertEqual([event[0] for event in events], ["read", "rag"])
                self.assertTrue(result["warnings"])
            else:
                self.assertEqual(len(calls), 4)
                self.assertEqual(sum(event[0] == "rag" for event in events), 1)
                self.assertIsNone(result["results"][1]["error"])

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

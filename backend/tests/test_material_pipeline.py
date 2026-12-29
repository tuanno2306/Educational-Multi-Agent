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
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.routers import vectors
from app import material_jobs
from app.assessment_results import select_question_materials
from app.routers import assessment
from app.main import app
from app.storage import SupabaseStorageService
from tests.auth_helpers import signed_in


class MaterialPipelineTests(unittest.TestCase):

    def test_rag_returns_text_only(self):
        settings = SimpleNamespace(qdrant_materials_collection="materials")
        points = [{"id": "a", "score": .9, "payload": {"modality": "text"}}, {"id": "b", "score": .8, "payload": {"modality": "image"}}, {"id": "c", "score": .7, "payload": {"modality": "text"}}]
        with patch.object(vectors, "get_settings", return_value=settings), patch.object(vectors, "embed", return_value=[[1.0]]), patch.object(vectors, "qdrant_request", return_value={"result": {"points": points}}) as query:
            hits = vectors.retrieve_materials("query", ["doc"], limit=10)
        self.assertEqual([h["node_id"] for h in hits], ["a", "c"])
        self.assertEqual([h["similarity_score"] for h in hits], [.9, .7])
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args.kwargs["json"]["filter"]["must"][1]["match"]["any"], ["text", "table_text", "manual_text"])

    def test_batch_rag_preserves_independent_queries_and_filters_images(self):
        settings = SimpleNamespace(qdrant_materials_collection="materials")
        queries = [f"query-{i}" for i in range(13)]
        embeddings = [[float(i)] for i in range(13)]
        result = [{"points": [
            {"id": f"node-{i}", "score": .8, "payload": {"modality": "text", "document_id": "doc"}},
            {"id": f"image-{i}", "payload": {"modality": "image"}},
        ]} for i in range(13)]
        with patch.object(vectors, "get_settings", return_value=settings), \
             patch.object(vectors, "embed", return_value=embeddings) as embed, \
             patch.object(vectors, "qdrant_request", return_value={"result": result}) as query:
            batches = vectors.retrieve_materials_batch(queries, ["doc"], limit=5)
        embed.assert_called_once_with(queries, "query")
        self.assertEqual([[hit["node_id"] for hit in batch] for batch in batches], [[f"node-{i}"] for i in range(13)])
        query.assert_called_once()
        self.assertEqual(query.call_args.args, ("POST", "/collections/materials/points/query/batch"))
        searches = query.call_args.kwargs["json"]["searches"]
        self.assertEqual([search["query"] for search in searches], embeddings)
        self.assertTrue(all(search["limit"] == 5 for search in searches))
        self.assertTrue(all(search["filter"]["must"][0]["match"]["any"] == ["doc"] for search in searches))

    def test_batch_rag_splits_at_embedding_limit_and_preserves_order(self):
        queries = [f"query-{i}" for i in range(53)]
        def embed(batch, input_type):
            return [[float(text.split("-")[1])] for text in batch]
        def search(method, path, json):
            return {"result": [{"points": [{"id": str(int(search["query"][0])), "payload": {"modality": "text"}}]}
                               for search in json["searches"]]}
        with patch.object(vectors, "get_settings", return_value=SimpleNamespace(qdrant_materials_collection="materials")), \
             patch.object(vectors, "embed", side_effect=embed) as embedding, \
             patch.object(vectors, "qdrant_request", side_effect=search) as query:
            batches = vectors.retrieve_materials_batch(queries, ["doc"])
        self.assertEqual([len(call.args[0]) for call in embedding.call_args_list], [40, 13])
        self.assertEqual(query.call_count, 2)
        self.assertEqual([batch[0]["node_id"] for batch in batches], [str(i) for i in range(53)])

    def test_batch_expansion_keeps_page_question_mapping(self):
        hits = [
            {"node_id": "a", "document_id": "doc", "page": 1, "for_questions": ["q1"]},
            {"node_id": "b", "document_id": "doc", "page": 1, "for_questions": ["q2"]},
            {"node_id": "c", "document_id": "doc", "page": 7, "for_questions": ["q3"]},
        ]
        points = [{"id": node, "payload": {"document_id": "doc", "page": page, "modality": "text"}}
                  for node, page in (("a", 1), ("new-1", 1), ("new-7", 7), ("foreign-page", 8))]
        with patch.object(vectors, "get_settings", return_value=SimpleNamespace(qdrant_materials_collection="materials")), \
             patch.object(vectors, "ensure_materials_collection"), \
             patch.object(vectors, "qdrant_request", return_value={"result": {"points": points}}) as query:
            expanded = vectors.expand_materials(hits, ["doc"])
        query.assert_called_once()
        self.assertEqual(query.call_args.kwargs["json"]["filter"]["must"][1]["match"]["any"], [1, 7])
        self.assertEqual([(hit["node_id"], hit["for_questions"]) for hit in expanded], [("new-1", ["q1", "q2"]), ("new-7", ["q3"])])
        self.assertEqual([hit["for_questions"] for hit in hits], [["q1", "q2"], ["q1", "q2"], ["q3"]])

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

    def test_material_selection_retains_shared_nodes_for_an_incorrect_question(self):
        document_id = uuid4()
        payload = {"document_id": str(document_id), "page": 1, "modality": "text"}
        hits = [[{**payload, "node_id": "a", "text": "Hit của q1"}],
                [{**payload, "node_id": "b", "text": "Hit của q2"}]]
        points = [{"id": "a", "payload": payload},
                  {"id": "c", "payload": {**payload, "text": "Node mở rộng"}}]
        questions = [{"id": qid, "text": qid, "diagram_description": "", "references": []} for qid in ("q1", "q2")]
        with patch.object(assessment, "retrieve_materials_batch", return_value=hits), \
             patch.object(vectors, "get_settings", return_value=SimpleNamespace(qdrant_materials_collection="materials")), \
             patch.object(vectors, "ensure_materials_collection"), \
             patch.object(vectors, "qdrant_request", return_value={"result": {"points": points}}):
            materials, _ = assessment._retrieved_material_parts(questions, "", [document_id], {
                str(document_id): {"title": "Học liệu kiểm tra", "doc_type": "textbook"},
            })
        only_q2 = select_question_materials(materials, {"q2"})
        self.assertEqual(only_q2["node_ids_by_question"], {"q2": ["a", "b", "c"]})
        self.assertEqual(list(only_q2["nodes_by_id"]), ["a", "b", "c"])
        self.assertTrue(only_q2["nodes_by_id"]["a"].endswith("Hit của q1"))
        both = select_question_materials(materials, {"q1", "q2"})
        self.assertEqual(both["node_ids_by_question"], {"q1": ["a", "b", "c"], "q2": ["a", "b", "c"]})
        self.assertEqual(both["nodes_by_id"], only_q2["nodes_by_id"])

    def test_assessment_error_reports_gemini_detail(self):
        response = httpx.Response(429, json={"error": {"message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}})
        message = assessment._model_error_message(response)
        self.assertIn("Gemini trả HTTP 429", message)
        self.assertIn("Quota exceeded", message)
        self.assertNotIn("Kiểm tra key", message)

    def test_material_is_published_after_embedding_and_storage(self):
        job = {"id": str(uuid4()), "status": "pending", "message": "", "cancel": threading.Event(), "done": threading.Event()}
        payload = SimpleNamespace(extracted_text=None, title="Reference exam", doc_type="reference", grade_level=5, topic_name=None, metadata={"library": "reference_exams"})
        settings = SimpleNamespace(embedding_model="test", qdrant_materials_collection="materials", qdrant_reference_exams_collection="reference_exams", qdrant_questions_collection="questions")
        parsed = SimpleNamespace(result=lambda: ([{"node_id": str(uuid4()), "modality": "text", "page": 1, "text": "test"},
                                                  {"node_id": str(uuid4()), "modality": "image", "page": 1, "image_bytes": b"discard"}], 1, None))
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
             patch.object(material_jobs._parser_worker, "submit", return_value=parsed), \
             patch.object(material_jobs, "_embed_passages", side_effect=embed) as embedding, \
             patch.object(material_jobs, "ensure_materials_collection") as ensure, \
             patch.object(material_jobs.storage_service, "put_object_bytes", side_effect=lambda *args: steps.append("storage")) as upload, \
             patch.object(material_jobs, "qdrant_request", side_effect=lambda *args, **kwargs: steps.append("qdrant")) as qdrant, \
             patch.object(material_jobs, "get_conn", conn):
            material_jobs._run(job, b"pdf", payload, {"filename": "test.pdf"})
        self.assertEqual(job["status"], "ready")
        self.assertEqual(steps, ["embedding", "storage", "qdrant", "database", "database"])
        self.assertEqual(published, [{"library": "reference_exams", "file_info": {"filename": "test.pdf"}}])
        self.assertEqual(indexed_in, ["reference_exams"])
        ensure.assert_called_once_with("reference_exams")
        self.assertEqual(qdrant.call_args.args, ("PUT", "/collections/reference_exams/points?wait=true"))
        embedding.assert_called_once_with(["test"])
        upload.assert_called_once_with(f"documents/{job['id']}.pdf", b"pdf", "application/pdf")
        self.assertEqual(len(qdrant.call_args.kwargs["json"]["points"]), 1)

    def test_material_upload_creates_only_a_temporary_job(self):
        with patch("app.routers.materials.inspect_upload", return_value={"filename": "test.pdf", "kind": "pdf", "page_count": 1}), \
             patch.object(material_jobs, "start", return_value="test-job") as start, \
             signed_in(app):
            response = TestClient(app).post("/api/material-jobs", data={"title": "Test", "doc_type": "reference", "grade_level": "5", "library": "reference_exams"}, files={"file": ("test.pdf", b"fake PDF", "application/pdf")})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["id"], "test-job")
        start.assert_called_once()
        self.assertEqual(start.call_args.args[1].metadata["library"], "reference_exams")

    def test_reference_exam_batch_reads_documents_once_and_preserves_each_query_top_k(self):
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

        settings = SimpleNamespace(qdrant_materials_collection="materials", qdrant_reference_exams_collection="reference_exams", qdrant_questions_collection="questions", embedding_model="test")
        points = [
            {"id": "a", "score": .9, "payload": {"document_id": str(exam_id), "modality": "text", "text": "Cộng hai phân số", "page": 2}},
            {"id": "image", "score": .8, "payload": {"document_id": str(exam_id), "modality": "image"}},
            {"id": "b", "score": .7, "payload": {"document_id": str(other_id), "modality": "text", "text": "Ngoài kho"}},
        ]
        queries = ["phân số", "đổi đơn vị", "hình học", "số thập phân"]
        batches = [{"points": [{**point, "id": point["id"] + str(i), "payload": {
            **point["payload"], "text": f"Nội dung {i}",
        }} for point in points]} for i in range(len(queries))]
        with patch.object(vectors, "get_settings", return_value=settings), \
             patch.object(vectors, "get_conn", conn), \
             patch.object(vectors, "embed", return_value=[[float(i)] for i in range(len(queries))]) as embed, \
             patch.object(vectors, "qdrant_request", return_value={"result": batches}) as query:
            items = vectors.retrieve_reference_exams_batch(queries, grade_level=4, top_k=10)
        self.assertEqual(items, [[{
            "node_id": f"a{i}", "document_id": str(exam_id), "title": "Đề ôn", "storage_path": "documents/exam.pdf",
            "grade_level": 4, "page": 2, "text": f"Nội dung {i}", "similarity_score": .9,
        }] for i in range(len(queries))])
        self.assertEqual(len(sql_calls), 1)
        self.assertIn("d.metadata->>'library' = 'reference_exams' AND i.status = 'ready'", sql_calls[0][0])
        self.assertIn("AND d.grade_level = %s", sql_calls[0][0])
        self.assertEqual(sql_calls[0][1], ["reference_exams", "test", 4])
        embed.assert_called_once_with(queries, "query")
        searches = query.call_args.kwargs["json"]["searches"]
        self.assertEqual(len(searches), 4)
        self.assertTrue(all(search["limit"] == 10 for search in searches))
        self.assertTrue(all(search["filter"]["must"][0]["match"]["any"] == [str(exam_id)] for search in searches))
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args.args, ("POST", "/collections/reference_exams/points/query/batch"))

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
             patch.object(vectors, "_embed_passages", return_value=[[1.0]]), \
             patch.object(vectors, "qdrant_request", side_effect=qdrant):
            vectors._finish_index(document_id, doc, {}, nodes, 1, None, SimpleNamespace(embedding_model="test"), "reference_exams", "materials")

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
        settings = SimpleNamespace(embedding_model="test", qdrant_materials_collection="materials")
        parsed = SimpleNamespace(result=lambda: ([{"node_id": str(uuid4()), "modality": "text", "page": 1, "text": "test"}], 1, None))
        def upload(*args): event.set()
        with patch.object(material_jobs, "get_settings", return_value=settings), \
             patch.object(material_jobs._parser_worker, "submit", return_value=parsed), \
             patch.object(material_jobs, "_embed_passages", return_value=[[1.0]]), \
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

    def test_embedding_batches_only_text_and_keeps_search_batch_size_forty(self):
        nodes = ([{"modality": "text", "text": "x"}] * 16) + ([{"modality": "image", "image_bytes": b"x"}] * 34) + ([{"modality": "table_text", "text": "y"}] * 40)
        batches = list(vectors._embedding_batches(nodes))
        flattened = [node for _, _, _, batch in batches for node in batch]
        self.assertEqual(flattened, [node for node in nodes if "image_bytes" not in node])
        self.assertEqual([len(batch) for _, _, _, batch in batches], [40, 16])

    def test_passage_indexing_uses_gemini_adapter(self):
        with patch.object(vectors, "embed_texts", return_value=[[1.0]]) as local, patch.object(vectors.httpx, "post") as remote:
            self.assertEqual(vectors._embed_passages(["Nội dung toán lớp 5"]), [[1.0]])
        local.assert_called_once_with(["Nội dung toán lớp 5"], "passage")
        remote.assert_not_called()

    def test_embedding_adapter_failure_is_reported(self):
        with patch.object(vectors, "embed_texts", side_effect=RuntimeError("test encoder failure")) as local:
            with self.assertRaises(HTTPException) as error:
                vectors._embed_passages(["secret document text"])
        self.assertEqual(error.exception.status_code, 503)
        self.assertIn("Gemini embedding", error.exception.detail)
        self.assertNotIn("secret document text", error.exception.detail)
        self.assertEqual(local.call_count, 1)

    def test_parser_overlaps_embedding_without_running_twice(self):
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

        settings = SimpleNamespace(qdrant_materials_collection="materials", embedding_model="test")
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
    async def run_worksheets(self, mode, *, with_materials=True, failure=None, planning=False, incorrect_students=(), use_answer_key=False):
        profile_ids = [str(uuid4()), str(uuid4())]
        doc_id = str(uuid4())
        profiles = [{"student_profile_id": pid, "full_name": f"student-{i}", "grade_level": 5, "plain_text_profile": "private-profile"} for i, pid in enumerate(profile_ids)]
        config = {"test_id": "t1", "classroom_id": str(uuid4()), "mode": mode, "debug": True,
                  "students": [{"profile_id": pid} for pid in profile_ids],
                  "documents": [{"id": doc_id}] if with_materials else []}
        if use_answer_key:
            config["use_answer_key"] = True
        if planning:
            for student, counts in zip(config["students"], ((1, 0, 1, 0), (0, 2, 0, 1))):
                student["practice_config"] = dict(zip(("multiple_choice", "fill_blank", "short_answer", "written"), counts))
        elif incorrect_students:
            for student in config["students"]:
                student["practice_config"] = {"multiple_choice": 0, "written": 0}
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

        def retrieve(questions, hint, doc_ids, documents, cancelled):
            events.append(("rag", copy.deepcopy(questions)))
            if failure == "rag":
                raise HTTPException(400, "retrieval failed")
            return {"node_ids_by_question": {"q1": ["a"]}, "nodes_by_id": {"a": f"material:{questions[0]['text']}"}}, []

        def save(record, metadata, run_id, position, *, incorrect_question_materials=None):
            saved.append((copy.deepcopy(record), metadata, incorrect_question_materials))
            return f"saved/student-{position}"

        def handler(request):
            payload = json.loads(request.content)
            calls.append(payload)
            name = payload["generationConfig"]["responseJsonSchema"]["title"]
            content = payload["contents"][0]["parts"]
            if name == "QuestionResult":
                context = json.loads(content[0]["text"])
                events.append(("grade", context))
                self.assertNotIn("private-profile", json.dumps(payload))
                student_answers = [answer for row in context["student_readback"] for answer in row["student_answer"]]
                correctness = "correct" if incorrect_students else "unknown"
                if planning or any(answer in incorrect_students for answer in student_answers):
                    correctness = "incorrect"
                output = {"performance": {"correctness": correctness, "completion": "incomplete"}, "errors": []}
                first_student = student_answers == ["student-answer-0"]
                finish = "length" if failure == "grade" and first_student else "stop"
            elif name == "RecommendationOutput":
                context = json.loads(content[0]["text"])
                events.append(("recommend", context))
                output = {"recommendations": []}
                if planning:
                    self.assertEqual(context["learning_profile"]["plain_text_profile"], "private-profile")
                    slot = {"target_question_ids": ["q1"], "learning_objective": "Củng cố phép tính", "difficulty": "foundation", "difficulty_reason": "Theo hồ sơ", "support": "Gợi ý từng bước"}
                    output.update(recommendations=[{"target_question_ids": ["q1"], "recommend_type": "scaffolding", "reason": "Chưa hoàn tất", "recommendation": "Luyện từng bước"}],
                                  generation_plan={kind: [slot] * count for kind, count in context["practice_config"].items()})
                finish = "stop"
            else:
                key = next(part["text"] for part in content if part.get("text", "").startswith("answer_"))
                index = profile_ids.index(key.removeprefix("answer_"))
                exam_key = "shared_exam" if mode == "shared" else f"exam_{profile_ids[index]}"
                images = [base64.b64decode(part["inlineData"]["data"]).decode()
                          for part in content if "inlineData" in part]
                key_file = "shared_answer_key" if mode == "shared" else f"answer_key_{profile_ids[index]}"
                self.assertEqual(images, [exam_key, key, *([key_file] if use_answer_key else [])])
                events.append(("read", index))
                row = {"question_id": "q1", "part_id": "", "part_label": "Bài 1", "question_type": "written_solution",
                       "question_text": "Tính", "options": [], "selection_mark": None, "student_selection": None,
                       "student_answer": [f"student-answer-{index}"], "answer_completion": "incomplete", "reading_status": "readable"}
                if use_answer_key:
                    row["reference_answer"] = [f"reference:{key_file}"]
                invalid_worksheet = failure == "parse" and index == 0
                output = {"readback": [] if invalid_worksheet else [row]}
                if name in ("WorksheetOutput", "AnswerKeyWorksheetOutput") and not invalid_worksheet:
                    output["questions"] = [{"id": "q1", "text": f"Bài 1: {exam_key}", "diagram_description": "", "references": [], "source_pages": []}]
                finish = "stop"
            return httpx.Response(200, json={"candidates": [{"finishReason": {"stop": "STOP", "length": "MAX_TOKENS"}.get(finish, finish), "content": {"parts": [{"text": json.dumps(output)}]}}],
                                            "usageMetadata": {"totalTokenCount": 10}})

        settings = SimpleNamespace(gemini_base_url="https://example.test/v1", gemini_api_key="test", assessment_model="test", assessment_concurrency=3,
                                   qdrant_materials_collection="materials", embedding_model="embed")
        client_type = httpx.AsyncClient
        with patch.object(assessment, "get_settings", return_value=settings), patch.object(assessment, "get_conn", side_effect=connection), \
             patch.object(assessment, "_uploaded_parts", side_effect=uploaded), patch.object(assessment, "_retrieved_material_parts", side_effect=retrieve), \
             patch.object(assessment, "save_result", side_effect=save), \
             patch.object(assessment, "save_assessment", side_effect=lambda *args, **kwargs: uuid4()), \
             patch.object(assessment, "save_processing_report"), \
             patch("app.agents.gemini._reserve_request", new_callable=AsyncMock), \
             patch.object(assessment.httpx, "AsyncClient", side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs)):
            result = await assessment._run_assessment({"config": json.dumps(config)}, threading.Event())
        return result, calls, events, saved

    async def test_optional_answer_key_rejoins_existing_plan_without_extra_model_calls(self):
        from app.agents.assessment_baseline import Assessment, ASSESSMENT_WITH_ANSWER_KEY_INSTRUCTION

        for mode in ("shared", "individual"):
            with self.subTest(mode=mode):
                result, calls, events, saved = await self.run_worksheets(mode, planning=True, use_answer_key=True)
                self.assertEqual(len(calls), 6)  # Same reader + grade + recommendation/plan per student.
                self.assertEqual(calls[0]["generationConfig"]["responseJsonSchema"]["title"], "AnswerKeyWorksheetOutput")
                self.assertEqual(calls[3]["generationConfig"]["responseJsonSchema"]["title"],
                                 "AnswerKeyReaderOutput" if mode == "shared" else "AnswerKeyWorksheetOutput")
                for index, record in enumerate(result["results"]):
                    self.assertIsNone(record["error"])
                    self.assertEqual(record["grading_mode"], "answer_key")
                    self.assertEqual(record["readback"][0]["student_answer"], [f"student-answer-{index}"])
                    self.assertTrue(record["readback"][0]["reference_answer"])
                    grade_call = calls[index * 3 + 1]
                    self.assertEqual(grade_call["systemInstruction"]["parts"][0]["text"], ASSESSMENT_WITH_ANSWER_KEY_INSTRUCTION)
                    context = json.loads(grade_call["contents"][0]["parts"][0]["text"])
                    self.assertEqual(context["student_readback"], record["readback"])
                    self.assertNotIn("reference_answer", json.dumps(record["parsed_questions"]))
                    self.assertNotIn("reference_answer", json.dumps(events[1][1]))  # RAG still uses only questions.
                    self.assertEqual(Assessment.model_validate(record["assessment"]).model_dump(), record["assessment"])
                    self.assertEqual({kind: len(slots) for kind, slots in record["generation_plan"].items()}, record["practice_config"])
                    self.assertEqual(saved[index][0]["readback"], record["readback"])
                if mode == "shared":
                    self.assertEqual(result["results"][0]["readback"][0]["reference_answer"], result["results"][1]["readback"][0]["reference_answer"])
                else:
                    self.assertNotEqual(result["results"][0]["readback"][0]["reference_answer"], result["results"][1]["readback"][0]["reference_answer"])

    async def test_each_student_has_a_separate_whole_paper_plan_and_profile_snapshot(self):
        result, calls, events, saved = await self.run_worksheets("shared", planning=True)
        self.assertEqual(len(calls), 6)  # reader + one grade + one summary/plan per student
        first, second = result["results"]
        for record in (first, second):
            self.assertIsNone(record["error"])
            self.assertEqual({kind: len(slots) for kind, slots in record["generation_plan"].items()}, record["practice_config"])
            self.assertEqual(record["learning_profile"]["plain_text_profile"], "private-profile")
        self.assertNotEqual(first["practice_config"], second["practice_config"])
        self.assertNotEqual(saved[0][0]["generation_plan"], saved[1][0]["generation_plan"])

    async def test_shared_worksheet_questions_and_rag_are_reused_without_reusing_answers(self):
        result, calls, events, saved = await self.run_worksheets("shared", incorrect_students=("student-answer-1",))
        self.assertEqual([event[0] for event in events], ["read", "rag", "grade", "recommend", "read", "grade", "recommend"])
        self.assertEqual([call["generationConfig"]["responseJsonSchema"]["title"] for call in calls],
                         ["WorksheetOutput", "QuestionResult", "RecommendationOutput", "ReaderOutput", "QuestionResult", "RecommendationOutput"])
        self.assertEqual(len(result["results"]), 2)
        first, second = result["results"]
        self.assertEqual(first["parsed_questions"], second["parsed_questions"])
        self.assertNotEqual(first["readback"], second["readback"])
        for index in (1, 4):
            content = calls[index]["contents"][0]["parts"]
            self.assertEqual([base64.b64decode(part["inlineData"]["data"]).decode() for part in content if "inlineData" in part], ["shared_exam"])
            self.assertIn("material:Bài 1: shared_exam", [part.get("text") for part in content])
        self.assertNotIn("student-answer", json.dumps(events[1][1]))
        self.assertNotIn("private-profile", json.dumps(calls[0]))
        self.assertEqual(saved[0][1]["question_source_profile_id"], saved[1][1]["question_source_profile_id"])
        self.assertEqual(saved[0][2], {"node_ids_by_question": {}, "nodes_by_id": {}})
        self.assertEqual(saved[1][2], {"node_ids_by_question": {"q1": ["a"]}, "nodes_by_id": {"a": "material:Bài 1: shared_exam"}})
        self.assertTrue(all(record["error"] is None for record in result["results"]))

    async def test_individual_worksheets_retrieve_their_own_questions(self):
        result, calls, events, saved = await self.run_worksheets("individual")
        self.assertEqual([event[0] for event in events], ["read", "rag", "grade", "recommend", "read", "rag", "grade", "recommend"])
        self.assertEqual(len(calls), 6)
        first, second = result["results"]
        self.assertNotEqual(first["parsed_questions"], second["parsed_questions"])
        self.assertNotEqual(saved[0][1]["question_source_profile_id"], saved[1][1]["question_source_profile_id"])

    async def test_worksheets_without_materials_skip_rag(self):
        for mode in ("shared", "individual"):
            result, calls, events, saved = await self.run_worksheets(mode, with_materials=False)
            self.assertEqual([event[0] for event in events], ["read", "grade", "recommend", "read", "grade", "recommend"])
            self.assertEqual(len(calls), 6)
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
        self.assertEqual(len(calls), 4)
        self.assertEqual([event[0] for event in events], ["read", "read", "rag", "grade", "recommend"])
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
                self.assertEqual(len(calls), 5)
                self.assertEqual(sum(event[0] == "rag" for event in events), 1)
                self.assertIsNone(result["results"][1]["error"])

    async def test_disconnect_cancels_the_assessment_task(self):
        event = asyncio.Event()

        async def run(_form, cancelled, **_kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                if cancelled.is_set():
                    event.set()

        class Request:
            async def form(self): return {}
            async def is_disconnected(self): return True

        with patch.object(assessment, "_check_classroom_access"), \
             patch.object(assessment, "_run_assessment", side_effect=run):
            with self.assertRaises(HTTPException) as error:
                await assessment.run_assessment(Request(), user=SimpleNamespace(id=uuid4(), role="teacher"))
        self.assertEqual(error.exception.status_code, 499)
        self.assertTrue(event.is_set())


if __name__ == "__main__":
    unittest.main()

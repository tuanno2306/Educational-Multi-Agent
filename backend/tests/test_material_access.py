from contextlib import contextmanager
import threading
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth, material_jobs
from app.main import create_app
from app.routers import materials as materials_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class MaterialAccessTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, materials_router, material_jobs):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self._job_ids: list[str] = []
        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_users()

    def _clean_data(self) -> None:
        with material_jobs._lock:
            for jid in self._job_ids:
                material_jobs._jobs.pop(jid, None)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.document_indexes")
            cur.execute("DELETE FROM public.documents")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_users(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            def add_user(username: str, full_name: str, role: str) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                    VALUES (%s, %s, %s, %s, false)
                    RETURNING id
                    """,
                    (username, pw_hash, full_name, role),
                )
                return cur.fetchone()["id"]

            self.teacher1 = add_user("gv.hl1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.hl2", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.hl", "Quản trị viên", "admin")
            conn.commit()

    def _insert_doc(
        self, title: str, uploaded_by: UUID | None, *, status: str = "ready"
    ) -> UUID:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.documents (title, doc_type, grade_level, storage_path, metadata, uploaded_by)
                VALUES (%s, 'syllabus', 6, %s, '{"library":"materials"}'::jsonb, %s)
                RETURNING id
                """,
                (title, f"documents/{uuid4()}.pdf", uploaded_by),
            )
            doc_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model, chunk_count)
                VALUES (%s, %s, 'learning_materials_gemini', 'gemini-embedding-2', 3)
                """,
                (doc_id, status),
            )
            conn.commit()
            return doc_id

    def test_create_document_and_material_job_record_uploaded_by(self):
        with patch.object(materials_router, "_enqueue_document") as enqueue, \
             signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self.client.post(
                "/api/documents",
                json={
                    "title": "Đề cương Toán 6",
                    "doc_type": "syllabus",
                    "grade_level": 6,
                    "storage_path": "documents/toan6.pdf",
                },
            )
        self.assertEqual(resp.status_code, 201, resp.text)
        doc_id = resp.json()["id"]
        enqueue.assert_called_once()

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT uploaded_by FROM public.documents WHERE id = %s", (doc_id,))
            self.assertEqual(cur.fetchone()["uploaded_by"], self.teacher1)

        with patch("app.routers.materials.inspect_upload", return_value={"filename": "a.pdf", "kind": "pdf", "page_count": 1}), \
             patch.object(material_jobs, "start", return_value=str(uuid4())) as start_mock, \
             signed_in(self.app, role="teacher", user_id=self.teacher1):
            job_resp = self.client.post(
                "/api/material-jobs",
                data={"title": "Tài liệu nền", "doc_type": "syllabus", "grade_level": "6", "library": "materials"},
                files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")},
            )
        self.assertEqual(job_resp.status_code, 202, job_resp.text)
        self.assertEqual(start_mock.call_args.kwargs["owner_id"], self.teacher1)

        job = {
            "id": str(uuid4()),
            "owner_id": self.teacher2,
            "status": "pending",
            "message": "",
            "cancel": threading.Event(),
            "done": threading.Event(),
        }
        payload = SimpleNamespace(
            extracted_text=None,
            title="Học liệu từ job",
            doc_type="syllabus",
            grade_level=6,
            topic_name=None,
            metadata={"library": "materials"},
        )
        settings = SimpleNamespace(
            embedding_model="gemini-embedding-2",
            qdrant_materials_collection="learning_materials_gemini",
            qdrant_reference_exams_collection="reference_exams_gemini",
            qdrant_questions_collection="question_dataset_gemini",
        )
        parsed = SimpleNamespace(
            result=lambda: ([{"node_id": str(uuid4()), "modality": "text", "page": 1, "text": "nội dung"}], 1, None)
        )
        with patch.object(material_jobs, "get_settings", return_value=settings), \
             patch.object(material_jobs._parser_worker, "submit", return_value=parsed), \
             patch.object(material_jobs, "_embed_passages", return_value=[[0.1]]), \
             patch.object(material_jobs, "ensure_materials_collection"), \
             patch.object(material_jobs.storage_service, "put_object_bytes"), \
             patch.object(material_jobs, "qdrant_request"):
            material_jobs._run(job, b"%PDF-1.4", payload, {"filename": "a.pdf"})

        self.assertEqual(job["status"], "ready")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT uploaded_by FROM public.documents WHERE id = %s", (job["id"],))
            self.assertEqual(cur.fetchone()["uploaded_by"], self.teacher2)

    def test_list_documents_exposes_uploader_name_and_can_manage(self):
        doc_t1 = self._insert_doc("Tài liệu GV1", self.teacher1)
        doc_t2 = self._insert_doc("Tài liệu GV2", self.teacher2)
        doc_old = self._insert_doc("Tài liệu cũ", None)

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r1 = self.client.get("/api/documents")
        self.assertEqual(r1.status_code, 200)
        by_id_1 = {item["id"]: item for item in r1.json()["items"]}
        self.assertEqual(set(by_id_1.keys()), {str(doc_t1), str(doc_t2), str(doc_old)})
        self.assertEqual(by_id_1[str(doc_t1)]["uploaded_by_name"], "Giáo viên Một")
        self.assertTrue(by_id_1[str(doc_t1)]["can_manage"])
        self.assertEqual(by_id_1[str(doc_t2)]["uploaded_by_name"], "Giáo viên Hai")
        self.assertFalse(by_id_1[str(doc_t2)]["can_manage"])
        self.assertIsNone(by_id_1[str(doc_old)]["uploaded_by_name"])
        self.assertFalse(by_id_1[str(doc_old)]["can_manage"])

        with signed_in(self.app, role="admin", user_id=self.admin):
            ra = self.client.get("/api/documents")
        self.assertEqual(ra.status_code, 200)
        self.assertTrue(all(item["can_manage"] for item in ra.json()["items"]))

    def test_delete_and_retry_index_reject_unauthorized_before_qdrant_or_storage(self):
        doc_t1 = self._insert_doc("Tài liệu GV1", self.teacher1, status="failed")
        doc_old = self._insert_doc("Tài liệu cũ", None, status="failed")

        with patch.object(materials_router, "qdrant_request", return_value={"result": {"collections": []}}) as qdrant, \
             patch.object(materials_router, "delete_document_points") as del_points, \
             patch.object(materials_router.storage_service, "delete_material_objects") as del_storage, \
             patch.object(materials_router, "_enqueue_document") as enqueue:

            with signed_in(self.app, role="teacher", user_id=self.teacher2):
                r_del = self.client.delete(f"/api/documents/{doc_t1}")
                self.assertEqual(r_del.status_code, 403)
                self.assertEqual(r_del.json()["detail"], materials_router.DOCUMENT_FORBIDDEN_DETAIL)

                r_retry = self.client.post(f"/api/documents/{doc_t1}/retry-index")
                self.assertEqual(r_retry.status_code, 403)
                self.assertEqual(r_retry.json()["detail"], materials_router.DOCUMENT_FORBIDDEN_DETAIL)

            with signed_in(self.app, role="teacher", user_id=self.teacher1):
                self.assertEqual(self.client.delete(f"/api/documents/{doc_old}").status_code, 403)
                self.assertEqual(self.client.post(f"/api/documents/{doc_old}/retry-index").status_code, 403)

            qdrant.assert_not_called()
            del_points.assert_not_called()
            del_storage.assert_not_called()
            enqueue.assert_not_called()

            with signed_in(self.app, role="teacher", user_id=self.teacher1):
                self.assertEqual(self.client.post(f"/api/documents/{doc_t1}/retry-index").status_code, 202)
            enqueue.assert_called_once_with(doc_t1)

            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("UPDATE public.document_indexes SET status = 'ready' WHERE document_id = %s", (doc_t1,))
                conn.commit()
            with signed_in(self.app, role="teacher", user_id=self.teacher1):
                self.assertEqual(self.client.delete(f"/api/documents/{doc_t1}").status_code, 200)

            with signed_in(self.app, role="admin", user_id=self.admin):
                self.assertEqual(self.client.post(f"/api/documents/{doc_old}/retry-index").status_code, 202)
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("UPDATE public.document_indexes SET status = 'ready' WHERE document_id = %s", (doc_old,))
                conn.commit()
            with signed_in(self.app, role="admin", user_id=self.admin):
                self.assertEqual(self.client.delete(f"/api/documents/{doc_old}").status_code, 200)

    def test_material_jobs_access_control_and_owner_id_hidden(self):
        job_id = str(uuid4())
        self._job_ids.append(job_id)
        job = {
            "id": job_id,
            "owner_id": self.teacher1,
            "status": "indexing",
            "message": "Đang xử lý",
            "cancel": threading.Event(),
            "done": threading.Event(),
        }
        with material_jobs._lock:
            material_jobs._jobs[job_id] = job

        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(self.client.get(f"/api/material-jobs/{job_id}").status_code, 404)
            self.assertEqual(self.client.post(f"/api/material-jobs/{job_id}/cancel").status_code, 404)
            self.assertFalse(job["cancel"].is_set())

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r_owner = self.client.get(f"/api/material-jobs/{job_id}")
            self.assertEqual(r_owner.status_code, 200)
            self.assertNotIn("owner_id", r_owner.json())

        with signed_in(self.app, role="admin", user_id=self.admin):
            r_admin = self.client.get(f"/api/material-jobs/{job_id}")
            self.assertEqual(r_admin.status_code, 200)
            self.assertNotIn("owner_id", r_admin.json())

            r_cancel = self.client.post(f"/api/material-jobs/{job_id}/cancel")
            self.assertEqual(r_cancel.status_code, 200)
            self.assertTrue(job["cancel"].is_set())

        internal = material_jobs.get(job_id)
        self.assertIsNotNone(internal)
        self.assertNotIn("owner_id", internal)

    def test_files_upload_restricted_to_documents_folder_and_pdf(self):
        with patch("app.routers.materials.inspect_upload", return_value={"filename": "ok.pdf", "kind": "pdf", "page_count": 1}), \
             patch.object(materials_router.storage_service, "upload_bytes", return_value={"storage_path": "documents/ok.pdf"}) as upload, \
             signed_in(self.app, role="teacher", user_id=self.teacher1):
            for folder in ("materials", "submissions", "../documents"):
                r = self.client.post(
                    "/api/files/upload",
                    data={"folder": folder},
                    files={"file": ("ok.pdf", b"%PDF-1.4", "application/pdf")},
                )
                self.assertEqual(r.status_code, 400)

            r_img = self.client.post(
                "/api/files/upload",
                data={"folder": "documents"},
                files={"file": ("anh.png", b"pngdata", "image/png")},
            )
            self.assertEqual(r_img.status_code, 400)
            upload.assert_not_called()

            r_ok = self.client.post(
                "/api/files/upload",
                data={"folder": "documents"},
                files={"file": ("ok.pdf", b"%PDF-1.4", "application/pdf")},
            )
            self.assertEqual(r_ok.status_code, 200)
            upload.assert_called_once()

    def test_get_file_restricts_prefixes_blocks_traversal_and_sets_nosniff(self):
        with patch.object(
            materials_router.storage_service,
            "get_object_bytes",
            return_value=(b"%PDF-1.4", "application/pdf"),
        ) as get_bytes, signed_in(self.app, role="teacher", user_id=self.teacher1):
            for bad_key in (
                "submissions/bai1.pdf",
                "other/a.pdf",
                "documents/",
                "documents//a.pdf",
                "documents/%2e/a.pdf",
                "documents/%2e%2e/submissions/a.pdf",
                "materials/doc/%2e%2e/secret.pdf",
                "documents/a%5cb.pdf",
            ):
                r = self.client.get(f"/api/files/{bad_key}")
                self.assertEqual(r.status_code, 404, f"Expected 404 for {bad_key}, got {r.status_code}")
            get_bytes.assert_not_called()

            for ok_key in ("documents/doc1.pdf", "materials/doc1/regions/crop.png"):
                r_ok = self.client.get(f"/api/files/{ok_key}")
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(get_bytes.call_count, 2)

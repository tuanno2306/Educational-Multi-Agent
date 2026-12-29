from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import io
import json
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from PIL import Image
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pypdf import PdfWriter

from app import auth, paper_upload
from app.config import get_settings
from app.main import create_app
from app.routers import assignments as assignments_router
from app.routers import materials as materials_router
from app.routers import student as student_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


def _pdf_bytes(pages: int = 2, *, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for i in range(pages):
        writer.add_blank_page(width=300 + i * 10, height=400)
    if password is not None:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 120), (40, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted_calls: list[list[str]] = []

    def put_object_bytes(self, object_key: str, data: bytes, content_type: str = "application/pdf") -> None:
        _ = content_type
        self.objects[object_key] = data

    def get_object_bytes(self, object_key: str) -> tuple[bytes, str]:
        if object_key not in self.objects:
            raise FileNotFoundError(object_key)
        return self.objects[object_key], "application/pdf"

    def delete_objects(self, keys: list[str]) -> None:
        self.deleted_calls.append(list(keys))
        for key in keys:
            self.objects.pop(key, None)


class ExamAssignmentsTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        self.fake_storage = FakeStorage()
        for target in (auth, assignments_router, student_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)
        for target in (assignments_router, student_router):
            p = patch.object(target, "storage_service", self.fake_storage)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_fixtures()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.submissions")
            cur.execute("DELETE FROM public.assignments")
            cur.execute("DELETE FROM public.document_indexes")
            cur.execute("DELETE FROM public.documents")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_fixtures(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            def add_user(username: str, full_name: str, role: str, student_id: UUID | None = None) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.users
                      (username, password_hash, full_name, role, student_id, must_change_password)
                    VALUES (%s, %s, %s, %s, %s, false)
                    RETURNING id
                    """,
                    (username, pw_hash, full_name, role, student_id),
                )
                return cur.fetchone()["id"]

            def add_classroom(teacher_id: UUID | None, name: str) -> UUID:
                cur.execute(
                    "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, %s, 6) RETURNING id",
                    (teacher_id, name),
                )
                return cur.fetchone()["id"]

            def add_student(classroom_id: UUID, full_name: str, *, active: bool = True) -> UUID:
                cur.execute(
                    """
                    INSERT INTO public.students (classroom_id, full_name, grade_level, is_active)
                    VALUES (%s, %s, 6, %s)
                    RETURNING id
                    """,
                    (classroom_id, full_name, active),
                )
                return cur.fetchone()["id"]

            self.teacher1 = add_user("gv.exam1", "Giáo viên Một", "teacher")
            self.teacher2 = add_user("gv.exam2", "Giáo viên Hai", "teacher")
            self.admin = add_user("admin.exam", "Quản trị", "admin")

            self.class1 = add_classroom(self.teacher1, "Lớp 6A")
            self.class_empty = add_classroom(self.teacher1, "Lớp trống")
            self.class2 = add_classroom(self.teacher2, "Lớp 6B")

            self.stu_a = add_student(self.class1, "Nguyễn Văn An")
            self.stu_b = add_student(self.class1, "Trần Thị Bình")
            self.stu_inactive = add_student(self.class1, "Lê Đã Nghỉ", active=False)
            self.stu_other_class = add_student(self.class2, "Phạm Lớp Khác")
            add_student(self.class_empty, "Hoàng Nghỉ Học", active=False)

            self.user_stu_a = add_user("hs.exama", "Nguyễn Văn An", "student", student_id=self.stu_a)
            self.user_stu_b = add_user("hs.examb", "Trần Thị Bình", "student", student_id=self.stu_b)
            self.user_stu_other = add_user("hs.examc", "Phạm Lớp Khác", "student", student_id=self.stu_other_class)
            conn.commit()

    def _add_document(
        self,
        *,
        library: str = "materials",
        index_status: str = "ready",
        embedding_model: str | None = None,
    ) -> UUID:
        settings = get_settings()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.documents (title, doc_type, grade_level, storage_path, metadata, uploaded_by)
                VALUES ('SGK Toán 6', 'textbook', 6, 'documents/sgk.pdf', %s::jsonb, %s)
                RETURNING id
                """,
                (Jsonb({"library": library}), self.teacher1),
            )
            doc_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    doc_id,
                    index_status,
                    settings.qdrant_materials_collection,
                    embedding_model or settings.embedding_model,
                ),
            )
            conn.commit()
        return doc_id

    def _post_exam(
        self,
        config_obj: object,
        *,
        exam_bytes: bytes | None = None,
        answer_key_bytes: bytes | None = None,
        exam_name: str = "de.pdf",
        answer_name: str = "dap-an.pdf",
        raw_config: str | None = None,
    ):
        files = {}
        if exam_bytes is not None:
            files["exam"] = (exam_name, exam_bytes, "application/pdf")
        if answer_key_bytes is not None:
            files["answer_key"] = (answer_name, answer_key_bytes, "application/pdf")
        payload = raw_config if raw_config is not None else json.dumps(config_obj)
        return self.client.post("/api/assignments/exam", data={"config": payload}, files=files)

    def test_assign_exam_defaults_files_permissions_and_student_isolation(self):
        doc_ready = self._add_document(library="materials", index_status="ready")
        exam_pdf = _pdf_bytes(2)
        key_pdf = _pdf_bytes(1)
        due_future = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self._post_exam(
                {
                    "classroom_id": str(self.class1),
                    "title": "  Kiểm tra giữa kỳ  ",
                    "instructions": "  Làm ra giấy và chụp ảnh  ",
                    "due_at": due_future,
                    "document_ids": [str(doc_ready), str(doc_ready)],
                },
                exam_bytes=exam_pdf,
                answer_key_bytes=key_pdf,
            )
            self.assertEqual(resp.status_code, 201, resp.text)
            body = resp.json()
            asg_id = body["id"]
            self.assertEqual(body["kind"], "exam")
            self.assertEqual(body["title"], "Kiểm tra giữa kỳ")
            self.assertEqual(body["instructions"], "Làm ra giấy và chụp ảnh")
            self.assertTrue(body["has_exam_file"])
            self.assertTrue(body["has_answer_key"])
            self.assertNotIn("exam_key", body)
            self.assertNotIn("answer_key_key", body)

            # Mặc định giao cho mọi học sinh đang hoạt động của lớp (không giao cho học sinh đã nghỉ).
            assigned_sids = {sub["student_id"] for sub in body["submissions"]}
            self.assertEqual(assigned_sids, {str(self.stu_a), str(self.stu_b)})
            sub_a_id = next(sub["id"] for sub in body["submissions"] if sub["student_id"] == str(self.stu_a))

            exam_key = f"assignments/{asg_id}/exam.pdf"
            answer_key = f"assignments/{asg_id}/answer-key.pdf"
            self.assertEqual(self.fake_storage.objects.get(exam_key), exam_pdf)
            self.assertEqual(self.fake_storage.objects.get(answer_key), key_pdf)

            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT document_ids FROM public.assignments WHERE id = %s", (asg_id,))
                self.assertEqual(cur.fetchone()["document_ids"], [doc_ready])

            # Danh sách và chi tiết bài giao có has_exam_file, has_answer_key, không lộ khóa lưu trữ.
            r_list = self.client.get(f"/api/assignments?classroom_id={self.class1}")
            self.assertEqual(r_list.status_code, 200)
            list_item = next(item for item in r_list.json()["items"] if item["id"] == asg_id)
            self.assertTrue(list_item["has_exam_file"])
            self.assertTrue(list_item["has_answer_key"])
            self.assertNotIn("exam_key", r_list.text)
            self.assertNotIn("answer_key_key", r_list.text)

            r_detail = self.client.get(f"/api/assignments/{asg_id}")
            self.assertEqual(r_detail.status_code, 200)
            self.assertTrue(r_detail.json()["has_exam_file"])
            self.assertTrue(r_detail.json()["has_answer_key"])
            self.assertNotIn(exam_key, r_detail.text)
            self.assertNotIn(answer_key, r_detail.text)

            # Giáo viên lớp mở được đề và đáp án đúng header.
            for endpoint, expected_bytes in (
                (f"/api/assignments/{asg_id}/exam", exam_pdf),
                (f"/api/assignments/{asg_id}/answer-key", key_pdf),
            ):
                r_file = self.client.get(endpoint)
                self.assertEqual(r_file.status_code, 200)
                self.assertEqual(r_file.headers.get("content-type"), "application/pdf")
                self.assertEqual(r_file.headers.get("content-disposition"), "inline")
                self.assertEqual(r_file.headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(r_file.headers.get("cache-control"), "private, no-store")
                self.assertEqual(r_file.content, expected_bytes)

            # Endpoint POST /{id}/publish vẫn hoạt động bình thường.
            r_pub = self.client.post(f"/api/assignments/{asg_id}/publish")
            self.assertEqual(r_pub.status_code, 200)
            self.assertEqual(r_pub.json(), {"published": 0, "skipped": []})

        # Admin mở được cả đề và đáp án.
        with signed_in(self.app, role="admin", user_id=self.admin):
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}/exam").status_code, 200)
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}/answer-key").status_code, 200)

        # Giáo viên lớp khác nhận 404 ở mọi endpoint tệp và không qua được /api/files/assignments/...
        with signed_in(self.app, role="teacher", user_id=self.teacher2):
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}/exam").status_code, 404)
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}/answer-key").status_code, 404)
            self.assertEqual(self.client.get(f"/api/assignments/submissions/{sub_a_id}/file").status_code, 404)
            with patch.object(materials_router.storage_service, "get_object_bytes") as mat_get:
                self.assertEqual(self.client.get(f"/api/files/assignments/{asg_id}/answer-key.pdf").status_code, 404)
                self.assertEqual(self.client.get(f"/api/files/assignments/{asg_id}/exam.pdf").status_code, 404)
                mat_get.assert_not_called()

        # Học sinh được giao xem chi tiết & tải đề; TUYỆT ĐỐI không lộ bất kỳ dấu vết đáp án nào.
        with signed_in(self.app, role="student", user_id=self.user_stu_a, student_id=self.stu_a):
            r_slist = self.client.get("/api/student/assignments")
            self.assertEqual(r_slist.status_code, 200)
            r_sdetail = self.client.get(f"/api/student/submissions/{sub_a_id}")
            self.assertEqual(r_sdetail.status_code, 200)
            self.assertTrue(r_sdetail.json()["has_exam_file"])
            for text in (r_slist.text, r_sdetail.text):
                lowered = text.lower()
                for forbidden in ("answer-key", "answer_key", "has_answer_key", exam_key.lower()):
                    self.assertNotIn(forbidden, lowered)

            r_sexam = self.client.get(f"/api/student/submissions/{sub_a_id}/exam")
            self.assertEqual(r_sexam.status_code, 200)
            self.assertEqual(r_sexam.headers.get("content-type"), "application/pdf")
            self.assertEqual(r_sexam.headers.get("content-disposition"), "inline")
            self.assertEqual(r_sexam.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(r_sexam.headers.get("cache-control"), "private, no-store")
            self.assertEqual(r_sexam.content, exam_pdf)

            # Học sinh gọi endpoint của giáo viên -> 403.
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}/exam").status_code, 403)
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}/answer-key").status_code, 403)

            # Bài exam chỉ nhận nộp giấy: PUT /answers và POST /submit -> 409, không đổi DB, không wake().
            with patch.object(student_router.grading_worker, "wake") as wake:
                r_put = self.client.put(f"/api/student/submissions/{sub_a_id}/answers", json={"answers": {}})
                r_sub = self.client.post(f"/api/student/submissions/{sub_a_id}/submit", json={"answers": {}})
                self.assertEqual(r_put.status_code, 409)
                self.assertEqual(r_sub.status_code, 409)
                wake.assert_not_called()
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT status, mode FROM public.submissions WHERE id = %s", (sub_a_id,))
                row = cur.fetchone()
                self.assertEqual((row["status"], row["mode"]), ("assigned", None))

        # Học sinh không được giao nhận 404 ở endpoint đề của học sinh.
        with signed_in(self.app, role="student", user_id=self.user_stu_other, student_id=self.stu_other_class):
            self.assertEqual(self.client.get(f"/api/student/submissions/{sub_a_id}/exam").status_code, 404)

        # Giáo viên gọi endpoint đề của học sinh -> 403.
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            self.assertEqual(self.client.get(f"/api/student/submissions/{sub_a_id}/exam").status_code, 403)

    def test_student_selection_dedup_optional_answer_key_and_delete_cleanup(self):
        exam_pdf = _pdf_bytes(1)
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            resp = self._post_exam(
                {
                    "classroom_id": str(self.class1),
                    "title": "Kiểm tra chọn học sinh",
                    "student_ids": [str(self.stu_a), str(self.stu_a)],
                },
                exam_bytes=exam_pdf,
            )
            self.assertEqual(resp.status_code, 201, resp.text)
            body = resp.json()
            asg_id = body["id"]
            self.assertTrue(body["has_exam_file"])
            self.assertFalse(body["has_answer_key"])
            self.assertEqual([s["student_id"] for s in body["submissions"]], [str(self.stu_a)])
            self.assertEqual(self.client.get(f"/api/assignments/{asg_id}/answer-key").status_code, 404)

            # Xóa bài giao khi chưa ai nộp -> xóa luôn tệp đề trong kho.
            exam_key = f"assignments/{asg_id}/exam.pdf"
            self.assertIn(exam_key, self.fake_storage.objects)
            r_del = self.client.delete(f"/api/assignments/{asg_id}")
            self.assertEqual(r_del.status_code, 204)
            self.assertNotIn(exam_key, self.fake_storage.objects)

        # Tạo bài có cả đề + đáp án rồi xóa -> xóa cả 2 tệp; nếu có học sinh nộp giấy -> 409 giữ tệp.
        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            r2 = self._post_exam(
                {"classroom_id": str(self.class1), "title": "Đề có đáp án"},
                exam_bytes=exam_pdf,
                answer_key_bytes=_pdf_bytes(1),
            )
            asg2 = r2.json()["id"]
            sub2 = next(s["id"] for s in r2.json()["submissions"] if s["student_id"] == str(self.stu_a))
            self.assertIn(f"assignments/{asg2}/exam.pdf", self.fake_storage.objects)
            self.assertIn(f"assignments/{asg2}/answer-key.pdf", self.fake_storage.objects)

        with patch.object(student_router.grading_worker, "wake"), signed_in(
            self.app, role="student", user_id=self.user_stu_a, student_id=self.stu_a
        ):
            r_paper = self.client.post(
                f"/api/student/submissions/{sub2}/paper",
                files=[("files", ("bai.png", _png_bytes(), "image/png"))],
            )
            self.assertEqual(r_paper.status_code, 200, r_paper.text)

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            self.assertEqual(self.client.delete(f"/api/assignments/{asg2}").status_code, 409)
            self.assertIn(f"assignments/{asg2}/exam.pdf", self.fake_storage.objects)
            self.assertIn(f"assignments/{asg2}/answer-key.pdf", self.fake_storage.objects)

    def test_validation_errors_for_config_students_documents_and_pdfs(self):
        ref_doc = self._add_document(library="reference_exams", index_status="ready")
        pending_doc = self._add_document(library="materials", index_status="pending")
        old_model_doc = self._add_document(library="materials", index_status="ready", embedding_model="old-model")
        valid_pdf = _pdf_bytes(1)

        # Giáo viên lớp khác -> 404 trước khi đọc/lưu tệp.
        with patch.object(paper_upload, "validate_pdf_document") as validator, signed_in(
            self.app, role="teacher", user_id=self.teacher2
        ):
            r_other = self._post_exam(
                {"classroom_id": str(self.class1), "title": "Đề trộm"},
                exam_bytes=valid_pdf,
            )
        self.assertEqual(r_other.status_code, 404)
        validator.assert_not_called()

        with signed_in(self.app, role="teacher", user_id=self.teacher1):
            # Lớp không có học sinh đang hoạt động -> 409 trước khi đọc tệp.
            with patch.object(paper_upload, "validate_pdf_document") as validator:
                r_empty = self._post_exam(
                    {"classroom_id": str(self.class_empty), "title": "Đề lớp trống"},
                    exam_bytes=valid_pdf,
                )
            self.assertEqual(r_empty.status_code, 409)
            validator.assert_not_called()

            # Config sai JSON, sai kiểu, trường lạ, student_ids rỗng/ngoài lớp/nghỉ học, học liệu sai.
            bad_configs = [
                ("{sai json", None),
                ("[1, 2, 3]", None),
                (None, {"classroom_id": "khong-phai-uuid", "title": "Đề"}),
                (None, {"classroom_id": str(self.class1), "title": 123}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "truong_la": True}),
                (None, {"classroom_id": str(self.class1), "title": "   "}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "student_ids": []}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "student_ids": [str(self.stu_inactive)]}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "student_ids": [str(self.stu_other_class)]}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "document_ids": [str(uuid4())]}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "document_ids": [str(ref_doc)]}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "document_ids": [str(pending_doc)]}),
                (None, {"classroom_id": str(self.class1), "title": "Đề", "document_ids": [str(old_model_doc)]}),
            ]
            for raw_cfg, obj_cfg in bad_configs:
                with self.subTest(cfg=raw_cfg or obj_cfg):
                    resp = self._post_exam(obj_cfg, raw_config=raw_cfg, exam_bytes=valid_pdf)
                    self.assertIn(resp.status_code, (400, 422), resp.text)

            # Kiểm tra PDF hỏng, mật khẩu, 0 trang, >20 trang, giả đuôi cho cả đề và đáp án.
            zero_page_pdf = _pdf_bytes(0)
            too_many_pages_pdf = _pdf_bytes(21)
            encrypted_pdf = _pdf_bytes(1, password="secret")
            corrupt_pdf = b"%PDF-1.4\nrac hong khong doc duoc"
            spoofed_png = _png_bytes()
            base_cfg = {"classroom_id": str(self.class1), "title": "Kiểm tra PDF"}

            for bad_name, bad_bytes in (
                ("zero", zero_page_pdf),
                ("21pages", too_many_pages_pdf),
                ("encrypted", encrypted_pdf),
                ("corrupt", corrupt_pdf),
                ("spoofed", spoofed_png),
                ("empty", b""),
            ):
                with self.subTest(target="exam", case=bad_name):
                    r_bad_exam = self._post_exam(base_cfg, exam_bytes=bad_bytes)
                    self.assertEqual(r_bad_exam.status_code, 400, r_bad_exam.text)
                    self.assertIn("đề", r_bad_exam.json()["detail"].lower())

                with self.subTest(target="answer_key", case=bad_name):
                    r_bad_key = self._post_exam(base_cfg, exam_bytes=valid_pdf, answer_key_bytes=bad_bytes)
                    self.assertEqual(r_bad_key.status_code, 400, r_bad_key.text)
                    self.assertIn("đáp án", r_bad_key.json()["detail"].lower())

            # Vượt quá 50 MB -> 413.
            with patch.object(paper_upload, "MAX_UPLOAD_BYTES", 200):
                r_big = self._post_exam(base_cfg, exam_bytes=valid_pdf)
                self.assertEqual(r_big.status_code, 413)

            # Pdfium không mở được -> 400 nói rõ đề/đáp án.
            with patch.object(paper_upload.pdfium, "PdfDocument", side_effect=RuntimeError("pdfium err")):
                r_pdfium = self._post_exam(base_cfg, exam_bytes=valid_pdf)
                self.assertEqual(r_pdfium.status_code, 400)
                self.assertIn("đề", r_pdfium.json()["detail"].lower())

        self.assertEqual(self.fake_storage.objects, {})

    def test_rollback_cleans_uploaded_files_on_storage_and_db_failures(self):
        exam_pdf = _pdf_bytes(1)
        key_pdf = _pdf_bytes(1)
        cfg = {"classroom_id": str(self.class1), "title": "Đề kiểm tra lỗi"}

        # 1. Lưu answer-key.pdf lỗi sau khi đã lưu exam.pdf -> phải xóa exam.pdf.
        original_put = self.fake_storage.put_object_bytes

        def fail_on_answer_key(object_key: str, data: bytes, content_type: str = "application/pdf") -> None:
            if object_key.endswith("/answer-key.pdf"):
                raise RuntimeError("storage failure on answer key")
            original_put(object_key, data, content_type)

        with patch.object(self.fake_storage, "put_object_bytes", side_effect=fail_on_answer_key), signed_in(
            self.app, role="teacher", user_id=self.teacher1
        ):
            r_storage_err = self._post_exam(cfg, exam_bytes=exam_pdf, answer_key_bytes=key_pdf)
        self.assertEqual(r_storage_err.status_code, 503)
        self.assertEqual(self.fake_storage.objects, {})
        self.assertEqual(len(self.fake_storage.deleted_calls), 1)
        self.assertTrue(self.fake_storage.deleted_calls[0][0].endswith("/exam.pdf"))

        # 2. Lỗi database khi INSERT sau khi đã lưu cả 2 tệp -> xóa cả exam.pdf lẫn answer-key.pdf.
        self.fake_storage.deleted_calls.clear()
        with patch.object(
            assignments_router, "_insert_exam_assignment", side_effect=psycopg.OperationalError("db down")
        ), signed_in(self.app, role="teacher", user_id=self.teacher1):
            client_no_raise = TestClient(self.app, raise_server_exceptions=False)
            r_db_err = client_no_raise.post(
                "/api/assignments/exam",
                data={"config": json.dumps(cfg)},
                files={
                    "exam": ("de.pdf", exam_pdf, "application/pdf"),
                    "answer_key": ("dap-an.pdf", key_pdf, "application/pdf"),
                },
            )
        self.assertEqual(r_db_err.status_code, 500)
        self.assertEqual(self.fake_storage.objects, {})
        self.assertEqual(len(self.fake_storage.deleted_calls), 1)
        self.assertEqual(len(self.fake_storage.deleted_calls[0]), 2)


if __name__ == "__main__":
    unittest.main()

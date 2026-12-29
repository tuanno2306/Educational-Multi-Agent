"""Ma trận vai trò × API: mọi route phải khai báo ở ROUTES, thiếu hay thừa đều làm test lỗi."""

from contextlib import contextmanager
import copy
from datetime import datetime, timedelta, timezone
import io
import json
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pypdf import PdfWriter

from app import ability_scores, auth, material_jobs
from app.main import create_app
from app.routers import materials as materials_router
from app.routers.auth import login_limiter
from app.storage import storage_service
from tests.database import DatabaseTestCase
from tests.submission_fixtures import PAPER, graded
from tests.test_generator_access import _generator_payload
from tests.test_route_protection import _iter_api_routes

PASSWORD = "MatKhau123"
def _blank_pdf() -> bytes:
    out = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(out)
    return out.getvalue()


PDF = _blank_pdf()
EXAM_QUESTIONS = [{"id": "q1", "label": "Câu 1", "question_type": "written", "text": "Tính 2 + 2", "options": [],
                   "diagram_description": "", "reference_answer": "4"}]
CONFIG = {"multiple_choice": 1, "fill_blank": 0, "short_answer": 0, "written": 0}

# Thứ tự: chưa đăng nhập, học sinh của dữ liệu, học sinh lớp khác, giáo viên của lớp, giáo viên khác, admin.
ACTORS = ("anonymous", "student", "other_student", "teacher", "other_teacher", "admin")
OK = "ok"
PUBLIC = (OK,) * 6
SESSION = (401, OK, OK, OK, OK, OK)
STAFF = (401, 403, 403, OK, OK, OK)
OWNED = (401, 403, 403, OK, 404, OK)          # chỉ giáo viên của lớp và admin
SHARED_MANAGED = (401, 403, 403, OK, 403, OK)  # ai cũng thấy, chỉ người tải lên và admin được sửa
ADMIN = (401, 403, 403, 403, 403, OK)
STUDENT = (401, OK, OK, 403, 403, 403)
MINE = (401, OK, 404, 403, 403, 403)

SUCCESS = {200, 201, 202, 204}
AI_DOWN = {502, 503}  # được phép vào, AI và Qdrant bị chặn trong test


def route(method, path, access, *, ok=SUCCESS, ids=None, body=None):
    """`ids`: tên tham số trên đường dẫn → trường trong dữ liệu mẫu. `body(t)`: tham số cho request."""
    return SimpleNamespace(method=method, path=path, access=access, ok=ok, ids=ids or {}, body=body)


def js(build):
    return lambda t: {"json": build(t)}


def pdf_file(name="file"):
    return {name: ("de.pdf", PDF, "application/pdf")}


def exam_form(t):
    return {"data": {"config": json.dumps({"classroom_id": str(t.classroom), "title": "Đề mới"})}, "files": pdf_file("exam")}


def assessment_form(t):
    return {"data": {"config": json.dumps({"classroom_id": str(t.classroom), "students": []})}}


def generator_body(t):
    return _generator_payload(str(t.profile))


ROUTES = [
    route("GET", "/api/live", PUBLIC),
    route("GET", "/api/health", ADMIN),
    route("POST", "/api/auth/login", PUBLIC, body=js(lambda t: {"username": "gv.mot", "password": PASSWORD})),
    route("POST", "/api/auth/logout", PUBLIC),
    route("GET", "/api/auth/me", SESSION),
    route("POST", "/api/auth/password", SESSION, body=js(lambda t: {"current_password": PASSWORD, "new_password": "MatKhauMoi456"})),
    # Lớp và học sinh
    route("GET", "/api/ability-tree", STAFF),
    route("GET", "/api/classrooms", STAFF),
    route("POST", "/api/classrooms", STAFF, body=js(lambda t: {"name": "Lớp mới", "grade_level": 5})),
    route("GET", "/api/classrooms/{classroom_id}/students", OWNED, ids={"classroom_id": "classroom"}),
    route("GET", "/api/classrooms/{classroom_id}/overview", OWNED, ids={"classroom_id": "classroom"}),
    route("POST", "/api/classrooms/{classroom_id}/student-accounts", OWNED, ids={"classroom_id": "classroom"}),
    route("POST", "/api/students", OWNED, body=js(lambda t: {"classroom_id": str(t.classroom), "full_name": "Em mới", "grade_level": 5})),
    route("POST", "/api/students/{student_id}/reset-password", OWNED, ids={"student_id": "student"}),
    route("GET", "/api/profiles/{profile_id}", OWNED, ids={"profile_id": "profile"}),
    route("PATCH", "/api/profiles/{profile_id}/teacher-update", OWNED, ids={"profile_id": "profile"},
          body=js(lambda t: {"plain_text_profile": "Ghi chú mới"})),
    # Lịch sử và năng lực
    route("GET", "/api/profiles/{profile_id}/assessments", OWNED, ids={"profile_id": "profile"}),
    route("GET", "/api/assessments/{result_id}", OWNED, ids={"result_id": "assessment"}),
    route("GET", "/api/profiles/{profile_id}/practice-reviews", OWNED, ids={"profile_id": "profile"}),
    route("GET", "/api/profiles/{profile_id}/ability-history", OWNED, ids={"profile_id": "profile"}),
    route("GET", "/api/profiles/{profile_id}/ability-proposals", OWNED, ids={"profile_id": "profile"}),
    route("POST", "/api/ability-proposals/{proposal_id}/accept", OWNED, ids={"proposal_id": "proposal"}, body=js(lambda t: {})),
    route("POST", "/api/ability-proposals/{proposal_id}/dismiss", OWNED, ids={"proposal_id": "proposal"}),
    # Học liệu: kho dùng chung cho giáo viên
    route("POST", "/api/material-jobs", STAFF,
          body=lambda t: {"data": {"title": "Đề cương", "doc_type": "syllabus", "grade_level": "5"}, "files": pdf_file()}),
    route("GET", "/api/material-jobs/{job_id}", OWNED, ids={"job_id": "job"}),
    route("POST", "/api/material-jobs/{job_id}/cancel", OWNED, ids={"job_id": "job"}),
    route("POST", "/api/files/upload", STAFF, body=lambda t: {"files": pdf_file()}),
    route("GET", "/api/files/{object_key:path}", STAFF, ids={"object_key:path": "document_key"}),
    route("GET", "/api/documents", STAFF),
    route("POST", "/api/documents", STAFF,
          body=js(lambda t: {"title": "Tài liệu", "grade_level": 5, "storage_path": f"documents/{uuid4()}.pdf"})),
    route("POST", "/api/documents/{document_id}/retry-index", SHARED_MANAGED, ids={"document_id": "document"}),
    route("DELETE", "/api/documents/{document_id}", SHARED_MANAGED, ok=AI_DOWN, ids={"document_id": "document"}),
    # Chấm và sinh đề
    route("POST", "/api/assessment/run", OWNED, ok={400}, body=assessment_form),  # vào được, dừng vì chưa có bài làm
    route("POST", "/api/generator/run", OWNED, ok=AI_DOWN | {200}, body=js(generator_body)),
    route("POST", "/api/practice-reviews", OWNED, ok=AI_DOWN | {200}, body=js(generator_body)),
    route("GET", "/api/practice-reviews/{review_id}", OWNED, ids={"review_id": "review"}),
    route("POST", "/api/practice-reviews/{review_id}/versions/{version_id}/evaluate", OWNED, ok=AI_DOWN,
          ids={"review_id": "new_review", "version_id": "new_version"}),
    route("POST", "/api/practice-reviews/{review_id}/versions/{version_id}/proposal", OWNED, ok=AI_DOWN,
          ids={"review_id": "review", "version_id": "version"}, body=js(lambda t: {"instruction": "Dễ hơn"})),
    route("POST", "/api/practice-reviews/{review_id}/versions/{version_id}/revise", OWNED, ok={409},  # chưa có đề xuất sửa
          ids={"review_id": "review", "version_id": "version"}, body=js(lambda t: {"proposal_id": uuid4().hex})),
    route("POST", "/api/practice-reviews/{review_id}/versions/{version_id}/approve", OWNED,
          ids={"review_id": "review", "version_id": "version"}),
    # Giao bài
    route("GET", "/api/assignments", STAFF),
    route("POST", "/api/assignments/practice", OWNED, body=js(lambda t: {"review_id": str(t.approved_review)})),
    route("POST", "/api/assignments/exam", OWNED, body=exam_form),
    route("GET", "/api/assignments/{assignment_id}", OWNED, ids={"assignment_id": "assignment"}),
    route("DELETE", "/api/assignments/{assignment_id}", OWNED, ids={"assignment_id": "new_assignment"}),
    route("GET", "/api/assignments/{assignment_id}/exam", OWNED, ids={"assignment_id": "exam"}),
    route("GET", "/api/assignments/{assignment_id}/answer-key", OWNED, ids={"assignment_id": "exam"}),
    route("PUT", "/api/assignments/{assignment_id}/questions", OWNED, ids={"assignment_id": "read_exam"},
          body=js(lambda t: {"questions": EXAM_QUESTIONS})),
    route("POST", "/api/assignments/{assignment_id}/read-questions", OWNED, ids={"assignment_id": "failed_exam"}),
    route("POST", "/api/assignments/{assignment_id}/publish", OWNED, ids={"assignment_id": "assignment"}),
    route("GET", "/api/assignments/submissions/{submission_id}", OWNED, ids={"submission_id": "graded_work"}),
    route("GET", "/api/assignments/submissions/{submission_id}/file", OWNED, ids={"submission_id": "paper_work"}),
    route("PATCH", "/api/assignments/submissions/{submission_id}", OWNED, ids={"submission_id": "graded_work"},
          body=js(lambda t: {"teacher_comment": "Tốt"})),
    route("POST", "/api/assignments/submissions/{submission_id}/publish", OWNED, ids={"submission_id": "graded_work"}),
    route("POST", "/api/assignments/submissions/{submission_id}/unpublish", OWNED, ids={"submission_id": "published_work"}),
    route("POST", "/api/assignments/submissions/{submission_id}/propose-abilities", OWNED, ids={"submission_id": "published_work"},
          ok={503}),  # hàng chờ năng lực không chạy trong test
    route("POST", "/api/assignments/submissions/{submission_id}/regrade", OWNED, ids={"submission_id": "failed_work"}),
    route("POST", "/api/assignments/submissions/{submission_id}/next-plan", OWNED, ok=AI_DOWN, ids={"submission_id": "published_work"},
          body=js(lambda t: {"practice_config": CONFIG})),
    # Học sinh
    route("GET", "/api/student/assignments", STUDENT),
    route("GET", "/api/student/progress", STUDENT),
    route("GET", "/api/student/submissions/{submission_id}", MINE, ids={"submission_id": "new_work"}),
    route("PUT", "/api/student/submissions/{submission_id}/answers", MINE, ids={"submission_id": "new_work"},
          body=js(lambda t: {"answers": {"short_answer:1": "16 cm"}})),
    route("POST", "/api/student/submissions/{submission_id}/submit", MINE, ids={"submission_id": "new_work"},
          body=js(lambda t: {"answers": {"short_answer:1": "16 cm"}})),
    route("POST", "/api/student/submissions/{submission_id}/paper", MINE, ids={"submission_id": "exam_work"},
          body=lambda t: {"files": [("files", ("bai.pdf", PDF, "application/pdf"))]}),
    route("GET", "/api/student/submissions/{submission_id}/file", MINE, ids={"submission_id": "paper_work"}),
    route("GET", "/api/student/submissions/{submission_id}/exam", MINE, ids={"submission_id": "exam_work"}),
    # Quản trị
    route("GET", "/api/admin/overview", ADMIN),
    route("GET", "/api/admin/usage", ADMIN),
    route("GET", "/api/admin/users", ADMIN),
    route("POST", "/api/admin/users", ADMIN, body=js(lambda t: {"username": "gv.moi", "full_name": "Giáo viên mới", "role": "teacher"})),
    route("PATCH", "/api/admin/users/{user_id}", ADMIN, ids={"user_id": "student_user"}, body=js(lambda t: {"is_active": False})),
    route("POST", "/api/admin/users/{user_id}/reset-password", ADMIN, ids={"user_id": "student_user"}),
    route("PATCH", "/api/admin/classrooms/{classroom_id}", ADMIN, ids={"classroom_id": "classroom"}, body=js(lambda t: {"teacher_id": None})),
    route("GET", "/api/vector/documents", ADMIN),
    route("GET", "/api/vector/datasets", ADMIN),
    route("GET", "/api/vector/status", ADMIN, ok=AI_DOWN | {200}),
    route("POST", "/api/vector/setup", ADMIN, ok=AI_DOWN),
    route("POST", "/api/vector/datasets/index", ADMIN, ok=AI_DOWN | {400},
          body=lambda t: {"data": {"name": "Kho"}, "files": {"file": ("d.json", b"[]", "application/json")}}),
]
AUTO_ROUTES = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}


def _blocked(*_args, **_kwargs):
    raise OSError("Test không được gọi ra mạng ngoài")


class PermissionMatrixTests(DatabaseTestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.tx = cls.snapshot_query = None
        cls.app = create_app()
        cls._patch_connections()
        cls._block_services()
        cls._seed()
        login_limiter.reset()
        cls.clients = {"anonymous": cls._client()}
        for name, username in (("student", "hs.mot"), ("other_student", "hs.hai"), ("teacher", "gv.mot"),
                               ("other_teacher", "gv.hai"), ("admin", "quan.tri")):
            cls.clients[name] = cls._login(username)

    # ----- dựng môi trường -----

    @classmethod
    def _patch(cls, target, name, value):
        patcher = patch.object(target, name, value)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        return value

    @classmethod
    def _patch_everywhere(cls, name, value):
        """Thay hàm ở mọi module `app.*` đã import nó."""
        for module_name, module in list(sys.modules.items()):
            if module_name.startswith("app.") and hasattr(module, name):
                cls._patch(module, name, value)

    @classmethod
    def _patch_connections(cls):
        @contextmanager
        def get_conn():
            if cls.tx is None:
                with psycopg.connect(cls.database_url, row_factory=dict_row) as conn:
                    yield conn
                return
            # Trong một request thử: mọi kết nối dùng chung giao dịch sẽ bị hủy ở cuối,
            # mỗi khối get_conn là một savepoint để lỗi chỉ hoàn tác phần của nó.
            cls.tx.execute("SAVEPOINT request")
            try:
                yield cls.tx
            except BaseException:
                cls.tx.execute("ROLLBACK TO SAVEPOINT request")
                raise
            finally:
                cls.tx.execute("RELEASE SAVEPOINT request")

        cls._patch_everywhere("get_conn", get_conn)

    @classmethod
    def _block_services(cls):
        cls._patch(socket, "getaddrinfo", _blocked)
        cls._patch_everywhere("generate_json", AsyncMock(side_effect=httpx.ConnectError("AI bị chặn trong test")))
        cls._patch_everywhere("qdrant_request", MagicMock(side_effect=HTTPException(503, "Qdrant bị chặn trong test")))
        cls._patch(storage_service, "get_object_bytes", MagicMock(return_value=(PDF, "application/pdf")))
        cls.storage_writes = [
            cls._patch(storage_service, name, MagicMock(return_value={"object_key": "documents/x.pdf"}))
            for name in ("upload_bytes", "put_object_bytes", "delete_objects", "delete_material_objects")
        ]
        cls.background = [
            cls._patch(materials_router._material_queue, "submit", MagicMock()),
            cls._patch(material_jobs, "start", MagicMock(return_value=str(uuid4()))),
        ]

    @classmethod
    def _seed(cls):
        t = cls.t = SimpleNamespace()
        password = auth.hash_password(PASSWORD)
        now = datetime.now(timezone.utc)
        with psycopg.connect(cls.database_url, row_factory=dict_row) as conn:
            def insert(table, **values):
                values = {k: Jsonb(v) if isinstance(v, (dict, list)) else v for k, v in values.items()}
                return conn.execute(
                    f"INSERT INTO public.{table} ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING id",
                    tuple(values.values())).fetchone()["id"]

            def user(username, role, student_id=None):
                return insert("users", username=username, password_hash=password, full_name=f"Tên {username}", role=role,
                              student_id=student_id, must_change_password=False)

            user("quan.tri", "admin")
            t.teacher, cls.other_teacher = user("gv.mot", "teacher"), user("gv.hai", "teacher")
            t.classroom = insert("classrooms", teacher_id=t.teacher, name="LOP_MOT", grade_level=5)
            cls.other_classroom = insert("classrooms", teacher_id=cls.other_teacher, name="LOP_HAI", grade_level=5)
            t.student = insert("students", classroom_id=t.classroom, full_name="HOC_SINH_MOT", grade_level=5)
            cls.other_student = insert("students", classroom_id=cls.other_classroom, full_name="HOC_SINH_HAI", grade_level=5)
            # Em chưa có tài khoản, để thử cấp tài khoản cả lớp.
            insert("students", classroom_id=t.classroom, full_name="HOC_SINH_BA", grade_level=5)
            t.student_user = user("hs.mot", "student", t.student)
            user("hs.hai", "student", cls.other_student)
            tree = conn.execute("SELECT id FROM public.ability_trees WHERE is_active LIMIT 1").fetchone()["id"]
            code = conn.execute("SELECT code FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                                (tree,)).fetchone()["code"]
            t.profile = insert("student_profiles", student_id=t.student, ability_tree_id=tree)
            insert("student_profiles", student_id=cls.other_student, ability_tree_id=tree)
            with conn.cursor() as cur:
                codes = [row["code"] for row in cur.execute(
                    "SELECT code FROM public.ability_dimensions WHERE ability_tree_id = %s", (tree,)).fetchall()]
                ability_scores.apply_scores(cur, t.profile, scores={c: 5.0 for c in codes}, source="initial", changed_by=t.teacher)

            exercises = [e["exercise_id"] for section in PAPER["sections"] for e in section["exercises"]]
            evaluation = {"exercises": [{"exercise_id": e, "checks": {}} for e in exercises]}

            paper = copy.deepcopy(PAPER)
            for section in paper["sections"]:
                for exercise in section["exercises"]:
                    exercise["source_question_ids"] = ["q1"]

            def review(*, evaluated, approved):
                review_id, version = uuid4(), uuid4()
                insert("practice_reviews", id=review_id, profile_id=t.profile, created_by=t.teacher,
                       approved_version_id=version.hex if approved else None, data={
                           "review_id": review_id.hex, "created_by": str(t.teacher), "generator_input": generator_body(t),
                           "materials": {"node_ids_by_question": {}, "nodes_by_id": {}},
                           "versions": [{"version_id": version.hex, "paper": paper, "revision": None,
                                         "evaluation": evaluation if evaluated else None}],
                           "approved_version_id": version.hex if approved else None, "pending_proposal": None})
                return review_id, version

            t.new_review, t.new_version = review(evaluated=False, approved=False)
            t.review, t.version = review(evaluated=True, approved=False)
            t.approved_review, _ = review(evaluated=True, approved=True)

            def practice():
                return insert("assignments", classroom_id=t.classroom, created_by=t.teacher, kind="practice", title="BAI_LUYEN", paper=PAPER)

            def exam(**values):
                return insert("assignments", classroom_id=t.classroom, created_by=t.teacher, kind="exam", title="BAI_KIEM_TRA",
                              exam_key="assignments/a/exam.pdf", answer_key_key="assignments/a/answer-key.pdf", **values)

            def work(assignment, status="assigned", **values):
                if status != "assigned":
                    values = {"mode": "online", "submitted_at": now, **values}
                return insert("submissions", assignment_id=assignment, student_id=t.student, status=status, **values)

            t.assignment, t.new_assignment, t.exam = practice(), practice(), exam()
            t.read_exam = exam(parsed_questions=Jsonb(EXAM_QUESTIONS))
            t.failed_exam = exam(questions_error="Lỗi")
            t.graded_work = work(t.assignment, "graded", result=graded(), score=7.5)
            t.new_work = work(t.new_assignment)
            t.exam_work = work(t.exam)
            t.paper_work = work(exam(), "submitted", mode="paper", file_key="submissions/a/b.pdf")
            t.failed_work = work(practice(), "failed", error="Lỗi")
            t.published_work = work(practice(), "published", result=graded("incorrect"), score=2.5, published_at=now)
            t.proposal = insert("ability_proposals", profile_id=t.profile, submission_id=t.published_work, status="pending", summary="x",
                                changes=[{"dimension_code": code, "current_score": 5.0, "proposed_score": 5.5, "reason": "x",
                                          "evidence_question_ids": exercises[:1]}])
            t.assessment = insert("assessment_results", run_id=uuid4(), profile_id=t.profile, classroom_id=t.classroom,
                                  created_by=t.teacher, assessment={"questions": []})
            t.document_key = f"documents/{uuid4()}.pdf"
            t.document = insert("documents", title="TAI_LIEU", doc_type="syllabus", grade_level=5, storage_path=t.document_key,
                                metadata={"library": "materials"}, uploaded_by=t.teacher)
            conn.execute("INSERT INTO public.document_indexes (document_id, status, collection_name, embedding_model) "
                         "VALUES (%s, 'failed', 'x', 'x')", (t.document,))
        t.job = uuid4()
        job = {"id": str(t.job), "owner_id": t.teacher, "status": "pending", "message": "", "cancel": threading.Event(),
               "done": threading.Event(), "queued_at": 0.0}
        material_jobs._jobs[str(t.job)] = job
        cls.addClassCleanup(material_jobs._jobs.pop, str(t.job), None)

        # Không được xuất hiện trong phản hồi cho giáo viên hay học sinh khác. Học liệu là kho chung nên không tính.
        shared = {"document", "document_key", "teacher"}
        cls.private = [str(v) for k, v in vars(t).items() if k not in shared] + [
            v.hex for v in (t.review, t.new_review, t.approved_review)
        ] + ["HOC_SINH_MOT", "HOC_SINH_BA", "LOP_MOT", "BAI_LUYEN", "BAI_KIEM_TRA"]

    @classmethod
    def _client(cls):
        return TestClient(cls.app, base_url="https://testserver", raise_server_exceptions=False)

    @classmethod
    def _login(cls, username):
        client = cls._client()
        response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        assert response.status_code == 200, response.text
        return client

    # ----- gửi request trong một giao dịch rồi hủy -----

    def _snapshot(self):
        """Mã kiểm tra nội dung của mọi bảng, trừ phiên đăng nhập."""
        cls = type(self)
        if cls.snapshot_query is None:
            tables = [row["t"] for row in cls.tx.execute(
                "SELECT tablename AS t FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'sessions' ORDER BY 1").fetchall()]
            cls.snapshot_query = " UNION ALL ".join(
                f"SELECT '{t}' AS name, md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) AS sum FROM public.{t} x"
                for t in tables)
        return {row["name"]: row["sum"] for row in cls.tx.execute(cls.snapshot_query).fetchall()}

    def setUp(self):
        # Một kết nối cho cả test. Mỗi request chạy trong giao dịch rồi bị hủy nên mốc so sánh không đổi.
        self.conn = psycopg.connect(self.database_url, row_factory=dict_row)
        self.addCleanup(self.conn.close)
        self.conn.commit = lambda: None
        self.undo = self.conn.rollback
        self.conn.rollback = lambda: self.conn.execute("ROLLBACK TO SAVEPOINT request")
        with self.rolled_back():
            self.baseline = self._snapshot()

    @contextmanager
    def rolled_back(self):
        cls = type(self)
        cls.tx = self.conn
        try:
            yield
        finally:
            cls.tx = None
            self.undo()

    def send(self, actor, entry, target):
        path = entry.path
        for param, field in entry.ids.items():
            path = path.replace("{" + param + "}", str(getattr(target, field)))
        for mock in (*self.storage_writes, *self.background):
            mock.reset_mock()
        client = self.clients[actor]
        cookies = dict(client.cookies)
        with self.rolled_back():
            response = client.request(entry.method, path, **(entry.body(target) if entry.body else {}))
            after = self._snapshot()
        # Đăng nhập, đăng xuất, đổi mật khẩu bị hủy cùng giao dịch nên trả lại cookie cũ.
        client.cookies.clear()
        for name, value in cookies.items():
            client.cookies.set(name, value)
        changed = [name for name, checksum in after.items() if checksum != self.baseline[name]]
        touched = any(mock.called for mock in (*self.storage_writes, *self.background))
        return response, changed, touched

    # ----- các test -----

    def test_every_route_is_declared_once(self):
        actual = {(method, r.path) for r in _iter_api_routes(self.app.routes) for method in r.methods - {"HEAD", "OPTIONS"}}
        declared = [(entry.method, entry.path) for entry in ROUTES]
        self.assertEqual(len(declared), len(set(declared)), "Có route khai báo hai lần")
        self.assertEqual(set(declared), actual)
        others = {r.path for r in self.app.routes if hasattr(r, "path") and not r.path.startswith("/api")}
        self.assertEqual(others, AUTO_ROUTES)

    def test_matrix(self):
        problems = []
        for entry in ROUTES:
            for actor, expected in zip(ACTORS, entry.access, strict=True):
                response, changed, touched = self.send(actor, entry, self.t)
                status, label = response.status_code, f"{actor}: {entry.method} {entry.path}"
                if status not in (entry.ok if expected == OK else {expected}):
                    problems.append(f"{label} → {status}, mong đợi {entry.ok if expected == OK else expected}: {response.text[:200]}")
                if (expected != OK or entry.method == "GET") and (changed or touched):
                    problems.append(f"{label} → dữ liệu bị đổi: {changed}, tệp hoặc việc nền: {touched}")
                if actor in ("other_teacher", "other_student") or expected != OK:
                    leaked = [value for value in self.private if value in response.text]
                    if leaked:
                        problems.append(f"{label} → lộ dữ liệu của lớp khác: {leaked}")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_hidden_records_look_like_missing_ones(self):
        missing = SimpleNamespace(**{name: uuid4() for name in vars(self.t)})
        for entry in ROUTES:
            if 404 not in entry.access:
                continue
            actor = ACTORS[entry.access.index(404)]
            with self.subTest(route=f"{entry.method} {entry.path}"):
                hidden, _, _ = self.send(actor, entry, self.t)
                absent, _, _ = self.send(actor, entry, missing)
                self.assertEqual((hidden.status_code, hidden.json()), (404, absent.json()))
                self.assertEqual(absent.status_code, 404)

    def test_own_class_with_someone_elses_student_is_rejected(self):
        config = {"classroom_id": str(self.t.classroom), "title": "Đề", "student_ids": [str(self.other_student)]}
        for extra in ({}, {"student_ids": [str(self.t.student), str(self.other_student)]}):
            entry = route("POST", "/api/assignments/exam", OWNED,
                          body=lambda t: {"data": {"config": json.dumps({**config, **extra})}, "files": pdf_file("exam")})
            response, changed, touched = self.send("teacher", entry, self.t)
            self.assertEqual((response.status_code, changed, touched), (400, [], False), response.text)

    def test_shared_file_route_never_serves_or_registers_student_and_exam_files(self):
        keys = ("submissions/a/b.pdf", "assignments/a/answer-key.pdf", "datasets/x.pdf", "documents/../assignments/a/exam.pdf",
                "documents//x.pdf", "/documents/x.pdf", "documents\\..\\x.pdf")
        for key in keys:
            with self.subTest(key=key):
                response = self.clients["teacher"].get("/api/files/" + key.replace("..", "%2e%2e").replace("\\", "%5c"))
                self.assertEqual(response.status_code, 404)
                # Khai học liệu trỏ tới tệp người khác sẽ đọc được tệp đó khi lập chỉ mục và xóa được khi xóa học liệu.
                entry = route("POST", "/api/documents", STAFF,
                              body=js(lambda t: {"title": "Tài liệu", "grade_level": 5, "storage_path": key}))
                response, changed, touched = self.send("teacher", entry, self.t)
                self.assertEqual((response.status_code, changed, touched), (400, [], False), response.text)

    def test_broken_pdf_is_reported_not_crashed(self):
        for path in ("/api/material-jobs", "/api/files/upload"):
            entry = route("POST", path, STAFF, body=lambda t: {
                "data": {"title": "x", "doc_type": "syllabus", "grade_level": "5"} if path.endswith("jobs") else {},
                "files": {"file": ("hong.pdf", b"%PDF-1.4 hong", "application/pdf")}})
            response, changed, touched = self.send("teacher", entry, self.t)
            self.assertEqual((response.status_code, changed, touched), (400, [], False), response.text)

    def _status(self, client, path):
        return client.get(path).status_code

    def _committed(self, query, *params):
        with self.connect() as conn:
            conn.execute(query, params)

    def test_locked_and_must_change_password_accounts_lose_access_at_once(self):
        client = self._login("hs.hai")
        self.assertEqual(self._status(client, "/api/student/assignments"), 200)
        self.addCleanup(self._committed, "UPDATE public.users SET is_active = true, must_change_password = false WHERE username = 'hs.hai'")
        self._committed("UPDATE public.users SET must_change_password = true WHERE username = 'hs.hai'")
        self.assertEqual([self._status(client, p) for p in ("/api/student/assignments", "/api/student/progress", "/api/auth/me")],
                         [403, 403, 200])
        self._committed("UPDATE public.users SET is_active = false WHERE username = 'hs.hai'")
        self.assertEqual([self._status(client, p) for p in ("/api/student/assignments", "/api/auth/me")], [401, 401])

    def test_expired_session_is_rejected(self):
        client = self._login("gv.hai")
        self._committed("UPDATE public.sessions SET expires_at = %s WHERE user_id = %s",
                        datetime.now(timezone.utc) - timedelta(seconds=1), self.other_teacher)
        self.addCleanup(type(self).clients.__setitem__, "other_teacher", self._login("gv.hai"))
        self.assertEqual(self._status(client, "/api/classrooms"), 401)

    def test_access_follows_the_class_and_the_student(self):
        t, teacher = self.t, self.clients["teacher"]
        other = self._login("gv.hai")
        paths = (f"/api/profiles/{t.profile}", f"/api/profiles/{t.profile}/ability-history", f"/api/practice-reviews/{t.review}")

        self.addCleanup(self._committed, "UPDATE public.students SET classroom_id = %s WHERE id = %s", t.classroom, t.student)
        self._committed("UPDATE public.students SET classroom_id = %s WHERE id = %s", self.other_classroom, t.student)
        self.assertEqual([(self._status(teacher, p), self._status(other, p)) for p in paths], [(404, 200)] * 3)
        self._committed("UPDATE public.students SET classroom_id = %s WHERE id = %s", t.classroom, t.student)

        self.addCleanup(self._committed, "UPDATE public.classrooms SET teacher_id = %s WHERE id = %s", t.teacher, t.classroom)
        self._committed("UPDATE public.classrooms SET teacher_id = %s WHERE id = %s", self.other_teacher, t.classroom)
        paths += (f"/api/classrooms/{t.classroom}/overview", f"/api/assignments/{t.assignment}",
                  f"/api/assignments/submissions/{t.graded_work}", f"/api/assignments/submissions/{t.paper_work}/file")
        self.assertEqual([(self._status(teacher, p), self._status(other, p)) for p in paths], [(404, 200)] * len(paths))

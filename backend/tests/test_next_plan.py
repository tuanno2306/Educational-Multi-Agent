import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app import auth
from app.agents.assessment_baseline import validate_assessment
from app.agents.exercise_generator import GeneratorRequest
from app.main import create_app
from app.next_plan import planning_input
from app.routers import assignments as assignments_router
from app.routers import generator as generator_router
from app.routers import history as history_router
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase

VALID_ERROR = {
    "error_type": "Lỗi chuyển đổi đơn vị",
    "description": "Ghi nhầm dm thay vì cm.",
    "possible_cause": "Nhầm bảng đơn vị đo độ dài.",
    "evidence": "16 dm",
    "severity": "low",
}


def _fake_settings():
    return SimpleNamespace(
        gemini_base_url="https://example.test/v1beta",
        gemini_api_key="fake-key",
        assessment_model="gemini-3.5-flash-lite",
        assessment_concurrency=2,
        ability_tree_path="ability_tree.json",
    )


def _gemini_plan_response(target_ids: list[str], counts: dict[str, int]) -> httpx.Response:
    plan = {}
    for kind, count in counts.items():
        plan[kind] = [
            {
                "target_question_ids": [target_ids[i % len(target_ids)]],
                "learning_objective": f"Luyện {kind} #{i + 1}",
                "difficulty": "standard",
                "difficulty_reason": "Theo hồ sơ hiện tại",
                "support": "Gợi ý bước đầu",
            }
            for i in range(count)
        ]
    payload = {
        "recommendations": [
            {
                "target_question_ids": target_ids,
                "recommend_type": "knowledge_focus",
                "reason": "Cần củng cố kỹ năng tính toán và đổi đơn vị.",
                "recommendation": "Luyện thêm các bài tương tự theo mức độ tăng dần.",
            }
        ],
        "generation_plan": plan,
    }
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]},
                }
            ],
            "usageMetadata": {"promptTokenCount": 15, "candidatesTokenCount": 25, "totalTokenCount": 40},
        },
    )


class NextPlanUnitTests(unittest.TestCase):
    def test_planning_input_practice_and_exam_filters_corrupt_entries_and_hides_secrets(self):
        paper = {
            "sections": [
                {
                    "question_type": "multiple_choice",
                    "exercises": [
                        {
                            "exercise_id": "mc:1",
                            "question": "2 + 2 = ?",
                            "options": {"A": "3", "B": "4", "C": "5", "D": "6"},
                            "answer": "DAP_AN_BI_MAT_1",
                            "solution": "LOI_GIAI_BI_MAT_1",
                        }
                    ],
                },
                {
                    "question_type": "short_answer",
                    "exercises": [
                        {
                            "exercise_id": "sa:1",
                            "question": "Chu vi hình vuông cạnh 4 cm?",
                            "answer": "DAP_AN_BI_MAT_2",
                            "solution": "LOI_GIAI_BI_MAT_2",
                        }
                    ],
                },
            ]
        }
        submission = {
            "kind": "practice",
            "paper": paper,
            "parsed_questions": None,
            "answers": {"mc:1": "BAI_LAM_THO_1", "sa:1": "BAI_LAM_THO_2"},
            "result": {
                "questions": [
                    {
                        "exercise_id": "mc:1",
                        "number": 1,
                        "correctness": "correct",
                        "completion": "complete",
                        "errors": [],
                        "feedback": "NHAN_XET_CAU_1",
                        "graded_by": "code",
                        "read_answer": "READ_BI_MAT_1",
                    },
                    {
                        "exercise_id": "sa:1",
                        "number": 2,
                        "correctness": "partially_correct",
                        "completion": "complete",
                        "errors": [
                            VALID_ERROR,
                            {"error_type": "LOI_HONG", "description": ""},
                            "not-a-dict",
                        ],
                        "feedback": "NHAN_XET_CAU_2",
                        "graded_by": "ai",
                        "read_answer": "READ_BI_MAT_2",
                    },
                    {
                        "exercise_id": "khong_ton_tai",
                        "number": 99,
                        "correctness": "incorrect",
                        "completion": "complete",
                        "errors": [],
                    },
                ]
            },
        }

        questions, assessed, for_planning = planning_input(submission)
        self.assertEqual([q["id"] for q in questions], ["mc:1", "sa:1"])
        self.assertIn("A. 3", questions[0]["text"])
        self.assertIn("B. 4", questions[0]["text"])
        self.assertEqual(questions[0]["references"], [])
        self.assertEqual(questions[0]["source_pages"], [])

        # assessed giữ nguyên partially_correct; for_planning đổi thành incorrect; lỗi hỏng bị bỏ riêng.
        self.assertEqual(assessed[1]["performance"]["correctness"], "partially_correct")
        self.assertEqual(for_planning[1]["performance"]["correctness"], "incorrect")
        self.assertEqual(assessed[1]["errors"], [VALID_ERROR])
        self.assertEqual(for_planning[1]["errors"], [VALID_ERROR])

        dumped = json.dumps({"q": questions, "a": assessed, "p": for_planning}, ensure_ascii=False)
        for secret in (
            "DAP_AN_BI_MAT_1", "DAP_AN_BI_MAT_2", "LOI_GIAI_BI_MAT_1", "LOI_GIAI_BI_MAT_2",
            "BAI_LAM_THO_1", "BAI_LAM_THO_2", "NHAN_XET_CAU_1", "NHAN_XET_CAU_2",
            "READ_BI_MAT_1", "READ_BI_MAT_2", "LOI_HONG",
        ):
            self.assertNotIn(secret, dumped)

        # Phải qua được validate_assessment.
        validated = validate_assessment(
            {"test_id": "t1", "student_id": "p1", "questions": assessed, "recommendations": []},
            "t1", "p1", [q["id"] for q in questions],
        )
        self.assertEqual(len(validated["questions"]), 2)

        # Exam với diagram_description và 1 dòng kết quả hỏng schema.
        exam_sub = {
            "kind": "exam",
            "paper": None,
            "parsed_questions": [
                {
                    "id": "q1",
                    "label": "Bài 1a",
                    "question_type": "written",
                    "text": "Tính diện tích tam giác.",
                    "options": [],
                    "diagram_description": "Tam giác vuông cạnh 3 cm, 4 cm",
                    "reference_answer": "DAP_AN_EXAM_BI_MAT",
                },
                {
                    "id": "q2",
                    "label": "Bài 1b",
                    "question_type": "written",
                    "text": "Tính chu vi.",
                    "options": [],
                    "diagram_description": "",
                    "reference_answer": None,
                },
            ],
            "result": {
                "questions": [
                    {"exercise_id": "q1", "correctness": "partially_correct", "completion": "complete", "errors": []},
                    {"exercise_id": "q2", "correctness": "sai_schema", "completion": "complete", "errors": []},
                ]
            },
        }
        eq, ea, ep = planning_input(exam_sub)
        self.assertEqual(len(eq), 1)
        self.assertEqual(eq[0]["id"], "q1")
        self.assertEqual((eq[0]["label"], eq[0]["text"]), ("Bài 1a", "Tính diện tích tam giác."))
        self.assertEqual(eq[0]["diagram_description"], "Tam giác vuông cạnh 3 cm, 4 cm")
        self.assertNotIn("DAP_AN_EXAM_BI_MAT", json.dumps(eq, ensure_ascii=False))
        self.assertEqual(ea[0]["performance"]["correctness"], "partially_correct")
        self.assertEqual(ep[0]["performance"]["correctness"], "incorrect")


class NextPlanApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, assignments_router, history_router, generator_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        limiter = patch("app.agents.gemini._reserve_request", new_callable=AsyncMock)
        limiter.start()
        self.addCleanup(limiter.stop)

        settings_p = patch.object(assignments_router, "get_settings", return_value=_fake_settings())
        settings_p.start()
        self.addCleanup(settings_p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.assessment_results")
            cur.execute("DELETE FROM public.submissions")
            cur.execute("DELETE FROM public.assignments")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            self.tree_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES
                  ('gv.np1', %s, 'GV Một', 'teacher', false),
                  ('gv.np2', %s, 'GV Hai', 'teacher', false),
                  ('admin.np', %s, 'Quản trị', 'admin', false)
                RETURNING id
                """,
                (pw_hash, pw_hash, pw_hash),
            )
            users = cur.fetchall()
            self.teacher, self.other_teacher, self.admin = users[0]["id"], users[1]["id"], users[2]["id"]

            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, '5A', 5) RETURNING id",
                (self.teacher,),
            )
            self.classroom = cur.fetchone()["id"]

            self.student_name_secret = "Nguyễn Văn Bí Mật 7788"
            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, %s, 5) RETURNING id",
                (self.classroom, self.student_name_secret),
            )
            self.student_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.student_profiles (student_id, ability_tree_id, plain_text_profile)
                VALUES (%s, %s, 'Hồ sơ ban đầu')
                RETURNING id
                """,
                (self.student_id, self.tree_id),
            )
            self.profile_id = cur.fetchone()["id"]

            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS Không Hồ Sơ', 5) RETURNING id",
                (self.classroom,),
            )
            self.student_no_profile = cur.fetchone()["id"]
            conn.commit()

    def _create_submission(
        self,
        *,
        kind: str = "practice",
        student_id: UUID | None = None,
        status: str = "published",
        mode: str = "paper",
        result: dict | None = None,
        answer_key_key: str | None = None,
        teacher_comment: str | None = "Em cần chú ý đơn vị.",
    ) -> tuple[UUID, UUID]:
        sid = student_id or self.student_id
        paper = None
        parsed_questions = None
        exam_key = None
        if kind == "practice":
            paper = {
                "sections": [
                    {
                        "question_type": "multiple_choice",
                        "exercises": [
                            {
                                "exercise_id": "mc:1",
                                "question": "2 + 2 = ?",
                                "options": {"A": "3", "B": "4", "C": "5", "D": "6"},
                                "answer": "DAP_AN_BI_MAT_MC",
                                "solution": "LOI_GIAI_BI_MAT_MC",
                            }
                        ],
                    },
                    {
                        "question_type": "short_answer",
                        "exercises": [
                            {
                                "exercise_id": "sa:1",
                                "question": "Chu vi hình vuông cạnh 4 cm?",
                                "answer": "DAP_AN_BI_MAT_SA",
                                "solution": "LOI_GIAI_BI_MAT_SA",
                            }
                        ],
                    },
                ]
            }
            default_result = {
                "questions": [
                    {
                        "exercise_id": "mc:1",
                        "number": 1,
                        "correctness": "correct",
                        "completion": "complete",
                        "errors": [],
                        "feedback": "FB_BI_MAT_1",
                        "graded_by": "code",
                        "read_answer": "B",
                    },
                    {
                        "exercise_id": "sa:1",
                        "number": 2,
                        "correctness": "partially_correct",
                        "completion": "complete",
                        "errors": [VALID_ERROR],
                        "feedback": "FB_BI_MAT_2",
                        "graded_by": "ai",
                        "read_answer": "READ_ANSWER_BI_MAT",
                    },
                ]
            }
        else:
            exam_key = "assignments/e/exam.pdf"
            parsed_questions = [
                {
                    "id": "q1",
                    "label": "Câu 1",
                    "question_type": "multiple_choice",
                    "text": "3 + 5 = ?",
                    "options": [{"label": "A", "text": "7"}, {"label": "B", "text": "8"}],
                    "diagram_description": "",
                    "reference_answer": "DAP_AN_EXAM_BI_MAT",
                },
                {
                    "id": "q2",
                    "label": "Bài 1",
                    "question_type": "written",
                    "text": "Tính diện tích hình vuông cạnh 5 cm.",
                    "options": [],
                    "diagram_description": "Hình vuông cạnh 5 cm",
                    "reference_answer": "25 cm²" if answer_key_key else None,
                },
            ]
            default_result = {
                "questions": [
                    {
                        "exercise_id": "q1",
                        "number": 1,
                        "correctness": "correct",
                        "completion": "complete",
                        "errors": [],
                        "feedback": "",
                        "graded_by": "code",
                        "read_answer": "B",
                    },
                    {
                        "exercise_id": "q2",
                        "number": 2,
                        "correctness": "incorrect",
                        "completion": "complete",
                        "errors": [VALID_ERROR],
                        "feedback": "Em tính lại diện tích.",
                        "graded_by": "ai",
                        "read_answer": "READ_EXAM_BI_MAT",
                    },
                ]
            }

        res_payload = default_result if result is None else result
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.assignments
                  (classroom_id, created_by, kind, title, paper, exam_key, answer_key_key, parsed_questions)
                VALUES (%s, %s, %s, 'Bài kiểm tra', %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    self.classroom,
                    self.teacher,
                    kind,
                    Jsonb(paper) if paper is not None else None,
                    exam_key,
                    answer_key_key,
                    Jsonb(parsed_questions) if parsed_questions is not None else None,
                ),
            )
            asg_id = cur.fetchone()["id"]
            submitted_like = status not in ("assigned", "in_progress")
            cur.execute(
                """
                INSERT INTO public.submissions
                  (assignment_id, student_id, status, mode, file_key, answers, result, score,
                   teacher_comment, submitted_at, published_at)
                VALUES (
                  %s, %s, %s, %s, %s, %s, %s, %s, %s,
                  CASE WHEN %s THEN now() ELSE NULL END,
                  CASE WHEN %s = 'published' THEN now() ELSE NULL END
                )
                RETURNING id
                """,
                (
                    asg_id,
                    sid,
                    status,
                    mode if submitted_like else None,
                    "submissions/f.pdf" if (submitted_like and mode == "paper") else None,
                    Jsonb({"sa:1": "ONLINE_ANSWER_BI_MAT"}),
                    Jsonb(res_payload) if status in ("graded", "published") else None,
                    7.5 if status in ("graded", "published") else None,
                    teacher_comment,
                    submitted_like,
                    status,
                ),
            )
            sub_id = cur.fetchone()["id"]
            conn.commit()
        return asg_id, sub_id

    def _patch_httpx(self, handler):
        real_client = httpx.AsyncClient
        return patch.object(
            assignments_router.httpx,
            "AsyncClient",
            side_effect=lambda *a, **kw: real_client(transport=httpx.MockTransport(handler)),
        )

    def test_practice_and_exam_flow_partially_correct_latest_profile_no_secret_leak_history_and_generator_request(self):
        # Cập nhật hồ sơ năng lực mới nhất trước khi tạo đề tiếp theo.
        latest_profile_text = "Hồ sơ MỚI NHẤT học kỳ 2"
        with self.connect() as conn:
            conn.execute(
                "UPDATE public.student_profiles SET plain_text_profile = %s WHERE id = %s",
                (latest_profile_text, self.profile_id),
            )

        asg_id, sub_id = self._create_submission(kind="practice")
        seen_ai_requests: list[dict] = []
        counts = {"multiple_choice": 1, "fill_blank": 0, "short_answer": 1, "written": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            seen_ai_requests.append(payload)
            return _gemini_plan_response(["sa:1"], counts)

        with self._patch_httpx(handler), signed_in(self.app, role="teacher", user_id=self.teacher):
            resp = self.client.post(
                f"/api/assignments/submissions/{sub_id}/next-plan",
                json={"practice_config": counts},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()

        # AI được gọi đúng 1 lần, nhận hồ sơ mới nhất, không nhận đáp án / read_answer / tên học sinh / feedback từng câu.
        self.assertEqual(len(seen_ai_requests), 1)
        ai_raw = json.dumps(seen_ai_requests[0], ensure_ascii=False)
        self.assertIn(latest_profile_text, ai_raw)
        for forbidden in (
            "DAP_AN_BI_MAT_MC", "DAP_AN_BI_MAT_SA", "LOI_GIAI_BI_MAT_MC", "LOI_GIAI_BI_MAT_SA",
            "READ_ANSWER_BI_MAT", "ONLINE_ANSWER_BI_MAT", "FB_BI_MAT_1", "FB_BI_MAT_2",
            self.student_name_secret,
        ):
            self.assertNotIn(forbidden, ai_raw)

        # Câu partially_correct có mặt trong kế hoạch nhưng assessment lưu vẫn giữ partially_correct!
        self.assertEqual(body["source"], "submission")
        self.assertEqual(body["grading_mode"], "answer_key")
        self.assertEqual(body["student_name"], self.student_name_secret)
        self.assertEqual(body["learning_profile"]["plain_text_profile"], latest_profile_text)
        by_qid = {q["question_id"]: q for q in body["assessment"]["questions"]}
        self.assertEqual(by_qid["sa:1"]["performance"]["correctness"], "partially_correct")
        self.assertEqual(body["generation_plan"]["multiple_choice"][0]["target_question_ids"], ["sa:1"])
        self.assertEqual(body["assessment"]["test_id"], str(asg_id))
        self.assertEqual(body["assessment"]["student_id"], str(self.profile_id))

        # Trả đúng hình dạng GET /api/assessments/{id} và xuất hiện trong GET /api/profiles/{id}/assessments với has_plan=True.
        with signed_in(self.app, role="teacher", user_id=self.teacher):
            fetched = self.client.get(f"/api/assessments/{body['id']}")
            hist = self.client.get(f"/api/profiles/{self.profile_id}/assessments")
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json(), body)
        self.assertEqual(hist.status_code, 200, hist.text)
        hist_item = next(item for item in hist.json()["items"] if item["id"] == body["id"])
        self.assertEqual((hist_item["source"], hist_item["has_plan"]), ("submission", True))
        self.assertEqual(hist_item["correctness_counts"]["partially_correct"], 1)

        # Lắp được thành GeneratorRequest hợp lệ.
        groups = [
            {
                "group_id": f"g{idx}",
                "source_question_ids": rec["target_question_ids"],
                "query": f"Ôn tập: {rec['recommendation']}",
                "recommend_type": rec["recommend_type"],
                "recommendation": rec["recommendation"],
            }
            for idx, rec in enumerate(body["assessment"]["recommendations"], start=1)
        ]
        gen_req = GeneratorRequest.model_validate({
            "grade_level": body["learning_profile"]["grade_level"],
            "groups": groups,
            "learning_profile": body["learning_profile"],
            "practice_config": body["practice_config"],
            "generation_plan": body["generation_plan"],
            "assessment_run_id": str(body["run_id"]),
            "student_profile_id": str(body["profile_id"]),
        })
        self.assertEqual(gen_req.grade_level, 5)

        # Kiểm tra đề kiểm tra (exam) không có tệp đáp án -> grading_mode='self', và có đáp án -> 'answer_key'.
        for key, expected_mode in ((None, "self"), ("assignments/e/key.pdf", "answer_key")):
            with self.subTest(answer_key=key):
                _, exam_sub = self._create_submission(kind="exam", answer_key_key=key)
                with self._patch_httpx(lambda _r: _gemini_plan_response(["q2"], counts)), signed_in(
                    self.app, role="teacher", user_id=self.teacher
                ):
                    r_exam = self.client.post(
                        f"/api/assignments/submissions/{exam_sub}/next-plan",
                        json={"practice_config": counts},
                    )
                self.assertEqual(r_exam.status_code, 200, r_exam.text)
                self.assertEqual((r_exam.json()["source"], r_exam.json()["grading_mode"]), ("submission", expected_mode))

    def test_validation_preconditions_all_correct_and_permissions_without_calling_ai(self):
        _, sub_pub = self._create_submission(kind="practice", status="published")
        _, sub_graded = self._create_submission(kind="practice", status="graded")
        _, sub_no_prof = self._create_submission(kind="practice", student_id=self.student_no_profile, status="published")
        all_correct = {
            "questions": [
                {"exercise_id": "mc:1", "number": 1, "correctness": "correct", "completion": "complete", "errors": []},
                {"exercise_id": "sa:1", "number": 2, "correctness": "correct", "completion": "complete", "errors": []},
            ]
        }
        _, sub_perfect = self._create_submission(kind="practice", status="published", result=all_correct)

        cfg = {"multiple_choice": 1, "fill_blank": 0, "short_answer": 0, "written": 0}
        with self._patch_httpx(lambda _r: self.fail("Không được gọi AI")):
            with signed_in(self.app, role="teacher", user_id=self.teacher):
                # Tổng số câu = 0 -> 422 tiếng Việt.
                r_zero = self.client.post(
                    f"/api/assignments/submissions/{sub_pub}/next-plan",
                    json={"practice_config": {"multiple_choice": 0, "fill_blank": 0, "short_answer": 0, "written": 0}},
                )
                self.assertEqual(r_zero.status_code, 422, r_zero.text)
                self.assertIn("ít nhất 1 câu", r_zero.text)

                # Chưa công bố -> 409.
                r_unpub = self.client.post(
                    f"/api/assignments/submissions/{sub_graded}/next-plan",
                    json={"practice_config": cfg},
                )
                self.assertEqual(r_unpub.status_code, 409)
                self.assertEqual(r_unpub.json()["detail"], "Hãy công bố kết quả trước khi tạo đề tiếp theo.")

                # Chưa có hồ sơ -> 409.
                r_noprof = self.client.post(
                    f"/api/assignments/submissions/{sub_no_prof}/next-plan",
                    json={"practice_config": cfg},
                )
                self.assertEqual(r_noprof.status_code, 409)
                self.assertEqual(r_noprof.json()["detail"], "Học sinh chưa có hồ sơ năng lực.")

                # Làm đúng hết -> 409.
                r_perf = self.client.post(
                    f"/api/assignments/submissions/{sub_perfect}/next-plan",
                    json={"practice_config": cfg},
                )
                self.assertEqual(r_perf.status_code, 409)
                self.assertEqual(r_perf.json()["detail"], "Học sinh làm đúng hết, chưa có lỗi để luyện thêm.")

            # Giáo viên khác -> 404; học sinh -> 403.
            with signed_in(self.app, role="teacher", user_id=self.other_teacher):
                self.assertEqual(
                    self.client.post(f"/api/assignments/submissions/{sub_pub}/next-plan", json={"practice_config": cfg}).status_code,
                    404,
                )
            with signed_in(self.app, role="student", user_id=uuid4(), student_id=self.student_id):
                self.assertEqual(
                    self.client.post(f"/api/assignments/submissions/{sub_pub}/next-plan", json={"practice_config": cfg}).status_code,
                    403,
                )

    def test_ai_failure_keeps_existing_row_repeat_and_concurrent_calls_keep_single_row_and_run_id(self):
        _, sub_id = self._create_submission(kind="practice", status="published")
        cfg1 = {"multiple_choice": 1, "fill_blank": 0, "short_answer": 0, "written": 0}
        cfg2 = {"multiple_choice": 2, "fill_blank": 0, "short_answer": 1, "written": 0}

        # 1. AI hỏng khi chưa có dòng nào -> 502 và không lưu gì.
        with self._patch_httpx(lambda _r: httpx.Response(400, json={"error": {"message": "bad"}})), signed_in(
            self.app, role="teacher", user_id=self.teacher
        ):
            r_fail = self.client.post(
                f"/api/assignments/submissions/{sub_id}/next-plan",
                json={"practice_config": cfg1},
            )
        self.assertEqual(r_fail.status_code, 502)
        self.assertEqual(r_fail.json()["detail"], "AI chưa lập được kế hoạch. Hãy thử lại sau ít phút.")
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM public.assessment_results WHERE submission_id = %s", (sub_id,)).fetchone()["n"]
        self.assertEqual(count, 0)

        # 2. Lần đầu thành công -> tạo 1 dòng.
        with self._patch_httpx(lambda _r: _gemini_plan_response(["sa:1"], cfg1)), signed_in(
            self.app, role="teacher", user_id=self.teacher
        ):
            r1 = self.client.post(f"/api/assignments/submissions/{sub_id}/next-plan", json={"practice_config": cfg1})
        self.assertEqual(r1.status_code, 200, r1.text)
        first = r1.json()

        # 3. AI hỏng sau khi đã có dòng -> 502 và dòng cũ vẫn nguyên vẹn.
        with self._patch_httpx(lambda _r: httpx.Response(400, json={"error": {"message": "bad"}})), signed_in(
            self.app, role="teacher", user_id=self.teacher
        ):
            r_fail2 = self.client.post(f"/api/assignments/submissions/{sub_id}/next-plan", json={"practice_config": cfg2})
        self.assertEqual(r_fail2.status_code, 502)
        with signed_in(self.app, role="teacher", user_id=self.teacher):
            still_first = self.client.get(f"/api/assessments/{first['id']}").json()
        self.assertEqual(still_first["practice_config"], cfg1)

        # 4. Gọi lại lần 2 -> giữ nguyên id và run_id, cập nhật practice_config, chỉ có 1 dòng.
        with self._patch_httpx(lambda _r: _gemini_plan_response(["sa:1"], cfg2)), signed_in(
            self.app, role="teacher", user_id=self.teacher
        ):
            r2 = self.client.post(f"/api/assignments/submissions/{sub_id}/next-plan", json={"practice_config": cfg2})
        self.assertEqual(r2.status_code, 200, r2.text)
        second = r2.json()
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertEqual(second["practice_config"], cfg2)

        # 5. Gọi hai lần cùng lúc trên bài mới -> chỉ còn 1 dòng, cả hai đều 200 và cùng run_id.
        _, sub_race = self._create_submission(kind="practice", status="published")
        barrier = threading.Barrier(2)

        def concurrent_handler(_request: httpx.Request) -> httpx.Response:
            barrier.wait(timeout=5)
            return _gemini_plan_response(["sa:1"], cfg1)

        def call_once():
            # Không dùng "with": lifespan sẽ mở kết nối và tiến trình chấm nền tới database thật trong .env.
            return TestClient(self.app).post(
                f"/api/assignments/submissions/{sub_race}/next-plan",
                json={"practice_config": cfg1},
            )

        with self._patch_httpx(concurrent_handler), signed_in(self.app, role="teacher", user_id=self.teacher):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1, f2 = pool.submit(call_once), pool.submit(call_once)
                res1, res2 = f1.result(timeout=15), f2.result(timeout=15)

        self.assertEqual((res1.status_code, res2.status_code), (200, 200))
        self.assertEqual(res1.json()["id"], res2.json()["id"])
        self.assertEqual(res1.json()["run_id"], res2.json()["run_id"])
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, run_id, materials FROM public.assessment_results WHERE submission_id = %s",
                (sub_race,),
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["materials"])

    def test_unpublish_during_ai_call_returns_409_and_does_not_save(self):
        _, sub_id = self._create_submission(kind="practice", status="published")
        cfg = {"multiple_choice": 1, "fill_blank": 0, "short_answer": 0, "written": 0}

        def handler_that_unpublishes(_request: httpx.Request) -> httpx.Response:
            with self.connect() as conn:
                conn.execute("UPDATE public.submissions SET status = 'graded', published_at = NULL WHERE id = %s", (sub_id,))
            return _gemini_plan_response(["sa:1"], cfg)

        with self._patch_httpx(handler_that_unpublishes), signed_in(self.app, role="teacher", user_id=self.teacher):
            resp = self.client.post(
                f"/api/assignments/submissions/{sub_id}/next-plan",
                json={"practice_config": cfg},
            )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["detail"], "Kết quả vừa thay đổi. Hãy thử lại.")
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM public.assessment_results WHERE submission_id = %s", (sub_id,)).fetchone()["n"]
        self.assertEqual(count, 0)

    def test_read_assessment_materials_skips_warning_for_submission_source_and_keeps_warning_for_unknown(self):
        _, sub_id = self._create_submission(kind="practice", status="published")
        cfg = {"multiple_choice": 1, "fill_blank": 0, "short_answer": 0, "written": 0}

        with self._patch_httpx(lambda _r: _gemini_plan_response(["sa:1"], cfg)), signed_in(
            self.app, role="teacher", user_id=self.teacher
        ):
            created = self.client.post(
                f"/api/assignments/submissions/{sub_id}/next-plan",
                json={"practice_config": cfg},
            ).json()

        # Nguồn submission: học liệu rỗng và KHÔNG có cảnh báo.
        payload_sub = SimpleNamespace(
            assessment_run_id=str(created["run_id"]),
            student_profile_id=str(self.profile_id),
        )
        mats, warn = asyncio.run(generator_router.read_assessment_materials(payload_sub))
        self.assertEqual(mats, {"node_ids_by_question": {}, "nodes_by_id": {}})
        self.assertIsNone(warn)

        # run_id lạ (UUID không có trong DB) và run_id không phải UUID: vẫn cảnh báo như cũ.
        for unknown_run in (str(uuid4()), "not-a-uuid-run"):
            with self.subTest(run_id=unknown_run):
                payload_unknown = SimpleNamespace(
                    assessment_run_id=unknown_run,
                    student_profile_id=str(self.profile_id),
                )
                mats2, warn2 = asyncio.run(generator_router.read_assessment_materials(payload_unknown))
                self.assertEqual(mats2, {"node_ids_by_question": {}, "nodes_by_id": {}})
                self.assertIsNotNone(warn2)
                self.assertIn("Không đọc được học liệu", warn2)

        # DB lỗi khi tra cứu vẫn rơi về đường đọc tệp & cảnh báo như cũ, không ném 500.
        with patch.object(generator_router, "get_conn", side_effect=RuntimeError("db down")):
            mats3, warn3 = asyncio.run(generator_router.read_assessment_materials(payload_sub))
        self.assertEqual(mats3, {"node_ids_by_question": {}, "nodes_by_id": {}})
        self.assertIsNotNone(warn3)


if __name__ == "__main__":
    unittest.main()

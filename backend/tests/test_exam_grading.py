import asyncio
import io
import json
import time
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

import httpx
from PIL import Image
from psycopg.types.json import Jsonb

from app import grading_worker as worker
from app.agents.assessment_baseline import AnswerReaderError
from app.agents.exam_reader import read_exam
from app.agents.submission_grader import GRADER_INSTRUCTION, grade_answers
from app.paper_upload import build_submission_pdf
from app.papers import exam_questions
from app.submission_grading import grade_paper_exam, grade_paper_practice
from tests.submission_fixtures import PAPER, SubmissionTestCase


def _settings():
    return SimpleNamespace(
        gemini_base_url="https://example.test/v1beta",
        gemini_api_key="fake-key",
        assessment_model="gemini-3.5-flash-lite",
        assessment_concurrency=2,
    )


def _make_pdf(color=(240, 240, 240), size=(240, 320)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=80)
    return build_submission_pdf([("trang1.jpg", buf.getvalue())])


def _gemini_response(payload: dict | str, *, finish_reason: str = "STOP") -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return httpx.Response(
        200,
        json={
            "candidates": [{"finishReason": finish_reason, "content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 8, "totalTokenCount": 20},
        },
    )


def _readback_item(
    question_id: str,
    *,
    question_type: str = "written_solution",
    student_selection: str | None = None,
    student_answer: list[str] | None = None,
    answer_completion: str = "complete",
    reading_status: str = "readable",
) -> dict:
    return {
        "question_id": question_id,
        "part_label": "",
        "part_id": "",
        "question_type": question_type,
        "question_text": f"Đề {question_id}",
        "options": [],
        "selection_mark": "khoanh" if student_selection else None,
        "student_selection": student_selection,
        "student_answer": list(student_answer or []),
        "answer_completion": answer_completion,
        "reading_status": reading_status,
    }


def _exam_q(
    label: str,
    question_type: str,
    text: str,
    *,
    options: list[dict] | None = None,
    diagram_description: str = "",
    reference_answer: str | None = None,
) -> dict:
    return {
        "label": label,
        "question_type": question_type,
        "text": text,
        "options": list(options or []),
        "diagram_description": diagram_description,
        "reference_answer": reference_answer,
    }


class ExamReaderAndGradingUnitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        limiter = patch("app.agents.gemini._reserve_request", new_callable=AsyncMock)
        limiter.start()
        self.addCleanup(limiter.stop)
        self.exam_pdf = _make_pdf((235, 240, 250))
        self.student_pdf = _make_pdf((250, 245, 235))

    async def test_read_exam_assigns_ids_dedupes_labels_fixes_bad_options_and_strips_fabricated_answers(self):
        # Không có đáp án: model cố bịa reference_answer -> bắt buộc ép về None.
        # Trùng nhãn "Câu 2", nhãn trống, phương án trùng nhãn và <2 phương án.
        model_questions = [
            _exam_q(
                "  Câu 2  ",
                "multiple_choice",
                "  4 × 5 = ?  ",
                options=[{"label": "A", "text": " 10 "}, {"label": "B", "text": " 20 "}],
                diagram_description="  ",
                reference_answer="B",
            ),
            _exam_q(
                "Câu 2",
                "multiple_choice",
                "Chọn số chẵn:",
                options=[{"label": "A", "text": "2"}, {"label": "A", "text": "4"}],
                reference_answer="A",
            ),
            _exam_q(
                "Câu 2",
                "multiple_choice",
                "Chỉ có một phương án:",
                options=[{"label": "A", "text": "7"}],
                reference_answer="A",
            ),
            _exam_q(
                "   ",
                "written",
                "  Tính diện tích hình thang  ",
                diagram_description="  Hình thang đáy 4 cm và 6 cm  ",
                reference_answer="Bịa đáp án",
            ),
        ]
        seen_requests: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(json.loads(request.content))
            return _gemini_response({"questions": model_questions})

        exam_parts = [{"type": "text", "text": "Đề mẫu"}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            parsed = await read_exam(client, _settings(), exam=exam_parts, answer_key=None)

        self.assertEqual(len(seen_requests), 1)
        self.assertEqual(seen_requests[0]["generationConfig"]["responseJsonSchema"]["title"], "ExamOutput")
        self.assertEqual([q["id"] for q in parsed], ["q1", "q2", "q3", "q4"])
        self.assertEqual([q["label"] for q in parsed], ["Câu 2", "Câu 2 (2)", "Câu 2 (3)", "Câu 4"])
        self.assertEqual([q["reference_answer"] for q in parsed], [None, None, None, None])

        # q1 giữ nguyên multiple_choice, đã cắt khoảng trắng.
        self.assertEqual(parsed[0]["question_type"], "multiple_choice")
        self.assertEqual(parsed[0]["text"], "4 × 5 = ?")
        self.assertEqual(parsed[0]["options"], [{"label": "A", "text": "10"}, {"label": "B", "text": "20"}])

        # q2 (trùng nhãn phương án) và q3 (<2 phương án) đổi thành short_answer, nối phương án vào text.
        self.assertEqual(parsed[1]["question_type"], "short_answer")
        self.assertEqual(parsed[1]["options"], [])
        self.assertEqual(parsed[1]["text"], "Chọn số chẵn:\nA. 2\nA. 4")

        self.assertEqual(parsed[2]["question_type"], "short_answer")
        self.assertEqual(parsed[2]["options"], [])
        self.assertEqual(parsed[2]["text"], "Chỉ có một phương án:\nA. 7")

        self.assertEqual(parsed[3]["diagram_description"], "Hình thang đáy 4 cm và 6 cm")

        # Có đáp án: giữ reference_answer (đã cắt khoảng trắng).
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with_key = await read_exam(
                client,
                _settings(),
                exam=exam_parts,
                answer_key=[{"type": "text", "text": "Đáp án: Câu 2 B"}],
            )
        self.assertEqual(with_key[0]["reference_answer"], "B")
        self.assertEqual(with_key[3]["reference_answer"], "Bịa đáp án")

    async def test_read_exam_rejects_truncated_blocked_bad_json_and_zero_questions(self):
        bad_cases = (
            ({"questions": [_exam_q("Câu 1", "written", "Tính 1+1")]}, "MAX_TOKENS"),
            ({"questions": [_exam_q("Câu 1", "written", "Tính 1+1")]}, "SAFETY"),
            ("{khong phai json", "STOP"),
            ({"questions": []}, "STOP"),
            ({"questions": [_exam_q("Câu 1", "written", "   ")]}, "STOP"),
        )
        for payload, finish in bad_cases:
            with self.subTest(finish=finish, payload=str(payload)[:40]):
                def handler(_req: httpx.Request, p=payload, f=finish) -> httpx.Response:
                    return _gemini_response(p, finish_reason=f)

                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    with self.assertRaises(AnswerReaderError):
                        await read_exam(client, _settings(), exam=[{"type": "text", "text": "Đề"}], answer_key=None)

    def test_exam_questions_converts_valid_and_skips_corrupt_entries(self):
        corrupt_and_valid = [
            "khong phai dict",
            123,
            {"id": "bad1", "question_type": "written", "text": "   "},
            {"id": "bad2", "question_type": "invalid_type", "text": "Đề lỗi loại"},
            {
                "id": "q1",
                "label": "Câu 1 (Phần I)",
                "question_type": "multiple_choice",
                "text": "4 × 5 = ?",
                "options": [{"label": "A", "text": "10"}, {"label": "B", "text": "20"}],
                "diagram_description": "",
                "reference_answer": "B",
            },
            # Trùng id q1 -> bỏ qua.
            {"id": "q1", "label": "Trùng", "question_type": "written", "text": "Bị bỏ"},
            {
                "id": "q2",
                "label": "Bài 1",
                "question_type": "written",
                "text": "Tính diện tích tam giác ABC.",
                "options": [],
                "diagram_description": "Tam giác vuông tại A, AB=3cm, AC=4cm",
                "reference_answer": None,
            },
            # MC chỉ có 1 phương án trong dữ liệu hỏng -> đổi thành short_answer, bỏ options.
            {
                "id": "q3",
                "label": "",
                "question_type": "multiple_choice",
                "text": "Câu hỏng phương án",
                "options": [{"label": "A", "text": "1"}],
                "diagram_description": "",
                "reference_answer": "1",
            },
        ]
        result = exam_questions(corrupt_and_valid)
        self.assertEqual([(q.exercise_id, q.number, q.question_type) for q in result], [
            ("q1", 1, "multiple_choice"),
            ("q2", 2, "written"),
            ("q3", 3, "short_answer"),
        ])
        self.assertEqual(result[0].exercise, {
            "question": "4 × 5 = ?",
            "answer": "B",
            "solution": "",
            "label": "Câu 1 (Phần I)",
            "options": {"A": "10", "B": "20"},
        })
        self.assertEqual(result[1].exercise, {
            "question": "Tính diện tích tam giác ABC.\nMô tả hình: Tam giác vuông tại A, AB=3cm, AC=4cm",
            "answer": "",
            "solution": "",
            "label": "Bài 1",
        })
        self.assertNotIn("options", result[2].exercise)
        self.assertEqual(result[2].exercise["label"], "Câu 3")

        for bad_top in (None, {}, "text", 42, []):
            self.assertEqual(exam_questions(bad_top), [])

    async def test_grade_paper_exam_mc_with_and_without_key_context_parts_and_no_answer_leak(self):
        secret_key_text = "DAP_AN_BI_MAT_EXAM_7711"
        parsed = [
            {
                "id": "q1",
                "label": "Câu 1",
                "question_type": "multiple_choice",
                "text": "2 + 2 = ?",
                "options": [{"label": "A", "text": "3"}, {"label": "B", "text": "4"}],
                "diagram_description": "",
                "reference_answer": "Đáp án B",
            },
            {
                "id": "q2",
                "label": "Câu 2",
                "question_type": "multiple_choice",
                "text": "4 × 5 = ?",
                "options": [{"label": "A", "text": "10"}, {"label": "B", "text": "20"}, {"label": "C", "text": "30"}],
                "diagram_description": "",
                "reference_answer": None,
            },
            {
                "id": "q3",
                "label": "Bài 1",
                "question_type": "written",
                "text": "Tính chu vi hình chữ nhật.",
                "options": [],
                "diagram_description": "Chiều dài 6 cm, chiều rộng 4 cm",
                "reference_answer": f"{secret_key_text}: 20 cm (nửa điểm nếu đúng công thức)",
            },
        ]
        seen_requests: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            seen_requests.append(payload)
            title = payload["generationConfig"]["responseJsonSchema"]["title"]
            if title == "ReaderOutput":
                return _gemini_response({
                    "readback": [
                        _readback_item("q1", question_type="multiple_choice", student_selection="B"),
                        _readback_item("q2", question_type="multiple_choice", student_selection="(B)"),
                        _readback_item("q3", question_type="written_solution", student_answer=["(6 + 4) × 2 = 20 cm"]),
                    ]
                })
            self.assertEqual(title, "GradingOutput")
            return _gemini_response({
                "results": [
                    {
                        "question_id": "q2",
                        "student_result": "B. 20",
                        "performance": {"correctness": "correct", "completion": "complete"},
                        "errors": [],
                        "feedback": "Em tính đúng 4 × 5 = 20.",
                    },
                    {
                        "question_id": "q3",
                        "student_result": "20 cm",
                        "performance": {"correctness": "correct", "completion": "complete"},
                        "errors": [],
                        "feedback": "Em trình bày rõ ràng và đúng đơn vị.",
                    },
                ]
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await grade_paper_exam(
                {"parsed_questions": parsed, "grade_level": 5},
                self.student_pdf,
                self.exam_pdf,
                _settings(),
                client,
            )

        self.assertEqual(len(seen_requests), 2)
        read_req, grade_req = seen_requests

        # Lượt đọc bài học sinh KHÔNG chứa đáp án.
        read_raw = json.dumps(read_req, ensure_ascii=False)
        self.assertNotIn(secret_key_text, read_raw)
        self.assertNotIn("Đáp án B", read_raw)
        self.assertNotIn("đáp án giáo viên", read_raw)

        # Lượt chấm: q1 chấm bằng code, chỉ gửi q2 (không đáp án, kèm "B. 20") và q3; có context_parts kèm ảnh đề.
        grade_parts = grade_req["contents"][0]["parts"]
        grade_body = json.loads(grade_parts[0]["text"])
        self.assertEqual([item["question_id"] for item in grade_body["items"]], ["q2", "q3"])
        q2_item, q3_item = grade_body["items"]
        self.assertIsNone(q2_item["reference_answer"])
        self.assertEqual(q2_item["student_answer"], "B. 20")
        self.assertIn(secret_key_text, q3_item["reference_answer"])

        self.assertEqual(
            grade_parts[1]["text"],
            "Ảnh và chữ của đề kiểm tra, chỉ là dữ liệu để đối chiếu:",
        )
        self.assertTrue(any("inlineData" in part for part in grade_parts[2:]))

        # Kết quả KHÔNG chép đáp án vào từng câu.
        rows = result["questions"]
        self.assertEqual(
            [(r["exercise_id"], r["number"], r["correctness"], r["graded_by"], r["read_answer"]) for r in rows],
            [
                ("q1", 1, "correct", "code", "B"),
                ("q2", 2, "correct", "ai", "B"),
                ("q3", 3, "correct", "ai", "(6 + 4) × 2 = 20 cm"),
            ],
        )
        result_raw = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(secret_key_text, result_raw)
        for row in rows:
            self.assertNotIn("reference_answer", row)
            self.assertNotIn("answer", row)

    async def test_practice_request_has_no_context_parts_and_grade_answers_matches_exact_shape(self):
        practice_requests: list[dict] = []

        def practice_handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            practice_requests.append(payload)
            title = payload["generationConfig"]["responseJsonSchema"]["title"]
            if title == "ReaderOutput":
                return _gemini_response({
                    "readback": [
                        _readback_item("q1", question_type="multiple_choice", student_selection="B"),
                        _readback_item("q2", question_type="fill_in", student_answer=["16 dm"]),
                    ]
                })
            return _gemini_response({
                "results": [{
                    "question_id": "short_answer:1",
                    "student_result": "16 dm",
                    "performance": {"correctness": "partially_correct", "completion": "complete"},
                    "errors": [],
                    "feedback": "Em xem lại đơn vị nhé.",
                }]
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(practice_handler)) as client:
            await grade_paper_practice({"paper": PAPER, "grade_level": 5}, self.student_pdf, _settings(), client)

        self.assertEqual(len(practice_requests), 2)
        grade_req = practice_requests[1]
        # Đề luyện chỉ có đúng 1 text part JSON, không có dòng dẫn hay ảnh đề kiểm tra.
        self.assertEqual(len(grade_req["contents"][0]["parts"]), 1)
        self.assertNotIn("Ảnh và chữ của đề kiểm tra", json.dumps(grade_req, ensure_ascii=False))

        # So sánh trực tiếp grade_answers khi không truyền context_parts.
        direct_requests: list[dict] = []

        def direct_handler(request: httpx.Request) -> httpx.Response:
            direct_requests.append(json.loads(request.content))
            return _gemini_response({
                "results": [{
                    "question_id": "short_answer:1",
                    "student_result": "16 dm",
                    "performance": {"correctness": "partially_correct", "completion": "complete"},
                    "errors": [],
                    "feedback": "Em xem lại đơn vị nhé.",
                }]
            })

        expected_item = {
            "question_id": "short_answer:1",
            "question_type": "short_answer",
            "question": "Chu vi hình vuông cạnh 4 cm?",
            "reference_answer": "16 cm",
            "solution": "4 × 4 = 16",
            "student_answer": "16 dm",
        }
        async with httpx.AsyncClient(transport=httpx.MockTransport(direct_handler)) as client:
            await grade_answers(client, _settings(), grade_level=5, items=[expected_item])
        self.assertEqual(direct_requests[0], grade_req)
        self.assertIn(
            "reference_answer=null nghĩa là giáo viên chưa đưa đáp án: tự giải cẩn thận và kiểm tra lại trước khi chấm; không chắc thì unknown.",
            GRADER_INSTRUCTION,
        )
        self.assertIn(
            "Đáp án mẫu có thể kèm hướng dẫn chấm của giáo viên; làm theo khi xét đúng một phần.",
            GRADER_INSTRUCTION,
        )


class ExamGradingWorkerTests(SubmissionTestCase):
    patched_modules = (worker,)

    def setUp(self) -> None:
        super().setUp()
        for name, value in (("IDLE_SECONDS", 0.05), ("DATABASE_RETRY_SECONDS", 0.05), ("RETRY_DELAYS", (0.01, 0.01))):
            p = patch.object(worker, name, value)
            p.start()
            self.addCleanup(p.stop)
        limiter = patch("app.agents.gemini._reserve_request", new_callable=AsyncMock)
        limiter.start()
        self.addCleanup(limiter.stop)
        self.exam_pdf = _make_pdf((230, 240, 250))
        self.key_pdf = _make_pdf((245, 250, 230))
        self.student_pdf_1 = _make_pdf((250, 235, 235))
        self.student_pdf_2 = _make_pdf((235, 250, 235))

    def _add_exam(
        self,
        *,
        exam_key: str = "assignments/e1/exam.pdf",
        answer_key_key: str | None = "assignments/e1/answer-key.pdf",
        parsed_questions: object = None,
    ) -> UUID:
        with self.connect() as conn:
            return conn.execute(
                """
                INSERT INTO public.assignments
                  (classroom_id, created_by, kind, title, exam_key, answer_key_key, parsed_questions)
                VALUES (%s, %s, 'exam', 'Đề kiểm tra 15 phút', %s, %s, %s)
                RETURNING id
                """,
                (
                    self.classroom,
                    self.teacher,
                    exam_key,
                    answer_key_key,
                    Jsonb(parsed_questions) if parsed_questions is not None else None,
                ),
            ).fetchone()["id"]

    def _assignment_row(self, assignment_id: UUID) -> dict:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM public.assignments WHERE id = %s", (assignment_id,)).fetchone()

    def _run_worker_until(self, done, *, handler, cancel: bool = False, timeout: float = 8.0) -> None:
        async def main():
            stop = asyncio.Event()
            task = asyncio.create_task(worker.run_worker(stop))
            deadline = time.monotonic() + timeout
            while not done():
                self.assertFalse(task.done(), "worker đã chết")
                self.assertLess(time.monotonic(), deadline, "worker không xong kịp")
                await asyncio.sleep(0.02)
            stop.set()
            if cancel:
                task.cancel()
            await asyncio.gather(task, return_exceptions=cancel)

        real_async_client = httpx.AsyncClient

        def fake_async_client(*_args, **_kwargs):
            return real_async_client(transport=httpx.MockTransport(handler))

        with patch.object(worker, "get_settings", return_value=_settings()), \
             patch.object(worker.httpx, "AsyncClient", side_effect=fake_async_client):
            asyncio.run(main())

    def test_two_submissions_same_exam_read_exam_once_and_exam_reader_never_sees_student_file(self):
        exam_asg = self._add_exam()
        sub1 = self.add("submitted", assignment=exam_asg, mode="paper", file_key="submissions/s1.pdf")
        sub2 = self.add("submitted", assignment=exam_asg, mode="paper", file_key="submissions/s2.pdf")

        files = {
            "assignments/e1/exam.pdf": self.exam_pdf,
            "assignments/e1/answer-key.pdf": self.key_pdf,
            "submissions/s1.pdf": self.student_pdf_1,
            "submissions/s2.pdf": self.student_pdf_2,
        }
        storage_reads: list[str] = []

        def fake_get_object(key: str) -> tuple[bytes, str]:
            storage_reads.append(key)
            if key not in files:
                raise FileNotFoundError(key)
            return files[key], "application/pdf"

        call_schemas: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            title = payload["generationConfig"]["responseJsonSchema"]["title"]
            call_schemas.append(title)
            if title == "ExamOutput":
                raw = json.dumps(payload, ensure_ascii=False)
                # Lượt đọc đề KHÔNG chứa bài học sinh.
                self.assertNotIn("Bài làm học sinh", raw)
                return _gemini_response({
                    "questions": [
                        _exam_q(
                            "Câu 1",
                            "multiple_choice",
                            "2 + 2 = ?",
                            options=[{"label": "A", "text": "3"}, {"label": "B", "text": "4"}],
                            reference_answer="B",
                        ),
                        _exam_q(
                            "Câu 2",
                            "written",
                            "Tính 12 × 5",
                            reference_answer="60",
                        ),
                    ]
                })
            if title == "ReaderOutput":
                raw = json.dumps(payload, ensure_ascii=False)
                self.assertNotIn("Đáp án giáo viên", raw)
                return _gemini_response({
                    "readback": [
                        _readback_item("q1", question_type="multiple_choice", student_selection="B"),
                        _readback_item("q2", question_type="written_solution", student_answer=["12 × 5 = 60"]),
                    ]
                })
            self.assertEqual(title, "GradingOutput")
            return _gemini_response({
                "results": [{
                    "question_id": "q2",
                    "student_result": "60",
                    "performance": {"correctness": "correct", "completion": "complete"},
                    "errors": [],
                    "feedback": "Em tính đúng rồi.",
                }]
            })

        with patch.object(worker.storage_service, "get_object_bytes", side_effect=fake_get_object):
            self._run_worker_until(
                lambda: self.row(sub1)["status"] == "graded" and self.row(sub2)["status"] == "graded",
                handler=handler,
            )

        # Tổng: 1 lượt ExamOutput + 2 bài × (1 ReaderOutput + 1 GradingOutput) = 5 lượt.
        self.assertEqual(call_schemas, ["ExamOutput", "ReaderOutput", "GradingOutput", "ReaderOutput", "GradingOutput"])
        # Tệp đáp án chỉ tải đúng 1 lần (cho bài đầu tiên).
        self.assertEqual(storage_reads.count("assignments/e1/answer-key.pdf"), 1)
        saved_parsed = self._assignment_row(exam_asg)["parsed_questions"]
        self.assertEqual([q["id"] for q in saved_parsed], ["q1", "q2"])
        for sid in (sub1, sub2):
            row = self.row(sid)
            self.assertEqual((row["status"], row["score"], row["attempts"]), ("graded", Decimal("10.00"), 1))

    def test_retry_after_grading_failure_does_not_reread_exam(self):
        exam_asg = self._add_exam(answer_key_key=None)
        sub = self.add("submitted", assignment=exam_asg, mode="paper", file_key="submissions/retry.pdf")

        files = {
            "assignments/e1/exam.pdf": self.exam_pdf,
            "submissions/retry.pdf": self.student_pdf_1,
        }
        call_schemas: list[str] = []
        reader_attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal reader_attempts
            payload = json.loads(request.content)
            title = payload["generationConfig"]["responseJsonSchema"]["title"]
            call_schemas.append(title)
            if title == "ExamOutput":
                return _gemini_response({
                    "questions": [
                        _exam_q(
                            "Câu 1",
                            "multiple_choice",
                            "2 + 2 = ?",
                            options=[{"label": "A", "text": "3"}, {"label": "B", "text": "4"}],
                        )
                    ]
                })
            if title == "ReaderOutput":
                reader_attempts += 1
                if reader_attempts == 1:
                    return _gemini_response("{bad json")
                return _gemini_response({
                    "readback": [_readback_item("q1", question_type="multiple_choice", student_selection="B")]
                })
            return _gemini_response({
                "results": [{
                    "question_id": "q1",
                    "student_result": "B. 4",
                    "performance": {"correctness": "correct", "completion": "complete"},
                    "errors": [],
                    "feedback": "Đúng rồi.",
                }]
            })

        with patch.object(worker.storage_service, "get_object_bytes", side_effect=lambda k: (files[k], "application/pdf")):
            self._run_worker_until(lambda: self.row(sub)["status"] == "graded", handler=handler)

        # Lần 1: ExamOutput (lưu ngay) -> ReaderOutput 503. Lần 2: bỏ qua ExamOutput, chạy ReaderOutput -> GradingOutput.
        self.assertEqual(call_schemas.count("ExamOutput"), 1)
        self.assertEqual(call_schemas, ["ExamOutput", "ReaderOutput", "ReaderOutput", "GradingOutput"])
        self.assertEqual(self.row(sub)["attempts"], 2)

    def test_save_parsed_questions_race_never_overwrites_existing(self):
        exam_asg = self._add_exam()
        first_batch = [{"id": "q1", "label": "Câu 1", "question_type": "written", "text": "Bản đầu", "options": [], "diagram_description": "", "reference_answer": None}]
        second_batch = [{"id": "q1", "label": "Câu 1", "question_type": "written", "text": "Bản sau", "options": [], "diagram_description": "", "reference_answer": None}]

        with self.connect() as conn1:
            saved1 = worker.save_parsed_questions(conn1, exam_asg, first_batch)
            conn1.commit()
        with self.connect() as conn2:
            saved2 = worker.save_parsed_questions(conn2, exam_asg, second_batch)
            conn2.commit()

        self.assertEqual(saved1, first_batch)
        self.assertEqual(saved2, first_batch)
        self.assertEqual(self._assignment_row(exam_asg)["parsed_questions"], first_batch)

    def test_claim_next_returns_exam_fields_and_skips_blank_exam_key(self):
        blank_exam = self._add_exam(exam_key="   ", answer_key_key=None)
        blank_sub = self.add("submitted", assignment=blank_exam, mode="paper", file_key="submissions/s-blank.pdf")
        valid_exam = self._add_exam(exam_key="assignments/e2/exam.pdf", answer_key_key="assignments/e2/key.pdf")
        valid_sub = self.add("submitted", assignment=valid_exam, mode="paper", file_key="submissions/s-ok.pdf")

        with self.connect() as conn:
            job = worker.claim_next(conn)
            self.assertIsNotNone(job)
            self.assertEqual(
                (job["id"], job["assignment_id"], job["kind"], job["mode"], job["exam_key"], job["answer_key_key"], job["parsed_questions"]),
                (valid_sub, valid_exam, "exam", "paper", "assignments/e2/exam.pdf", "assignments/e2/key.pdf", None),
            )
            self.assertIsNone(worker.claim_next(conn))
        self.assertEqual(self.row(blank_sub)["status"], "submitted")

    def test_missing_exam_answer_key_and_submission_files_fail_immediately_with_distinct_messages(self):
        # 1. Thiếu tệp đề
        asg_no_exam = self._add_exam(exam_key="assignments/missing-exam.pdf", answer_key_key=None)
        sub_no_exam = self.add("submitted", assignment=asg_no_exam, mode="paper", file_key="submissions/ok1.pdf")

        # 2. Thiếu tệp đáp án
        asg_no_key = self._add_exam(exam_key="assignments/ok-exam.pdf", answer_key_key="assignments/missing-key.pdf")
        sub_no_key = self.add("submitted", assignment=asg_no_key, mode="paper", file_key="submissions/ok2.pdf")

        # 3. Thiếu tệp bài làm
        asg_no_sub = self._add_exam(exam_key="assignments/ok-exam.pdf", answer_key_key="assignments/ok-key.pdf")
        sub_no_file = self.add("submitted", assignment=asg_no_sub, mode="paper", file_key="submissions/missing-sub.pdf")

        files = {
            "assignments/ok-exam.pdf": self.exam_pdf,
            "assignments/ok-key.pdf": self.key_pdf,
            "submissions/ok1.pdf": self.student_pdf_1,
            "submissions/ok2.pdf": self.student_pdf_2,
        }

        def fake_get(key: str) -> tuple[bytes, str]:
            if key not in files:
                raise FileNotFoundError(key)
            return files[key], "application/pdf"

        with patch.object(worker.storage_service, "get_object_bytes", side_effect=fake_get):
            self._run_worker_until(
                lambda: all(self.row(sid)["status"] == "failed" for sid in (sub_no_exam, sub_no_key, sub_no_file)),
                handler=lambda _r: self.fail("Không được gọi AI khi thiếu tệp"),
            )

        r_exam, r_key, r_sub = self.row(sub_no_exam), self.row(sub_no_key), self.row(sub_no_file)
        self.assertEqual((r_exam["attempts"], r_exam["error"]), (1, worker.MISSING_EXAM_MESSAGE))
        self.assertEqual((r_key["attempts"], r_key["error"]), (1, worker.MISSING_ANSWER_KEY_MESSAGE))
        self.assertEqual((r_sub["attempts"], r_sub["error"]), (1, worker.MISSING_FILE_MESSAGE))
        self.assertIn("tệp đề", r_exam["error"].lower())
        self.assertIn("tệp đáp án", r_key["error"].lower())
        self.assertEqual(len({r_exam["error"], r_key["error"], r_sub["error"]}), 3)

    def test_shutdown_during_read_exam_releases_submission_without_counting_attempt(self):
        exam_asg = self._add_exam(answer_key_key=None)
        sub = self.add("submitted", assignment=exam_asg, mode="paper", file_key="submissions/cancel.pdf")
        files = {
            "assignments/e1/exam.pdf": self.exam_pdf,
            "submissions/cancel.pdf": self.student_pdf_1,
        }
        started = []

        async def slow_read_exam(*_args, **_kwargs):
            started.append(1)
            await asyncio.sleep(60)

        with patch.object(worker.storage_service, "get_object_bytes", side_effect=lambda k: (files[k], "application/pdf")), \
             patch.object(worker, "read_exam", new=slow_read_exam):
            self._run_worker_until(lambda: bool(started), handler=lambda _r: self.fail("no HTTP"), cancel=True)

        row = self.row(sub)
        self.assertEqual((row["status"], row["attempts"]), ("submitted", 0))
        self.assertIsNone(self._assignment_row(exam_asg)["parsed_questions"])


if __name__ == "__main__":
    unittest.main()

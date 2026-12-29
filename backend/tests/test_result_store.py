import asyncio
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import psycopg
from psycopg.rows import dict_row

from app import auth, result_store
from app.routers import assessment as assessment_router
from tests.database import DatabaseTestCase


class ResultStoreTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (result_store, assessment_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self._seed_data()

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.assessment_results")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _seed_data(self) -> None:
        pw_hash = auth.hash_password("MatKhau123")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            tree_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES ('gv.res', %s, 'Giáo viên Chấm', 'teacher', false)
                RETURNING id
                """,
                (pw_hash,),
            )
            self.teacher_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, 'Lớp 5A', 5) RETURNING id",
                (self.teacher_id,),
            )
            self.classroom_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'Nguyễn Văn An', 5) RETURNING id",
                (self.classroom_id,),
            )
            student_id = cur.fetchone()["id"]
            cur.execute(
                """
                INSERT INTO public.student_profiles
                  (student_id, ability_tree_id, plain_text_profile, current_total_score, differentiation_band)
                VALUES (%s, %s, 'Cần luyện thêm phân số', 24.5, 'dat_chuan')
                RETURNING id
                """,
                (student_id, tree_id),
            )
            self.profile_id = cur.fetchone()["id"]
            conn.commit()

    def test_save_assessment_success_serializes_types_and_excludes_debug_fields(self):
        run_id = uuid4()
        extra_uid = uuid4()
        recorded_at = datetime(2026, 5, 1, 9, 30, tzinfo=timezone.utc)
        materials = {
            "node_ids_by_question": {"q1": ["n1"]},
            "nodes_by_id": {"n1": "Quy đồng mẫu số hai phân số"},
        }
        record = {
            "profile_id": str(self.profile_id),
            "grading_mode": "answer_key",
            "error": None,
            "assessment": {
                "test_id": "t-01",
                "questions": [{"question_id": "q1", "performance": {"correctness": "incorrect"}}],
            },
            "parsed_questions": [{"id": "q1", "text": "Tính 1/2 + 1/3"}],
            "generation_plan": {"short_answer": [{"target_question_ids": ["q1"]}]},
            "learning_profile": {
                "student_ref": extra_uid,
                "current_total_score": Decimal("24.50"),
                "updated_at": recorded_at,
                "plain_text_profile": "Cần luyện thêm phân số",
            },
            "practice_config": {"multiple_choice": 0, "fill_blank": 0, "short_answer": 1, "written": 0},
            "debug": {"request": {"messages": ["secret-debug-token"]}},
            "readback": [{"student_answer": ["secret-readback-token"]}],
            "saved_path": "/tmp/secret-saved-path/student-01",
            "answer_reader": {"raw_output": "secret-reader-token"},
        }

        result_id = result_store.save_assessment(
            record,
            run_id=run_id,
            classroom_id=self.classroom_id,
            created_by=self.teacher_id,
            materials=materials,
        )
        self.assertIsInstance(result_id, UUID)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM public.assessment_results WHERE id = %s", (result_id,))
            row = cur.fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row["run_id"], run_id)
        self.assertEqual(row["profile_id"], self.profile_id)
        self.assertEqual(row["classroom_id"], self.classroom_id)
        self.assertEqual(row["created_by"], self.teacher_id)
        self.assertEqual(row["source"], "upload")
        self.assertEqual(row["grading_mode"], "answer_key")
        self.assertIsNone(row["error"])
        self.assertEqual(row["assessment"], record["assessment"])
        self.assertEqual(row["parsed_questions"], record["parsed_questions"])
        self.assertEqual(row["generation_plan"], record["generation_plan"])
        self.assertEqual(row["practice_config"], record["practice_config"])
        self.assertEqual(row["materials"], materials)
        self.assertEqual(row["learning_profile"]["student_ref"], str(extra_uid))
        self.assertEqual(row["learning_profile"]["current_total_score"], "24.50")
        self.assertEqual(row["learning_profile"]["updated_at"], str(recorded_at))

        serialized = json.dumps(row, ensure_ascii=False, default=str)
        for forbidden in (
            "secret-debug-token",
            "secret-readback-token",
            "secret-saved-path",
            "secret-reader-token",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_save_assessment_error_record(self):
        run_id = uuid4()
        record = {
            "profile_id": str(self.profile_id),
            "grading_mode": "self",
            "error": "Hết thời gian chờ model ở bước đọc phiếu.",
            "parsed_questions": None,
            "generation_plan": None,
            "learning_profile": {"grade_level": 5},
            "practice_config": {"multiple_choice": 0, "fill_blank": 0, "short_answer": 0, "written": 0},
            "debug": {"raw_output": "error-debug-only"},
        }

        result_id = result_store.save_assessment(
            record,
            run_id=run_id,
            classroom_id=self.classroom_id,
            created_by=self.teacher_id,
            materials=None,
        )

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM public.assessment_results WHERE id = %s", (result_id,))
            row = cur.fetchone()

        self.assertEqual(row["error"], record["error"])
        self.assertIsNone(row["assessment"])
        self.assertIsNone(row["materials"])
        self.assertIsNone(row["generation_plan"])
        self.assertNotIn("error-debug-only", json.dumps(row, ensure_ascii=False, default=str))

    def _run_assessment_with_mock_gemini(self, *, fail_reader=False, db_error=None):
        config = {
            "test_id": "t-store",
            "classroom_id": str(self.classroom_id),
            "mode": "shared",
            "debug": True,
            "students": [{"profile_id": str(self.profile_id)}],
            "documents": [],
        }

        async def uploaded(form, key, label, pages):
            data = base64.b64encode(key.encode()).decode()
            return [
                {"type": "text", "text": key},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}},
            ]

        def handler(request):
            payload = json.loads(request.content)
            name = payload["generationConfig"]["responseJsonSchema"]["title"]
            if name == "QuestionResult":
                output = {
                    "performance": {"correctness": "incorrect", "completion": "incomplete"},
                    "errors": [],
                }
            elif name == "RecommendationOutput":
                output = {"recommendations": []}
            else:
                if fail_reader:
                    output = {"readback": []}
                else:
                    output = {
                        "questions": [
                            {
                                "id": "q1",
                                "text": "Tính 1/2 + 1/3",
                                "diagram_description": "",
                                "references": [],
                                "source_pages": [],
                            }
                        ],
                        "readback": [
                            {
                                "question_id": "q1",
                                "part_id": "",
                                "part_label": "Bài 1",
                                "question_type": "written_solution",
                                "question_text": "Tính 1/2 + 1/3",
                                "options": [],
                                "selection_mark": None,
                                "student_selection": None,
                                "student_answer": ["2/5"],
                                "answer_completion": "complete",
                                "reading_status": "readable",
                            }
                        ],
                    }
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(output)}]}}
                    ],
                    "usageMetadata": {"totalTokenCount": 10},
                },
            )

        settings = SimpleNamespace(
            gemini_base_url="https://example.test/v1",
            gemini_api_key="test",
            assessment_model="test",
            assessment_concurrency=2,
            qdrant_materials_collection="materials",
            embedding_model="embed",
        )
        client_type = httpx.AsyncClient
        save_db_patch = (
            patch.object(assessment_router, "save_assessment", side_effect=db_error)
            if db_error is not None
            else contextmanager(lambda: (yield))()
        )
        with patch.object(assessment_router, "get_settings", return_value=settings), \
             patch.object(assessment_router, "_uploaded_parts", side_effect=uploaded), \
             patch.object(assessment_router, "save_result", return_value="/tmp/fake/student-01"), \
             patch.object(assessment_router, "save_processing_report"), \
             patch("app.agents.gemini._reserve_request", new_callable=AsyncMock), \
             patch.object(
                 assessment_router.httpx,
                 "AsyncClient",
                 side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs),
             ), \
             save_db_patch:
            return asyncio.run(
                assessment_router._run_assessment(
                    {"config": json.dumps(config)}, threading.Event(), created_by=self.teacher_id
                )
            )

    def test_run_assessment_persists_success_and_error_records_and_survives_db_failure(self):
        ok_res = self._run_assessment_with_mock_gemini()
        ok_record = ok_res["results"][0]
        self.assertIsNone(ok_record["error"])
        self.assertIn("result_id", ok_record)
        self.assertNotIn("save_error", ok_record)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM public.assessment_results WHERE id = %s",
                (UUID(ok_record["result_id"]),),
            )
            saved_ok = cur.fetchone()
        self.assertEqual(saved_ok["created_by"], self.teacher_id)
        self.assertEqual(saved_ok["classroom_id"], self.classroom_id)
        self.assertEqual(saved_ok["run_id"], UUID(ok_res["run_id"]))
        self.assertEqual(saved_ok["learning_profile"]["current_total_score"], "24.50")
        self.assertEqual(saved_ok["materials"], {"node_ids_by_question": {}, "nodes_by_id": {}})

        err_res = self._run_assessment_with_mock_gemini(fail_reader=True)
        err_record = err_res["results"][0]
        self.assertTrue(err_record["error"])
        self.assertIn("result_id", err_record)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT error, assessment FROM public.assessment_results WHERE id = %s",
                (UUID(err_record["result_id"]),),
            )
            saved_err = cur.fetchone()
        self.assertEqual(saved_err["error"], err_record["error"])
        self.assertIsNone(saved_err["assessment"])

        db_fail_res = self._run_assessment_with_mock_gemini(
            db_error=psycopg.OperationalError("connection refused")
        )
        db_fail_record = db_fail_res["results"][0]
        self.assertIsNone(db_fail_record["error"])
        self.assertIsNotNone(db_fail_record["assessment"])
        self.assertNotIn("result_id", db_fail_record)
        self.assertIn("cơ sở dữ liệu", db_fail_record["save_error"])

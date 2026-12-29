import asyncio
from collections import defaultdict, deque
from contextlib import contextmanager
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID

from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

from app import ai_usage, auth, db, main as main_module, practice_reviews, result_store
from app.agents import gemini
from app.agents.batches import bounded_map
from app.agents.gemini import ModelResponseError, generate_json
from app.main import create_app
from app.routers import (
    assessment as assessment_router,
    generator as generator_router,
    practice_review as practice_review_router,
)
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class _SimpleOutput(BaseModel):
    answer: str


def _gemini_settings(*, api_key: str = "test-secret") -> SimpleNamespace:
    return SimpleNamespace(
        assessment_model="gemini-test-model",
        gemini_api_key=api_key,
        gemini_base_url="https://example.test/v1beta",
        gemini_requests_per_window=15,
        assessment_concurrency=2,
        generator_concurrency=2,
        qdrant_materials_collection="materials",
        embedding_model="test-embed",
    )


def _ok_response(prompt: int, completion: int, total: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": '{"answer":"ok"}'}]}}
            ],
            "usageMetadata": {
                "promptTokenCount": prompt,
                "candidatesTokenCount": completion,
                "totalTokenCount": total,
            },
        },
    )


async def _call_gemini(handler, settings=None):
    cfg = settings or _gemini_settings()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await generate_json(
            client,
            cfg,
            instruction="test",
            parts=[{"type": "text", "text": "hello"}],
            schema=_SimpleOutput,
            thinking_level="LOW",
            max_tokens=1024,
        )


def _generator_payload(profile_id: UUID) -> dict:
    slot = {
        "target_question_ids": ["q1"],
        "learning_objective": "Củng cố q1",
        "difficulty": "foundation",
        "difficulty_reason": "Theo hồ sơ",
        "support": "Gợi ý",
    }
    return {
        "student_profile_id": str(profile_id),
        "grade_level": 6,
        "learning_profile": {"abilities": [{"score": 5.0}]},
        "practice_config": {"multiple_choice": 0, "fill_blank": 0, "short_answer": 1, "written": 0},
        "generation_plan": {"multiple_choice": [], "fill_blank": [], "short_answer": [slot], "written": []},
        "groups": [
            {
                "group_id": "g1",
                "source_question_ids": ["q1"],
                "query": "Ôn tập",
                "recommend_type": "knowledge_focus",
                "recommendation": "Ôn lại",
            }
        ],
    }


def _sample_exercise() -> dict:
    return {
        "question": "1 + 1 = ?",
        "hints": ["Cộng hai số"],
        "answer": "2",
        "solution": "1 + 1 = 2",
        "source_question_ids": ["q1"],
        "difficulty": "foundation",
    }


class AiUsageUnitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target, attr, val in (
            (gemini, "_request_times", defaultdict(deque)),
            (gemini, "_cooldown_until", {}),
        ):
            p = patch.object(target, attr, val)
            p.start()
            self.addCleanup(p.stop)

    async def test_skips_fast_when_db_pool_not_initialized(self):
        with patch.object(db, "_pool", None), \
             patch.object(db, "init_pool", side_effect=AssertionError("Không được mở pool")) as init_pool:
            reply = await _call_gemini(lambda _req: _ok_response(10, 5, 15))
            self.assertEqual(reply.text, '{"answer":"ok"}')
            ai_usage.record_usage("gemini-test-model", "ok", {"total_tokens": 15}, 1)
            self.assertTrue(ai_usage.flush(timeout=1.0))
        init_pool.assert_not_called()

    async def test_cancelled_before_http_send_does_not_record_usage(self):
        settings = _gemini_settings()
        for _ in range(15):
            await gemini._reserve_request(settings)

        with patch.object(gemini.asyncio, "sleep", side_effect=asyncio.CancelledError), \
             patch.object(gemini, "record_usage") as rec:
            with self.assertRaises(asyncio.CancelledError):
                await _call_gemini(lambda _req: self.fail("Không được gửi HTTP"), settings=settings)
        rec.assert_not_called()

    def test_bounded_queue_drops_when_full_and_logs(self):
        started = threading.Event()
        release = threading.Event()
        writes = []

        @contextmanager
        def _blocking_get_conn():
            started.set()
            release.wait(timeout=5.0)
            writes.append(1)

            class _Cur:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def execute(self, *_args):
                    pass

            class _Conn:
                def cursor(self):
                    return _Cur()

                def commit(self):
                    pass

            yield _Conn()

        with patch.object(ai_usage, "get_conn", _blocking_get_conn), \
             patch.object(ai_usage, "MAX_PENDING_WRITES", 1), \
             self.assertLogs("eduagent", level="WARNING") as logs:
            ai_usage.record_usage("m", "ok", {"total_tokens": 1}, 1)
            self.assertTrue(started.wait(timeout=3.0))
            ai_usage.record_usage("m", "ok", {"total_tokens": 2}, 1)
            ai_usage.record_usage("m", "ok", {"total_tokens": 3}, 1)
            release.set()
            self.assertTrue(ai_usage.flush(timeout=5.0))

        self.assertEqual(len(writes), 1)
        self.assertTrue(any("Hàng chờ ghi lượt dùng AI đã đầy" in line for line in logs.output))


class AiUsageDatabaseTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        self._test_get_conn = _test_get_conn
        for target in (
            ai_usage,
            auth,
            practice_reviews,
            result_store,
            assessment_router,
            generator_router,
            practice_review_router,
        ):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        for target, attr, val in (
            (gemini, "_request_times", defaultdict(deque)),
            (gemini, "_cooldown_until", {}),
        ):
            p = patch.object(target, attr, val)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)
        self._seed_data()

    def _clean_data(self) -> None:
        ai_usage.flush(timeout=5.0)
        practice_review_router.active_reviews.clear()
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.ai_usage")
            cur.execute("DELETE FROM public.assessment_results")
            cur.execute("DELETE FROM public.practice_reviews")
            cur.execute("DELETE FROM public.student_profiles")
            cur.execute("DELETE FROM public.students")
            cur.execute("DELETE FROM public.classrooms")
            cur.execute("DELETE FROM public.sessions")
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
                VALUES ('gv.ai', %s, 'Giáo viên AI', 'teacher', false)
                RETURNING id
                """,
                (pw_hash,),
            )
            self.teacher_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.classrooms (teacher_id, name, grade_level) VALUES (%s, '6A', 6) RETURNING id",
                (self.teacher_id,),
            )
            self.classroom_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.students (classroom_id, full_name, grade_level) VALUES (%s, 'HS A', 6) RETURNING id",
                (self.classroom_id,),
            )
            student_id = cur.fetchone()["id"]
            cur.execute(
                "INSERT INTO public.student_profiles (student_id, ability_tree_id) VALUES (%s, %s) RETURNING id",
                (student_id, tree_id),
            )
            self.profile_id = cur.fetchone()["id"]
            conn.commit()

    def _usage_rows(self) -> list[dict]:
        self.assertTrue(ai_usage.flush(timeout=5.0))
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, feature, model, status,
                       prompt_tokens, completion_tokens, total_tokens, attempts
                FROM public.ai_usage
                ORDER BY id ASC
                """
            )
            return cur.fetchall()

    def test_schema_rls_indexes_constraints_and_user_set_null(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = 'ai_usage'
                """
            )
            self.assertTrue(cur.fetchone()["relrowsecurity"])

            cur.execute(
                """
                SELECT indexname FROM pg_indexes
                WHERE schemaname = 'public' AND tablename = 'ai_usage'
                """
            )
            indexes = {row["indexname"] for row in cur.fetchall()}
            self.assertIn("idx_ai_usage_created_at", indexes)
            self.assertIn("idx_ai_usage_user_created_at", indexes)

            for bad_status, p_tok, c_tok, t_tok, attempts in (
                ("cancelled", 0, 0, 0, 1),
                ("ok", -1, 0, 0, 1),
                ("ok", 0, -1, 0, 1),
                ("ok", 0, 0, -1, 1),
                ("ok", 0, 0, 0, 0),
            ):
                cur.execute("SAVEPOINT sp_chk")
                with self.assertRaises(psycopg.errors.CheckViolation):
                    cur.execute(
                        """
                        INSERT INTO public.ai_usage
                          (user_id, feature, model, status, prompt_tokens, completion_tokens, total_tokens, attempts)
                        VALUES (%s, 'assessment', 'm', %s, %s, %s, %s, %s)
                        """,
                        (self.teacher_id, bad_status, p_tok, c_tok, t_tok, attempts),
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_chk")

            cur.execute(
                """
                INSERT INTO public.ai_usage (user_id, feature, model, status)
                VALUES (%s, 'assessment', 'm', 'ok')
                RETURNING id
                """,
                (self.teacher_id,),
            )
            row_id = cur.fetchone()["id"]
            cur.execute("DELETE FROM public.users WHERE id = %s", (self.teacher_id,))
            cur.execute("SELECT user_id FROM public.ai_usage WHERE id = %s", (row_id,))
            self.assertIsNone(cur.fetchone()["user_id"])
            conn.commit()

    def test_records_user_feature_tokens_across_bounded_map_and_default_unknown(self):
        async def _run():
            first_retry = {"count": 0}

            async def worker(idx: int):
                def handler(_req):
                    if idx == 2 and first_retry["count"] == 0:
                        first_retry["count"] += 1
                        return httpx.Response(503, json={"error": {"message": "busy"}})
                    return _ok_response(10 * idx, 2 * idx, 12 * idx)

                return await _call_gemini(handler)

            with patch.object(gemini.asyncio, "sleep", new_callable=AsyncMock):
                with ai_usage.track_ai(self.teacher_id, "generation"):
                    await bounded_map([1, 2, 3], worker, concurrency=2, label="test.batch")
                # Outside track_ai -> user_id NULL, feature "unknown"
                await _call_gemini(lambda _req: _ok_response(7, 3, 10))

        asyncio.run(_run())
        rows = self._usage_rows()
        self.assertEqual(len(rows), 4)

        gen_rows = sorted(
            [r for r in rows if r["feature"] == "generation"],
            key=lambda r: r["prompt_tokens"],
        )
        self.assertEqual(len(gen_rows), 3)
        self.assertEqual(
            [
                (r["user_id"], r["model"], r["status"], r["prompt_tokens"], r["completion_tokens"], r["total_tokens"], r["attempts"])
                for r in gen_rows
            ],
            [
                (self.teacher_id, "gemini-test-model", "ok", 10, 2, 12, 1),
                (self.teacher_id, "gemini-test-model", "ok", 20, 4, 24, 2),
                (self.teacher_id, "gemini-test-model", "ok", 30, 6, 36, 1),
            ],
        )

        unknown_rows = [r for r in rows if r["feature"] == "unknown"]
        self.assertEqual(len(unknown_rows), 1)
        self.assertIsNone(unknown_rows[0]["user_id"])
        self.assertEqual(unknown_rows[0]["total_tokens"], 10)
        self.assertEqual(unknown_rows[0]["attempts"], 1)

    def test_http_errors_cancellation_after_http_and_malformed_record_error(self):
        async def _run():
            with ai_usage.track_ai(self.teacher_id, "assessment"):
                # 1. HTTP 400 -> 1 attempt, error
                with self.assertRaises(httpx.HTTPStatusError):
                    await _call_gemini(
                        lambda _req: httpx.Response(400, json={"error": {"message": "bad"}})
                    )

                # 2. HTTP 503 x 3 -> 3 attempts, error
                with patch.object(gemini.asyncio, "sleep", new_callable=AsyncMock):
                    with self.assertRaises(httpx.HTTPStatusError):
                        await _call_gemini(
                            lambda _req: httpx.Response(503, json={"error": {"message": "busy"}})
                        )

                # 3. Cancelled during backoff after 1st HTTP 503 -> 1 attempt, error
                with patch.object(gemini.asyncio, "sleep", side_effect=asyncio.CancelledError):
                    with self.assertRaises(asyncio.CancelledError):
                        await _call_gemini(
                            lambda _req: httpx.Response(503, json={"error": {"message": "busy"}})
                        )

                # 4. Malformed 200 envelope -> 1 attempt, error
                with self.assertRaises(ModelResponseError):
                    await _call_gemini(lambda _req: httpx.Response(200, json={}))

        asyncio.run(_run())
        rows = self._usage_rows()
        self.assertEqual(
            [
                (r["user_id"], r["feature"], r["status"], r["prompt_tokens"], r["completion_tokens"], r["total_tokens"], r["attempts"])
                for r in rows
            ],
            [
                (self.teacher_id, "assessment", "error", 0, 0, 0, 1),
                (self.teacher_id, "assessment", "error", 0, 0, 0, 3),
                (self.teacher_id, "assessment", "error", 0, 0, 0, 1),
                (self.teacher_id, "assessment", "error", 0, 0, 0, 1),
            ],
        )

    def test_db_failure_does_not_affect_generate_json_result(self):
        @contextmanager
        def _broken_conn():
            raise psycopg.OperationalError("database down")
            yield  # pragma: no cover

        async def _run():
            with ai_usage.track_ai(self.teacher_id, "generation"):
                return await _call_gemini(lambda _req: _ok_response(11, 4, 15))

        with patch.object(ai_usage, "get_conn", _broken_conn), \
             self.assertLogs("eduagent", level="WARNING") as logs:
            reply = asyncio.run(_run())
            self.assertTrue(ai_usage.flush(timeout=5.0))

        self.assertEqual(reply.text, '{"answer":"ok"}')
        self.assertEqual(reply.usage["total_tokens"], 15)
        self.assertTrue(any("Không thể ghi lượt dùng AI" in line for line in logs.output))
        self.assertEqual(self._usage_rows(), [])

    def test_routes_propagate_track_ai_and_skip_when_api_key_missing(self):
        async def _fake_generate_section(*_args, **_kwargs):
            await _call_gemini(lambda _req: _ok_response(15, 5, 20))
            return [_sample_exercise()]

        async def _fake_evaluate_paper(*_args, version_id, sections, **_kwargs):
            await _call_gemini(lambda _req: _ok_response(25, 10, 35))
            evaluated = [
                {"exercise_id": ex["exercise_id"], "checks": {}}
                for section in sections
                for ex in section["exercises"]
            ]
            return SimpleNamespace(
                model_dump=lambda: {
                    "version_id": version_id,
                    "summary": "ok",
                    "exercises": evaluated,
                }
            )

        async def _fake_propose_revision(*_args, **_kwargs):
            await _call_gemini(lambda _req: _ok_response(12, 8, 20))
            return SimpleNamespace(
                model_dump=lambda: {"targets": [{"exercise_id": "ex1"}], "clarification": None}
            )

        async def _fake_read_answers(*_args, **_kwargs):
            await _call_gemini(lambda _req: _ok_response(40, 10, 50))
            return ([{"id": "q1", "text": "1+1=?", "diagram_description": "", "references": []}], [], {})

        async def _fake_run_baseline(*_args, **_kwargs):
            await _call_gemini(lambda _req: _ok_response(60, 20, 80))
            assessment = {
                "test_id": "t1",
                "student_id": "s1",
                "questions": [
                    {
                        "question_id": "q1",
                        "performance": {"correctness": "correct", "completion": "complete"},
                        "errors": [],
                    }
                ],
                "recommendations": [],
            }
            return assessment, {}, {"multiple_choice": [], "fill_blank": [], "short_answer": [], "written": []}

        payload = _generator_payload(self.profile_id)

        with signed_in(self.app, role="teacher", user_id=self.teacher_id):
            # Missing API key -> 503, nothing written
            with patch.object(generator_router, "get_settings", return_value=_gemini_settings(api_key="")):
                r_no_key = self.client.post("/api/generator/run", json=payload)
            self.assertEqual(r_no_key.status_code, 503)
            self.assertEqual(self._usage_rows(), [])

            settings = _gemini_settings()
            with patch.object(generator_router, "get_settings", return_value=settings), \
                 patch.object(practice_review_router, "get_settings", return_value=settings), \
                 patch.object(assessment_router, "get_settings", return_value=settings), \
                 patch.object(generator_router, "retrieve_reference_exams_batch", return_value=[[]]), \
                 patch.object(generator_router, "generate_section", side_effect=_fake_generate_section), \
                 patch.object(practice_review_router, "evaluate_paper", side_effect=_fake_evaluate_paper), \
                 patch.object(practice_review_router, "propose_revision", side_effect=_fake_propose_revision), \
                 patch.object(assessment_router, "_uploaded_parts", new_callable=AsyncMock, return_value=[{"type": "text", "text": "p"}]), \
                 patch.object(assessment_router, "read_answers", side_effect=_fake_read_answers), \
                 patch.object(assessment_router, "run_baseline", side_effect=_fake_run_baseline), \
                 patch.object(assessment_router, "save_result", return_value="fake/path.json"), \
                 patch.object(assessment_router, "save_processing_report"):
                # 1. POST /api/generator/run -> generation
                r_gen = self.client.post("/api/generator/run", json=payload)
                self.assertEqual(r_gen.status_code, 200, r_gen.text)

                # 2. POST /api/practice-reviews -> generation
                r_create = self.client.post("/api/practice-reviews", json=payload)
                self.assertEqual(r_create.status_code, 200, r_create.text)
                review = r_create.json()["review"]
                review_id = review["review_id"]
                version_id = review["versions"][0]["version_id"]
                exercise_id = review["versions"][0]["paper"]["sections"][0]["exercises"][0]["exercise_id"]

                # 3. POST /evaluate -> evaluation
                r_eval = self.client.post(
                    f"/api/practice-reviews/{review_id}/versions/{version_id}/evaluate"
                )
                self.assertEqual(r_eval.status_code, 200, r_eval.text)

                # 4. POST /proposal -> evaluation (use real exercise_id for revise next)
                async def _fake_propose_real(*_args, **_kwargs):
                    await _call_gemini(lambda _req: _ok_response(12, 8, 20))
                    return SimpleNamespace(
                        model_dump=lambda: {
                            "targets": [{"exercise_id": exercise_id}],
                            "clarification": None,
                        }
                    )

                with patch.object(practice_review_router, "propose_revision", side_effect=_fake_propose_real):
                    r_prop = self.client.post(
                        f"/api/practice-reviews/{review_id}/versions/{version_id}/proposal",
                        json={"instruction": "Đổi số liệu"},
                    )
                self.assertEqual(r_prop.status_code, 200, r_prop.text)
                proposal_id = r_prop.json()["pending_proposal"]["proposal_id"]

                # 5. POST /revise -> generation
                r_rev = self.client.post(
                    f"/api/practice-reviews/{review_id}/versions/{version_id}/revise",
                    json={"proposal_id": proposal_id},
                )
                self.assertEqual(r_rev.status_code, 200, r_rev.text)

                # 6. POST /api/assessment/run -> assessment (2 Gemini calls: reader + baseline)
                assess_config = {
                    "classroom_id": str(self.classroom_id),
                    "mode": "shared",
                    "students": [{"profile_id": str(self.profile_id)}],
                }
                r_assess = self.client.post(
                    "/api/assessment/run",
                    data={"config": json.dumps(assess_config)},
                )
                self.assertEqual(r_assess.status_code, 200, r_assess.text)

        rows = self._usage_rows()
        self.assertEqual(
            [(r["user_id"], r["feature"], r["total_tokens"], r["status"]) for r in rows],
            [
                (self.teacher_id, "generation", 20, "ok"),
                (self.teacher_id, "generation", 20, "ok"),
                (self.teacher_id, "evaluation", 35, "ok"),
                (self.teacher_id, "evaluation", 20, "ok"),
                (self.teacher_id, "generation", 20, "ok"),
                (self.teacher_id, "assessment", 50, "ok"),
                (self.teacher_id, "assessment", 80, "ok"),
            ],
        )

    def test_lifespan_flushes_pending_usage_before_closing_pool(self):
        pool = ConnectionPool(
            conninfo=self.database_url,
            min_size=1,
            max_size=2,
            open=True,
            kwargs={"row_factory": dict_row, "autocommit": False},
        )
        events = []

        def _fake_init_pool():
            db._pool = pool
            return pool

        def _fake_close_pool():
            events.append("close_pool")
            db.close_pool()

        orig_flush = ai_usage.flush

        def _spy_flush(*args, **kwargs):
            events.append(("flush", kwargs.get("timeout", args[0] if args else None)))
            return orig_flush(*args, **kwargs)

        try:
            with patch.object(ai_usage, "get_conn", ai_usage._DEFAULT_GET_CONN), \
                 patch.object(main_module, "init_pool", side_effect=_fake_init_pool), \
                 patch.object(main_module, "close_pool", side_effect=_fake_close_pool), \
                 patch.object(ai_usage, "flush", side_effect=_spy_flush):
                with TestClient(create_app()):
                    with ai_usage.track_ai(self.teacher_id, "assessment"):
                        ai_usage.record_usage(
                            "gemini-test-model",
                            "ok",
                            {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                            1,
                        )
        finally:
            if not pool.closed:
                pool.close()
            db._pool = None

        self.assertEqual(events, [("flush", 5.0), "close_pool"])
        rows = self._usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], self.teacher_id)
        self.assertEqual(rows[0]["feature"], "assessment")
        self.assertEqual(rows[0]["total_tokens"], 8)

import asyncio
import copy
from datetime import datetime, timezone
from decimal import Decimal
import logging
import threading
import time
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg.types.json import Jsonb

from app import ability_jobs, ability_scores, auth, grading_worker
from app import main as main_module
from app.agents.ability_advisor import AbilityChange, AbilityOutputError, AbilityProposal
from app.ai_usage import _usage_context
from app.main import create_app
from app.routers import assignments as assignments_router
from tests.auth_helpers import signed_in
from tests.submission_fixtures import SubmissionTestCase, graded


def http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://gemini.test/BI_MAT")
    return httpx.HTTPStatusError("BI_MAT", request=request, response=httpx.Response(status, request=request))


class AbilityJobsTests(SubmissionTestCase):
    patched_modules = (auth, assignments_router, ability_jobs)

    def setUp(self) -> None:
        super().setUp()
        for name, value in (
            ("IDLE_SECONDS", 0.02),
            ("RETRY_DELAYS", (0.01, 0.01)),
            ("GRADING_WAIT_POLL_SECONDS", 0.02),
            ("GRADING_WAIT_MAX_SECONDS", 2.0),
        ):
            patcher = patch.object(ability_jobs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM public.ability_trees WHERE is_active = true LIMIT 1")
            self.tree_id = cur.fetchone()["id"]
            cur.execute(
                "SELECT code FROM public.ability_dimensions WHERE ability_tree_id = %s ORDER BY display_order",
                (self.tree_id,),
            )
            self.dim_codes = [r["code"] for r in cur.fetchall()]
            cur.execute(
                """
                INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
                VALUES ('admin.h22', 'x', 'Quản trị', 'admin', false)
                RETURNING id
                """
            )
            self.admin = cur.fetchone()["id"]
            conn.commit()

        self.app = create_app()
        self.client = TestClient(self.app)

    def _add_submission_with_profile(
        self,
        *,
        status: str = "published",
        assignment: UUID | None = None,
        with_profile: bool = True,
        score: Decimal | None = Decimal("7.50"),
        result: dict | None = None,
        initial_score: float = 5.0,
    ) -> tuple[UUID, UUID | None]:
        sub_id = self.add(
            status,
            assignment=assignment,
            result=result if result is not None else graded(),
            score=score,
        )
        if not with_profile:
            return sub_id, None

        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT student_id FROM public.submissions WHERE id = %s", (sub_id,))
            student_id = cur.fetchone()["student_id"]
            cur.execute(
                """
                INSERT INTO public.student_profiles (student_id, ability_tree_id, plain_text_profile)
                VALUES (%s, %s, 'Hồ sơ ban đầu')
                RETURNING id
                """,
                (student_id, self.tree_id),
            )
            profile_id = cur.fetchone()["id"]
            ability_scores.apply_scores(
                cur,
                profile_id,
                scores={code: initial_score for code in self.dim_codes},
                plain_text_profile="Hồ sơ ban đầu",
                input_mode="hybrid",
                source="initial",
                changed_by=self.teacher,
            )
            conn.commit()
        return sub_id, profile_id

    def _proposal_row(self, submission_id: UUID) -> dict | None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT * FROM public.ability_proposals WHERE submission_id = %s", (submission_id,))
            return cur.fetchone()

    def _sample_proposal(self, current: float = 5.0, proposed: float = 5.5, summary: str = "Tiến bộ tốt.") -> AbilityProposal:
        return AbilityProposal(
            changes=[
                AbilityChange(
                    dimension_code=self.dim_codes[0],
                    current_score=current,
                    proposed_score=proposed,
                    reason="Làm đúng Câu 1.",
                    evidence_question_ids=["multiple_choice:1"],
                )
            ],
            summary=summary,
        )

    def _run_worker_until(self, done, advisor, *, action=None, timeout: float = 6.0):
        async def main():
            stop = asyncio.Event()
            task = asyncio.create_task(ability_jobs.run_worker(stop))
            try:
                while not ability_jobs.is_running():
                    await asyncio.sleep(0.01)
                if action is not None:
                    await action()
                deadline = time.monotonic() + timeout
                while not done():
                    self.assertFalse(task.done(), "ability worker đã chết")
                    self.assertLess(time.monotonic(), deadline, "ability worker không xong kịp")
                    await asyncio.sleep(0.02)
            finally:
                stop.set()
                await asyncio.wait_for(task, timeout=3.0)

        with patch.object(ability_jobs, "propose_changes", new=advisor):
            asyncio.run(main())

    def test_publish_single_and_bulk_enqueue_non_blocking_and_survive_ai_error(self):
        # Công bố lẻ: API trả về 200 ngay cả khi AI đang chậm hoặc lỗi, hình dạng response không đổi
        sub_single, _ = self._add_submission_with_profile(status="graded")
        asg_bulk = self.add_assignment()
        sub_ok1, _ = self._add_submission_with_profile(status="graded", assignment=asg_bulk)
        sub_ok2, _ = self._add_submission_with_profile(status="graded", assignment=asg_bulk)
        sub_skip, _ = self._add_submission_with_profile(
            status="graded", assignment=asg_bulk, result=graded("correct", "unknown"), score=None
        )

        seen_usage: list[tuple] = []
        release_ai = asyncio.Event()
        calls: list[str] = []

        async def advisor(_client, _settings, *, profile_context, questions, assessed):
            seen_usage.append(_usage_context.get())
            calls.append(questions[0]["id"])
            await release_ai.wait()
            if len(calls) == 1:
                raise http_error(400)  # bài đầu AI lỗi vĩnh viễn; API công bố vẫn đã trả 200 từ trước
            return self._sample_proposal()

        async def scenario():
            stop = asyncio.Event()
            worker = asyncio.create_task(ability_jobs.run_worker(stop))
            try:
                while not ability_jobs.is_running():
                    await asyncio.sleep(0.01)

                def call_publish_single():
                    with signed_in(self.app, role="teacher", user_id=self.teacher):
                        return self.client.post(f"/api/assignments/submissions/{sub_single}/publish")

                t0 = time.monotonic()
                resp_single = await asyncio.to_thread(call_publish_single)
                elapsed = time.monotonic() - t0
                self.assertEqual(resp_single.status_code, 200, resp_single.text)
                self.assertEqual(resp_single.json()["status"], "published")
                self.assertLess(elapsed, 2.0)  # không chờ AI

                def call_publish_bulk():
                    with signed_in(self.app, role="teacher", user_id=self.teacher):
                        return self.client.post(f"/api/assignments/{asg_bulk}/publish")

                resp_bulk = await asyncio.to_thread(call_publish_bulk)
                self.assertEqual(resp_bulk.status_code, 200, resp_bulk.text)
                self.assertEqual(resp_bulk.json()["published"], 2)
                self.assertEqual(len(resp_bulk.json()["skipped"]), 1)

                release_ai.set()
                deadline = time.monotonic() + 5.0
                while (
                    self._proposal_row(sub_ok1) is None or self._proposal_row(sub_ok2) is None
                ):
                    self.assertLess(time.monotonic(), deadline)
                    await asyncio.sleep(0.02)
            finally:
                stop.set()
                await asyncio.wait_for(worker, timeout=3.0)

        with patch.object(ability_jobs, "propose_changes", new=advisor):
            asyncio.run(scenario())

        self.assertIsNone(self._proposal_row(sub_single))  # lỗi 400 nên không lưu
        self.assertIsNone(self._proposal_row(sub_skip))
        row1 = self._proposal_row(sub_ok1)
        row2 = self._proposal_row(sub_ok2)
        self.assertIsNotNone(row1)
        self.assertIsNotNone(row2)
        self.assertEqual(row1["status"], "pending")
        self.assertEqual(row1["changes"][0]["current_score"], 5.0)
        self.assertEqual(row1["changes"][0]["proposed_score"], 5.5)
        self.assertEqual(row1["summary"], "Tiến bộ tốt.")
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(ctx == (self.teacher, "ability") for ctx in seen_usage))

    def test_empty_changes_deletes_old_pending_and_does_not_create_row(self):
        sub_id, profile_id = self._add_submission_with_profile(status="published")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.ability_proposals (profile_id, submission_id, status, changes, summary)
                VALUES (%s, %s, 'pending', %s::jsonb, 'Cũ')
                """,
                (profile_id, sub_id, Jsonb([{"dimension_code": self.dim_codes[0]}])),
            )
            conn.commit()

        done_flag = []

        async def empty_advisor(*_args, **_kwargs):
            done_flag.append(1)
            return AbilityProposal(changes=[], summary="Không đổi.")

        async def enqueue_action():
            ability_jobs.enqueue([sub_id], self.teacher)

        self._run_worker_until(
            lambda: bool(done_flag) and self._proposal_row(sub_id) is None,
            empty_advisor,
            action=enqueue_action,
        )
        self.assertIsNone(self._proposal_row(sub_id))

    def test_unpublish_while_queued_and_while_ai_running(self):
        # Trường hợp 1: gỡ công bố khi đang chờ (chưa tới lượt AI) -> xóa pending cũ, không gọi AI
        sub_blocker, _ = self._add_submission_with_profile(status="published")
        sub_queued, prof_queued = self._add_submission_with_profile(status="published")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.ability_proposals (profile_id, submission_id, status, changes, summary)
                VALUES (%s, %s, 'pending', '[]'::jsonb, 'Pending cũ')
                """,
                (prof_queued, sub_queued),
            )
            conn.commit()

        blocker_started = asyncio.Event()
        blocker_release = asyncio.Event()
        called_count = 0

        async def advisor1(*_args, **_kwargs):
            nonlocal called_count
            called_count += 1
            blocker_started.set()
            await blocker_release.wait()
            return self._sample_proposal()

        async def scenario1():
            ability_jobs.enqueue([sub_blocker, sub_queued], self.teacher)
            await blocker_started.wait()
            with signed_in(self.app, role="teacher", user_id=self.teacher):
                resp = await asyncio.to_thread(
                    self.client.post, f"/api/assignments/submissions/{sub_queued}/unpublish"
                )
            self.assertEqual(resp.status_code, 200)
            self.assertIsNone(self._proposal_row(sub_queued))  # đã xóa pending trong cùng transaction
            blocker_release.set()

        self._run_worker_until(
            lambda: self._proposal_row(sub_blocker) is not None and not ability_jobs._queued_ids,
            advisor1,
            action=scenario1,
        )
        # Chờ thêm chút để chắc worker đã xử lý xong sub_queued và bỏ qua không gọi AI
        self.assertEqual(called_count, 1)
        self.assertIsNone(self._proposal_row(sub_queued))

        # Trường hợp 2: gỡ công bố trong lúc AI đang chạy -> khi AI xong không lưu
        sub_inflight, _ = self._add_submission_with_profile(status="published")
        ai_started = asyncio.Event()
        ai_release = asyncio.Event()
        ai_finished = []

        async def advisor2(*_args, **_kwargs):
            ai_started.set()
            await ai_release.wait()
            ai_finished.append(1)
            return self._sample_proposal()

        async def scenario2():
            ability_jobs.enqueue([sub_inflight], self.teacher)
            await ai_started.wait()
            with signed_in(self.app, role="teacher", user_id=self.teacher):
                resp = await asyncio.to_thread(
                    self.client.post, f"/api/assignments/submissions/{sub_inflight}/unpublish"
                )
            self.assertEqual(resp.status_code, 200)
            ai_release.set()

        self._run_worker_until(lambda: bool(ai_finished), advisor2, action=scenario2)
        time.sleep(0.05)
        self.assertIsNone(self._proposal_row(sub_inflight))

    def test_decided_proposal_is_never_overwritten_and_survives_unpublish(self):
        sub_id, profile_id = self._add_submission_with_profile(status="published")
        now = datetime.now(timezone.utc)
        original_changes = [
            {
                "dimension_code": self.dim_codes[0],
                "current_score": 5.0,
                "proposed_score": 6.0,
                "reason": "Giáo viên đã duyệt.",
                "evidence_question_ids": ["multiple_choice:1"],
            }
        ]
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.ability_proposals
                  (profile_id, submission_id, status, changes, summary, decided_by, decided_at)
                VALUES (%s, %s, 'accepted', %s::jsonb, 'Đã duyệt', %s, %s)
                """,
                (profile_id, sub_id, Jsonb(original_changes), self.teacher, now),
            )
            conn.commit()

        # Worker bỏ qua không gọi AI nếu đã có đề xuất đã xử lý
        called = []

        async def advisor(*_args, **_kwargs):
            called.append(1)
            return self._sample_proposal(summary="Ghi đè sai")

        async def scenario():
            ability_jobs.enqueue([sub_id], self.teacher)
            await asyncio.sleep(0.1)

        self._run_worker_until(lambda: True, advisor, action=scenario)
        self.assertEqual(called, [])

        # Kể cả gọi _save_proposal trực tiếp (giả lập race condition khi giáo viên duyệt trong lúc AI chạy)
        with self.connect() as conn:
            outcome = ability_jobs._save_proposal(
                conn,
                sub_id,
                profile_id,
                self.row(sub_id)["result"],
                {code: Decimal("5.00") for code in self.dim_codes},
                self._sample_proposal(summary="Ghi đè sai"),
            )
            conn.commit()
        self.assertEqual(outcome, "already_decided")
        row = self._proposal_row(sub_id)
        self.assertEqual(row["status"], "accepted")
        self.assertEqual(row["summary"], "Đã duyệt")
        self.assertEqual(row["changes"], original_changes)

        # Gỡ công bố vẫn giữ nguyên đề xuất đã xử lý
        with signed_in(self.app, role="teacher", user_id=self.teacher):
            resp = self.client.post(f"/api/assignments/submissions/{sub_id}/unpublish")
            self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(self._proposal_row(sub_id))
        self.assertEqual(self._proposal_row(sub_id)["status"], "accepted")

    def test_score_changed_mid_flight_discards_proposal_and_logs(self):
        sub_id, profile_id = self._add_submission_with_profile(status="published", initial_score=5.0)
        ai_started = asyncio.Event()
        ai_release = asyncio.Event()
        done_saving = threading.Event()
        orig_save = ability_jobs._save_proposal

        def spy_save(*args, **kwargs):
            out = orig_save(*args, **kwargs)
            done_saving.set()
            return out

        async def advisor(*_args, **_kwargs):
            ai_started.set()
            await ai_release.wait()
            return self._sample_proposal(current=5.0, proposed=5.5)

        async def scenario():
            ability_jobs.enqueue([sub_id], self.teacher)
            await ai_started.wait()
            with self.connect() as conn, conn.cursor() as cur:
                ability_scores.apply_scores(
                    cur,
                    profile_id,
                    scores={self.dim_codes[0]: 7.0},
                    source="teacher",
                    changed_by=self.teacher,
                )
                conn.commit()
            ai_release.set()

        logged_events: list[tuple[str, dict]] = []
        orig_event = ability_jobs.event

        def spy_event(name, **fields):
            logged_events.append((name, fields))
            return orig_event(name, **fields)

        with patch.object(ability_jobs, "_save_proposal", side_effect=spy_save), \
             patch.object(ability_jobs, "event", side_effect=spy_event):
            self._run_worker_until(done_saving.is_set, advisor, action=scenario)

        self.assertIsNone(self._proposal_row(sub_id))
        self.assertTrue(
            any(name == "ability.proposal_skipped" and fields.get("reason") == "scores_changed"
                for name, fields in logged_events),
            logged_events,
        )

    def test_retries_temporary_errors_and_does_not_retry_400_without_logging_content(self):
        secret_text = "NOI_DUNG_BAI_LAM_BI_MAT_XYZ"
        secret_result = copy.deepcopy(graded())
        secret_result["questions"][1]["errors"][0]["evidence"] = secret_text

        # Lỗi tạm thời: thử lại tối đa 2 lần nữa (tổng 3 lượt), thành công ở lượt 3
        for exc_factory in (
            lambda: http_error(429),
            lambda: http_error(503),
            lambda: httpx.ReadTimeout(secret_text),
            lambda: AbilityOutputError(secret_text),
            lambda: psycopg.OperationalError("mất kết nối tạm thời"),
        ):
            with self.subTest(err=type(exc_factory()).__name__):
                sub_id, _ = self._add_submission_with_profile(status="published", result=secret_result)
                attempts = []

                async def flaky_advisor(*_args, **_kwargs):
                    attempts.append(1)
                    if len(attempts) < 3:
                        raise exc_factory()
                    return self._sample_proposal()

                async def enqueue_action():
                    ability_jobs.enqueue([sub_id], self.teacher)

                with self.assertLogs("eduagent", level=logging.INFO) as captured:
                    self._run_worker_until(
                        lambda: self._proposal_row(sub_id) is not None,
                        flaky_advisor,
                        action=enqueue_action,
                    )
                self.assertEqual(len(attempts), 3)
                joined_logs = "\n".join(captured.output)
                self.assertNotIn(secret_text, joined_logs)

        # Lỗi 400: không thử lại (chỉ 1 lượt), worker vẫn chạy bài tiếp theo
        sub_bad, _ = self._add_submission_with_profile(status="published", result=secret_result)
        sub_good, _ = self._add_submission_with_profile(status="published")
        bad_calls = 0

        async def mixed_advisor(_client, _settings, *, questions, assessed, **_kwargs):
            nonlocal bad_calls
            if assessed[1]["errors"] and assessed[1]["errors"][0]["evidence"] == secret_text:
                bad_calls += 1
                raise http_error(400)
            return self._sample_proposal()

        async def enqueue_both():
            ability_jobs.enqueue([sub_bad, sub_good], self.teacher)

        self._run_worker_until(
            lambda: self._proposal_row(sub_good) is not None,
            mixed_advisor,
            action=enqueue_both,
        )
        self.assertEqual(bad_calls, 1)
        self.assertIsNone(self._proposal_row(sub_bad))

    def test_duplicate_ids_run_only_once(self):
        sub_id, _ = self._add_submission_with_profile(status="published")
        calls = 0

        async def advisor(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            return self._sample_proposal()

        async def enqueue_dups():
            ability_jobs.enqueue([sub_id, sub_id], self.teacher)
            ability_jobs.enqueue([sub_id], self.teacher)

        self._run_worker_until(
            lambda: self._proposal_row(sub_id) is not None,
            advisor,
            action=enqueue_dups,
        )
        time.sleep(0.05)
        self.assertEqual(calls, 1)

    def test_waits_for_pending_grading_submissions_then_runs_and_respects_max_wait(self):
        sub_pub, _ = self._add_submission_with_profile(status="published")
        sub_grading = self.add("submitted")
        ai_called = threading.Event()

        async def advisor(*_args, **_kwargs):
            ai_called.set()
            return self._sample_proposal()

        async def scenario():
            ability_jobs.enqueue([sub_pub], self.teacher)
            await asyncio.sleep(0.12)
            self.assertFalse(ai_called.is_set(), "Không được gọi AI khi còn bài đang chờ chấm")
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("UPDATE public.submissions SET status = 'graded' WHERE id = %s", (sub_grading,))
                conn.commit()

        self._run_worker_until(
            lambda: self._proposal_row(sub_pub) is not None,
            advisor,
            action=scenario,
        )
        self.assertTrue(ai_called.is_set())

        # Quá thời gian chờ tối đa (GRADING_WAIT_MAX_SECONDS) thì vẫn chạy dù còn bài grading
        sub_pub2, _ = self._add_submission_with_profile(status="published")
        self.add("grading")

        async def enqueue_two():
            ability_jobs.enqueue([sub_pub2], self.teacher)

        with patch.object(ability_jobs, "GRADING_WAIT_MAX_SECONDS", 0.05):
            self._run_worker_until(
                lambda: self._proposal_row(sub_pub2) is not None,
                advisor,
                action=enqueue_two,
            )

    def test_shutdown_while_ai_is_running_does_not_hang(self):
        sub_id, _ = self._add_submission_with_profile(status="published")
        ai_started = asyncio.Event()

        async def slow_advisor(*_args, **_kwargs):
            ai_started.set()
            await asyncio.sleep(60)
            return self._sample_proposal()

        async def run_and_stop():
            stop = asyncio.Event()
            task = asyncio.create_task(ability_jobs.run_worker(stop))
            while not ability_jobs.is_running():
                await asyncio.sleep(0.01)
            ability_jobs.enqueue([sub_id], self.teacher)
            await ai_started.wait()
            t0 = time.monotonic()
            stop.set()
            await asyncio.wait_for(task, timeout=2.0)
            self.assertLess(time.monotonic() - t0, 1.5)
            self.assertFalse(ability_jobs.is_running())

        with patch.object(ability_jobs, "propose_changes", new=slow_advisor):
            asyncio.run(run_and_stop())
        self.assertIsNone(self._proposal_row(sub_id))

        # Kiểm tra lifespan trong main.py khởi tạo và dừng cả ability_jobs gọn gàng
        fake_settings = type(
            "S", (), {
                "grading_worker_enabled": True,
                "supabase_db_url": self.database_url,
                "log_level": "INFO",
                "assessment_model": "m",
                "assessment_concurrency": 1,
                "generator_concurrency": 1,
                "embedding_model": "e",
                "cors_origin_list": ["http://localhost:3000"],
            },
        )()
        async def noop_grading_worker(stop: asyncio.Event):
            await stop.wait()

        with patch.object(main_module, "init_pool"), \
             patch.object(main_module, "close_pool"), \
             patch.object(main_module, "get_settings", return_value=fake_settings), \
             patch.object(grading_worker, "run_worker", new=noop_grading_worker), \
             patch.object(ability_jobs, "propose_changes", new=slow_advisor):
            t0 = time.monotonic()
            with TestClient(create_app()):
                self.assertTrue(ability_jobs.is_running())
                ability_jobs.enqueue([sub_id], self.teacher)
                time.sleep(0.1)
            self.assertLess(time.monotonic() - t0, 3.0)
            self.assertFalse(ability_jobs.is_running())

    def test_propose_abilities_endpoint_auth_validation_and_503(self):
        sub_pub, prof_pub = self._add_submission_with_profile(status="published")
        sub_graded, _ = self._add_submission_with_profile(status="graded")
        sub_no_prof, _ = self._add_submission_with_profile(status="published", with_profile=False)
        sub_decided, prof_decided = self._add_submission_with_profile(status="published")
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.ability_proposals
                  (profile_id, submission_id, status, changes, decided_by, decided_at)
                VALUES (%s, %s, 'dismissed', '[]'::jsonb, %s, %s)
                """,
                (prof_decided, sub_decided, self.teacher, datetime.now(timezone.utc)),
            )
            cur.execute("SELECT student_id FROM public.submissions WHERE id = %s", (sub_pub,))
            student_id = cur.fetchone()["student_id"]
            conn.commit()

        # Chưa đăng nhập -> 401
        self.assertEqual(
            self.client.post(f"/api/assignments/submissions/{sub_pub}/propose-abilities").status_code, 401
        )
        # Học sinh -> 403
        with signed_in(self.app, role="student", student_id=student_id):
            self.assertEqual(
                self.client.post(f"/api/assignments/submissions/{sub_pub}/propose-abilities").status_code, 403
            )
        # Giáo viên lớp khác -> 404
        with signed_in(self.app, role="teacher", user_id=self.other_teacher):
            self.assertEqual(
                self.client.post(f"/api/assignments/submissions/{sub_pub}/propose-abilities").status_code, 404
            )

        with signed_in(self.app, role="teacher", user_id=self.teacher):
            # Chưa công bố -> 409
            self.assertEqual(
                self.client.post(f"/api/assignments/submissions/{sub_graded}/propose-abilities").status_code, 409
            )
            # Chưa có hồ sơ -> 409
            self.assertEqual(
                self.client.post(f"/api/assignments/submissions/{sub_no_prof}/propose-abilities").status_code, 409
            )
            # Đề xuất đã xử lý -> 409 đúng thông báo
            decided_resp = self.client.post(f"/api/assignments/submissions/{sub_decided}/propose-abilities")
            self.assertEqual(decided_resp.status_code, 409)
            self.assertEqual(decided_resp.json()["detail"], "Đề xuất của bài này đã được xử lý.")
            # Worker không chạy -> 503
            self.assertFalse(ability_jobs.is_running())
            self.assertEqual(
                self.client.post(f"/api/assignments/submissions/{sub_pub}/propose-abilities").status_code, 503
            )

        # Worker đang chạy -> 202 {"queued": true} và xử lý thành công (chủ lớp & admin)
        async def advisor(*_args, **_kwargs):
            return self._sample_proposal()

        async def call_endpoint():
            def do_post():
                with signed_in(self.app, role="teacher", user_id=self.teacher):
                    return self.client.post(f"/api/assignments/submissions/{sub_pub}/propose-abilities")

            resp = await asyncio.to_thread(do_post)
            self.assertEqual(resp.status_code, 202, resp.text)
            self.assertEqual(resp.json(), {"queued": True})

            def do_admin_post():
                with signed_in(self.app, role="admin", user_id=self.admin):
                    return self.client.post(f"/api/assignments/submissions/{sub_pub}/propose-abilities")

            resp_admin = await asyncio.to_thread(do_admin_post)
            self.assertEqual(resp_admin.status_code, 202, resp_admin.text)
            self.assertEqual(resp_admin.json(), {"queued": True})

        self._run_worker_until(
            lambda: self._proposal_row(sub_pub) is not None,
            advisor,
            action=call_endpoint,
        )
        self.assertEqual(self._proposal_row(sub_pub)["profile_id"], prof_pub)


if __name__ == "__main__":
    import unittest

    unittest.main()

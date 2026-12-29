import asyncio
import threading
import time
from decimal import Decimal
from unittest.mock import patch

import httpx
import psycopg

from app import grading_worker as worker
from app.agents.submission_grader import GradingOutputError
from app.ai_usage import _usage_context
from tests.submission_fixtures import SubmissionTestCase, graded


def http_error(status):
    request = httpx.Request("POST", "https://gemini.test/BI_MAT")
    return httpx.HTTPStatusError("BI_MAT", request=request, response=httpx.Response(status, request=request))


class GradingWorkerTests(SubmissionTestCase):
    patched_modules = (worker,)

    def setUp(self):
        super().setUp()
        for name, value in (("IDLE_SECONDS", 0.05), ("DATABASE_RETRY_SECONDS", 0.05), ("RETRY_DELAYS", (0.01, 0.01))):
            patcher = patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_until(self, done, grade, *, after=None, cancel=False, timeout=8.0):
        """Chạy worker thật cho tới khi `done()` đúng, rồi dừng như lúc tắt app."""
        async def main():
            stop = asyncio.Event()
            task = asyncio.create_task(worker.run_worker(stop))
            deadline = time.monotonic() + timeout
            if after:
                await after()
            while not done():
                self.assertFalse(task.done(), "worker đã chết")
                self.assertLess(time.monotonic(), deadline, "worker không xong kịp")
                await asyncio.sleep(0.02)
            stop.set()
            if cancel:
                task.cancel()
            await asyncio.gather(task, return_exceptions=cancel)
        with patch.object(worker, "grade_online", new=grade):
            asyncio.run(main())

    def status(self, submission_id):
        return self.row(submission_id)["status"]

    def test_two_connections_never_claim_the_same_submission(self):
        first, second = self.add(), self.add()
        with self.connect() as a, self.connect() as b, self.connect() as c:
            claimed = [worker.claim_next(a), worker.claim_next(b)]  # a chưa commit khi b tìm bài
            self.assertEqual([job["id"] for job in claimed], [first, second])
            self.assertIsNone(worker.claim_next(c))
        self.assertEqual((claimed[0]["attempts"], claimed[0]["grade_level"], claimed[0]["created_by"]), (1, 5, self.teacher))
        self.assertEqual(self.status(first), "grading")

    def test_only_submitted_online_work_is_claimed(self):
        self.add("submitted", mode="paper", file_key="")
        for status in ("assigned", "in_progress", "grading", "graded", "failed"):
            self.add(status)
        with self.connect() as conn:
            self.assertIsNone(worker.claim_next(conn))

    def test_recover_requeues_interrupted_work_until_attempts_run_out(self):
        again, exhausted, untouched = self.add("grading", attempts=2), self.add("grading", attempts=3), self.add("graded")
        with self.connect() as conn:
            self.assertEqual(worker.recover(conn), 2)
        self.assertEqual((self.status(again), self.row(again)["error"]), ("submitted", None))
        self.assertEqual((self.status(exhausted), self.row(exhausted)["error"]), ("failed", worker.INTERRUPTED_MESSAGE))
        self.assertEqual(self.status(untouched), "graded")

    def test_stale_attempt_cannot_overwrite_a_newer_one(self):
        submission = self.add("grading", attempts=2)
        with self.connect() as conn:
            for stale in (worker.finish(conn, submission, 1, graded(), Decimal("7.5")), worker.fail(conn, submission, 1, "cũ"),
                          worker.retry_later(conn, submission, 1), worker.release(conn, submission, 1)):
                self.assertFalse(stale)
            self.assertTrue(worker.finish(conn, submission, 2, graded(), Decimal("7.5")))
            self.assertFalse(worker.fail(conn, submission, 2, "muộn"))
        self.assertEqual((self.status(submission), self.row(submission)["score"]), ("graded", Decimal("7.50")))

    def test_worker_grades_in_order_and_saves_result_score_and_usage_owner(self):
        submissions = [self.add(answers={"multiple_choice:1": "B"}), self.add(answers={"multiple_choice:1": "C"})]
        seen = []

        async def grade(submission, assignment, settings, client):
            seen.append((submission["answers"]["multiple_choice:1"], len(assignment["paper"]["sections"]), _usage_context.get()))
            return graded("correct", "unknown") if len(seen) == 2 else graded()

        self.run_until(lambda: self.status(submissions[1]) == "graded", grade)
        self.assertEqual(seen, [("B", 2, (self.teacher, "grading")), ("C", 2, (self.teacher, "grading"))])
        first, second = map(self.row, submissions)
        self.assertEqual((first["score"], first["attempts"]), (Decimal("7.50"), 1))
        self.assertEqual(first["result"], {**graded(), "model": worker.get_settings().assessment_model})
        self.assertIsNotNone(first["graded_at"])
        self.assertIsNone(second["score"])  # còn câu chưa rõ

    def test_temporary_errors_retry_then_fail_on_the_third_attempt(self):
        for error, message in ((http_error(503), worker.BUSY_MESSAGE), (http_error(429), worker.BUSY_MESSAGE),
                               (httpx.ReadTimeout("BI_MAT"), worker.BUSY_MESSAGE),
                               (GradingOutputError("BI_MAT"), worker.OUTPUT_MESSAGE)):
            with self.subTest(error=type(error).__name__):
                submission, calls = self.add(), []

                async def grade(*_args):
                    calls.append(1)
                    raise error
                self.run_until(lambda: self.status(submission) == "failed", grade)
                self.assertEqual((len(calls), self.row(submission)["error"]), (3, message))

    def test_success_after_one_temporary_error(self):
        submission, calls = self.add(), []

        async def grade(*_args):
            calls.append(1)
            if len(calls) == 1:
                raise http_error(503)
            return graded()
        self.run_until(lambda: self.status(submission) == "graded", grade)
        self.assertEqual((len(calls), self.row(submission)["error"]), (2, None))

    def test_permanent_error_fails_at_once_without_internal_details_and_worker_continues(self):
        bad, bad_key, good = self.add(answers={"x": "hỏng"}), self.add(answers={"x": "khóa"}), self.add()

        async def grade(submission, *_args):
            if submission["answers"]:
                raise KeyError("BI_MAT") if submission["answers"]["x"] == "hỏng" else http_error(400)
            return graded()
        self.run_until(lambda: self.status(good) == "graded", grade)
        for submission in (bad, bad_key):
            row = self.row(submission)
            self.assertEqual((row["status"], row["attempts"], row["error"]), ("failed", 1, worker.UNEXPECTED_MESSAGE))

    def test_worker_survives_database_errors_and_does_not_lose_a_claimed_submission(self):
        submission, failures = self.add(), {"claim_next": 2, "finish": 1}

        def flaky(name):
            real = getattr(worker, name)

            def call(*args):
                if failures[name]:
                    failures[name] -= 1
                    raise psycopg.OperationalError("mất kết nối")
                return real(*args)
            return patch.object(worker, name, call)

        async def grade(*_args):
            return graded()
        with flaky("claim_next"), flaky("finish"):
            self.run_until(lambda: self.status(submission) == "graded", grade)
        self.assertEqual((failures, self.row(submission)["attempts"]), ({"claim_next": 0, "finish": 0}, 1))

    def test_wake_from_another_thread_starts_grading_without_waiting_for_the_poll(self):
        added = []

        async def submit_later():
            await asyncio.sleep(0.3)  # worker đang chờ, chu kỳ hỏi lại là 60 giây
            added.append(await asyncio.to_thread(self.add))
            thread = threading.Thread(target=worker.wake)
            thread.start()
            await asyncio.to_thread(thread.join)

        async def grade(*_args):
            return graded()
        with patch.object(worker, "IDLE_SECONDS", 60):
            self.run_until(lambda: self.status(added[0]) == "graded", grade, after=submit_later, timeout=4.0)
        worker.wake()  # không còn worker: không được lỗi

    def test_shutdown_returns_the_submission_and_does_not_count_the_attempt(self):
        submission, started = self.add(), []

        async def grade(*_args):
            started.append(1)
            await asyncio.sleep(60)
        # Bị hủy khi đang chấm, và khi database đã giao bài nhưng worker chưa kịp nhận.
        for done in (lambda: started, lambda: self.status(submission) == "grading"):
            self.run_until(done, grade, cancel=True)
            self.assertEqual((self.status(submission), self.row(submission)["attempts"]), ("submitted", 0))

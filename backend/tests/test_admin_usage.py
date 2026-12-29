from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row

from app import auth
from app.main import create_app
from app.routers import admin as admin_router
from app.school_year import VN_TZ
from tests.auth_helpers import signed_in
from tests.database import DatabaseTestCase


class AdminUsageApiTests(DatabaseTestCase):
    def setUp(self) -> None:
        @contextmanager
        def _test_get_conn():
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                yield conn

        for target in (auth, admin_router):
            p = patch.object(target, "get_conn", _test_get_conn)
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self._clean_data)
        self.app = create_app()
        self.client = TestClient(self.app)

    def _clean_data(self) -> None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.ai_usage")
            cur.execute("DELETE FROM public.sessions")
            cur.execute("DELETE FROM public.users")
            conn.commit()

    def _today_vn(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AS today")
            return cur.fetchone()["today"]

    def _add_user(self, cur, username: str, full_name: str, role: str) -> UUID:
        cur.execute(
            """
            INSERT INTO public.users (username, password_hash, full_name, role, must_change_password)
            VALUES (%s, %s, %s, %s, false)
            RETURNING id
            """,
            (username, auth.hash_password("MatKhau123"), full_name, role),
        )
        return cur.fetchone()["id"]

    def _insert_usage(
        self,
        cur,
        *,
        created_at: datetime,
        user_id: UUID | None,
        feature: str,
        status: str = "ok",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        cur.execute(
            """
            INSERT INTO public.ai_usage
              (created_at, user_id, feature, model, status, prompt_tokens, completion_tokens, total_tokens, attempts)
            VALUES (%s, %s, %s, 'gemini-test', %s, %s, %s, %s, 1)
            """,
            (created_at, user_id, feature, status, prompt_tokens, completion_tokens, total_tokens),
        )

    def _assert_breakdown_matches_totals(self, body: dict) -> None:
        totals = body["totals"]
        for key in ("by_day", "by_user", "by_feature"):
            rows = body[key]
            self.assertEqual(sum(r["requests"] for r in rows), totals["requests"], key)
            self.assertEqual(sum(r["error_count"] for r in rows), totals["error_count"], key)
            self.assertEqual(sum(r["total_tokens"] for r in rows), totals["total_tokens"], key)

    def test_empty_usage_returns_full_day_series_and_zero_totals(self):
        today_vn = self._today_vn()
        with signed_in(self.app, role="admin", user_id=uuid4()):
            for days in (7, 30, 90):
                resp = self.client.get(f"/api/admin/usage?days={days}")
                self.assertEqual(resp.status_code, 200, resp.text)
                body = resp.json()
                self.assertEqual(body["days"], days)
                self.assertEqual(
                    body["totals"],
                    {
                        "requests": 0,
                        "error_count": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                    },
                )
                self.assertEqual(len(body["by_day"]), days)
                self.assertEqual(body["by_day"][0]["day"], (today_vn - timedelta(days=days - 1)).isoformat())
                self.assertEqual(body["by_day"][-1]["day"], today_vn.isoformat())
                self.assertTrue(all(d["requests"] == 0 and d["total_tokens"] == 0 for d in body["by_day"]))
                self.assertEqual(body["by_user"], [])
                self.assertEqual(body["by_feature"], [])

    def test_totals_empty_days_deleted_user_bigint_and_window_consistency(self):
        today_vn = self._today_vn()
        start_7 = today_vn - timedelta(days=6)
        before_7 = start_7 - timedelta(days=1)

        with self.connect() as conn, conn.cursor() as cur:
            teacher_id = self._add_user(cur, "gv.usage", "Nguyễn Văn Giáo", "teacher")
            deleted_user_id = self._add_user(cur, "gv.xoa", "Sắp Xóa", "teacher")

            # Right at the start of the 7-day Vietnam calendar window -> included in 7d
            self._insert_usage(
                cur,
                created_at=datetime(start_7.year, start_7.month, start_7.day, 0, 0, 0, tzinfo=VN_TZ),
                user_id=teacher_id,
                feature="assessment",
                status="ok",
                prompt_tokens=1_000_000_000,
                completion_tokens=500_000_000,
                total_tokens=1_500_000_000,
            )
            # Today -> included in 7d, pushes sum above 32-bit int max (bigint required)
            self._insert_usage(
                cur,
                created_at=datetime(today_vn.year, today_vn.month, today_vn.day, 10, 0, 0, tzinfo=VN_TZ),
                user_id=teacher_id,
                feature="generation",
                status="ok",
                prompt_tokens=1_000_000_000,
                completion_tokens=500_000_000,
                total_tokens=1_500_000_000,
            )
            # Error call by user that gets deleted -> "Tài khoản đã xóa"
            self._insert_usage(
                cur,
                created_at=datetime(today_vn.year, today_vn.month, today_vn.day, 11, 0, 0, tzinfo=VN_TZ),
                user_id=deleted_user_id,
                feature="evaluation",
                status="error",
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
            )
            # 1 second BEFORE the 7-day window -> excluded from 7d, included in 30d
            self._insert_usage(
                cur,
                created_at=datetime(before_7.year, before_7.month, before_7.day, 23, 59, 59, tzinfo=VN_TZ),
                user_id=teacher_id,
                feature="assessment",
                status="ok",
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
            )
            cur.execute("DELETE FROM public.users WHERE id = %s", (deleted_user_id,))
            conn.commit()

        with signed_in(self.app, role="admin", user_id=uuid4()):
            r7 = self.client.get("/api/admin/usage?days=7")
            self.assertEqual(r7.status_code, 200, r7.text)
            body7 = r7.json()

            r30 = self.client.get("/api/admin/usage?days=30")
            self.assertEqual(r30.status_code, 200, r30.text)
            body30 = r30.json()

        self.assertEqual(body7["totals"]["requests"], 3)
        self.assertEqual(body7["totals"]["error_count"], 1)
        self.assertEqual(body7["totals"]["total_tokens"], 3_000_000_000)
        self.assertEqual(body7["totals"]["prompt_tokens"], 2_000_000_000)
        self.assertEqual(body7["totals"]["completion_tokens"], 1_000_000_000)
        self.assertEqual(len(body7["by_day"]), 7)
        # Empty days between start_7 and today_vn are present with zeros
        empty_days = [d for d in body7["by_day"] if d["requests"] == 0]
        self.assertEqual(len(empty_days), 5)
        self._assert_breakdown_matches_totals(body7)

        deleted_rows = [u for u in body7["by_user"] if u["user_id"] is None]
        self.assertEqual(len(deleted_rows), 1)
        self.assertEqual(deleted_rows[0]["full_name"], "Tài khoản đã xóa")
        self.assertIsNone(deleted_rows[0]["role"])
        self.assertEqual(deleted_rows[0]["requests"], 1)
        self.assertEqual(deleted_rows[0]["error_count"], 1)

        # 30-day window includes the row from before_7
        self.assertEqual(body30["totals"]["requests"], 4)
        self.assertEqual(body30["totals"]["total_tokens"], 3_000_000_150)
        self.assertEqual(len(body30["by_day"]), 30)
        self._assert_breakdown_matches_totals(body30)

    def test_vietnam_timezone_boundary_2330_and_0030_split_into_two_days(self):
        today_vn = self._today_vn()
        yesterday_vn = today_vn - timedelta(days=1)

        # 23:30+07:00 yesterday == 16:30 UTC yesterday
        ts_2330 = datetime(yesterday_vn.year, yesterday_vn.month, yesterday_vn.day, 23, 30, 0, tzinfo=VN_TZ)
        # 00:30+07:00 today == 17:30 UTC yesterday (SAME UTC day, DIFFERENT VN day!)
        ts_0030 = datetime(today_vn.year, today_vn.month, today_vn.day, 0, 30, 0, tzinfo=VN_TZ)

        with self.connect() as conn, conn.cursor() as cur:
            self._insert_usage(cur, created_at=ts_2330, user_id=None, feature="assessment", total_tokens=111)
            self._insert_usage(cur, created_at=ts_0030, user_id=None, feature="generation", total_tokens=222)
            conn.commit()

        with signed_in(self.app, role="admin", user_id=uuid4()):
            resp = self.client.get("/api/admin/usage?days=7")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        by_day = {row["day"]: row for row in body["by_day"]}

        self.assertEqual(by_day[yesterday_vn.isoformat()]["requests"], 1)
        self.assertEqual(by_day[yesterday_vn.isoformat()]["total_tokens"], 111)
        self.assertEqual(by_day[today_vn.isoformat()]["requests"], 1)
        self.assertEqual(by_day[today_vn.isoformat()]["total_tokens"], 222)
        self._assert_breakdown_matches_totals(body)

    def test_invalid_days_and_non_admin_rejected(self):
        with signed_in(self.app, role="admin", user_id=uuid4()):
            for bad in ("0", "1", "14", "31", "-7", "abc"):
                resp = self.client.get(f"/api/admin/usage?days={bad}")
                self.assertIn(resp.status_code, (400, 422), f"days={bad}: {resp.text}")

        with signed_in(self.app, role="teacher", user_id=uuid4()):
            self.assertEqual(self.client.get("/api/admin/usage?days=7").status_code, 403)
        with signed_in(self.app, role="student", user_id=uuid4(), student_id=uuid4()):
            self.assertEqual(self.client.get("/api/admin/usage?days=7").status_code, 403)

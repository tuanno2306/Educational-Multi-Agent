from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app import school_year
from app.access import require_classroom
from app.auth import User, require_staff
from app.db import get_conn

router = APIRouter(prefix="/api", tags=["overview"])

# Bài của học sinh đang học trong lớp, thuộc các bài giao trong khoảng thời gian đang xem.
_CLASS_SUBMISSIONS = """
    WITH subs AS (
      SELECT sub.id, sub.student_id, sub.assignment_id, sub.status, sub.score, sub.result,
             sub.published_at,
             sub.status NOT IN ('assigned', 'in_progress') AS is_submitted,
             COALESCE(sub.submitted_at > a.due_at, false) AS is_late,
             COALESCE(a.due_at < now(), false) AS is_past_due
      FROM public.assignments a
      JOIN public.submissions sub ON sub.assignment_id = a.id
      JOIN public.students st ON st.id = sub.student_id
      WHERE a.classroom_id = %(classroom)s AND a.created_at >= %(since)s
        AND st.is_active AND st.classroom_id = a.classroom_id
    )
"""


def _vi_number(value: Decimal) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def _attention_reasons(row: dict[str, Any]) -> list[dict[str, str]]:
    reasons = []
    if row["missing"] >= 2:
        reasons.append({"code": "missing", "text": f"Quá hạn chưa nộp {row['missing']} bài."})
    if row["recent_count"] >= 2 and row["recent_average"] < 5:
        reasons.append({
            "code": "low",
            "text": f"Điểm trung bình {row['recent_count']} bài gần nhất là {_vi_number(row['recent_average'])}.",
        })
    if row["previous_score"] is not None and row["previous_score"] - row["latest_score"] >= 2:
        reasons.append({
            "code": "drop",
            "text": f"Điểm giảm từ {_vi_number(row['previous_score'])} xuống {_vi_number(row['latest_score'])}.",
        })
    return reasons


@router.get("/classrooms/{classroom_id}/overview")
def get_classroom_overview(
    classroom_id: UUID,
    days: int = Query(default=30, ge=7, le=365),
    user: User = Depends(require_staff),
):
    # Tính cả hôm nay, từ 0 giờ theo giờ Việt Nam.
    today = datetime.now(school_year.VN_TZ).date()
    since = datetime.combine(today - timedelta(days=days - 1), time.min, school_year.VN_TZ)
    params = {"classroom": classroom_id, "since": since}

    with get_conn() as conn, conn.cursor() as cur:
        classroom = require_classroom(cur, user, classroom_id)

        cur.execute(
            _CLASS_SUBMISSIONS + """
            SELECT
              (SELECT COUNT(*) FROM public.students
               WHERE classroom_id = %(classroom)s AND is_active)::int AS student_count,
              (SELECT COUNT(*) FROM public.assignments
               WHERE classroom_id = %(classroom)s AND created_at >= %(since)s)::int AS assignment_count,
              (SELECT COUNT(*)
               FROM public.ability_proposals ap
               JOIN public.student_profiles sp ON sp.id = ap.profile_id
               JOIN public.students st ON st.id = sp.student_id
               WHERE st.classroom_id = %(classroom)s AND st.is_active AND ap.status = 'pending'
              )::int AS pending_proposals,
              COUNT(*)::int AS assigned,
              COUNT(*) FILTER (WHERE is_submitted)::int AS submitted,
              COUNT(*) FILTER (WHERE is_submitted AND NOT is_late)::int AS on_time,
              COUNT(*) FILTER (WHERE is_submitted AND is_late)::int AS late,
              COUNT(*) FILTER (WHERE NOT is_submitted AND is_past_due)::int AS overdue_missing,
              COUNT(*) FILTER (WHERE status = 'graded')::int AS waiting_review,
              COUNT(*) FILTER (WHERE status = 'failed')::int AS failed
            FROM subs
            """,
            params,
        )
        totals = cur.fetchone()

        cur.execute(
            _CLASS_SUBMISSIONS + """
            SELECT * FROM (
              SELECT a.id AS assignment_id, a.title, a.kind, a.created_at,
                     COUNT(*)::int AS published_count,
                     ROUND(AVG(subs.score), 2) AS average
              FROM subs
              JOIN public.assignments a ON a.id = subs.assignment_id
              WHERE subs.status = 'published' AND subs.score IS NOT NULL
              GROUP BY a.id
              ORDER BY a.created_at DESC, a.id DESC
              LIMIT 12
            ) latest
            ORDER BY created_at, assignment_id
            """,
            params,
        )
        score_by_assignment = [{**row, "average": float(row["average"])} for row in cur.fetchall()]

        cur.execute(
            _CLASS_SUBMISSIONS + """
            SELECT MIN(btrim(err->>'error_type')) AS error_type,
                   COUNT(*)::int AS count,
                   COUNT(DISTINCT subs.student_id)::int AS student_count
            FROM subs
            CROSS JOIN LATERAL jsonb_array_elements(
              CASE WHEN jsonb_typeof(subs.result->'questions') = 'array'
                   THEN subs.result->'questions' ELSE '[]'::jsonb END
            ) AS q
            CROSS JOIN LATERAL jsonb_array_elements(
              CASE WHEN jsonb_typeof(q->'errors') = 'array' THEN q->'errors' ELSE '[]'::jsonb END
            ) AS err
            WHERE subs.status = 'published'
              AND q->>'correctness' IS DISTINCT FROM 'correct'
              AND jsonb_typeof(err->'error_type') = 'string'
              AND btrim(err->>'error_type') <> ''
            GROUP BY lower(btrim(err->>'error_type'))
            ORDER BY student_count DESC, count DESC, error_type
            LIMIT 7
            """,
            params,
        )
        common_errors = cur.fetchall()

        cur.execute(
            _CLASS_SUBMISSIONS + """
            , ranked AS (
              SELECT student_id, score,
                     ROW_NUMBER() OVER (PARTITION BY student_id ORDER BY published_at DESC, id DESC) AS position
              FROM subs
              WHERE status = 'published' AND score IS NOT NULL
            ), recent AS (
              SELECT student_id,
                     COUNT(*)::int AS recent_count,
                     ROUND(AVG(score), 2) AS recent_average,
                     MAX(score) FILTER (WHERE position = 1) AS latest_score,
                     MAX(score) FILTER (WHERE position = 2) AS previous_score
              FROM ranked
              WHERE position <= 3
              GROUP BY student_id
            ), missing AS (
              SELECT student_id, COUNT(*)::int AS missing
              FROM subs
              WHERE NOT is_submitted AND is_past_due
              GROUP BY student_id
            )
            SELECT st.id AS student_id, st.full_name, profile.id AS profile_id,
                   COALESCE(missing.missing, 0) AS missing,
                   COALESCE(recent.recent_count, 0) AS recent_count,
                   recent.recent_average, recent.latest_score, recent.previous_score
            FROM public.students st
            LEFT JOIN recent ON recent.student_id = st.id
            LEFT JOIN missing ON missing.student_id = st.id
            LEFT JOIN LATERAL (
              SELECT sp.id FROM public.student_profiles sp
              WHERE sp.student_id = st.id
              ORDER BY sp.created_at DESC, sp.id
              LIMIT 1
            ) profile ON true
            WHERE st.classroom_id = %(classroom)s AND st.is_active
              AND (missing.missing >= 2 OR recent.recent_count >= 2)
            ORDER BY st.full_name, st.id
            """,
            params,
        )
        attention = [
            {
                "profile_id": row["profile_id"],
                "student_id": row["student_id"],
                "full_name": row["full_name"],
                "reasons": reasons,
            }
            for row in cur.fetchall()
            if (reasons := _attention_reasons(row))
        ]
        # Mỗi em chỉ lấy đề mới nhất: đề nháp cũ đã có đề khác thay thì không cần duyệt nữa.
        cur.execute(
            """
            SELECT id, full_name, created_at FROM (
              SELECT DISTINCT ON (pr.profile_id)
                     pr.id, st.full_name, pr.created_at, pr.approved_version_id
              FROM public.practice_reviews pr
              JOIN public.student_profiles sp ON sp.id = pr.profile_id
              JOIN public.students st ON st.id = sp.student_id
              WHERE st.classroom_id = %(classroom)s AND st.is_active AND pr.created_at >= %(since)s
              ORDER BY pr.profile_id, pr.created_at DESC, pr.id DESC
            ) latest
            WHERE NULLIF(btrim(approved_version_id), '') IS NULL
            ORDER BY created_at DESC, id
            LIMIT 20
            """,
            params,
        )
        draft_reviews = cur.fetchall()
        # sort ổn định nên các em cùng số lý do vẫn theo tên.
        attention.sort(key=lambda item: -len(item["reasons"]))

    return {
        "classroom": {"id": classroom["id"], "name": classroom["name"], "grade_level": classroom["grade_level"]},
        "days": days,
        "student_count": totals["student_count"],
        "assignment_count": totals["assignment_count"],
        "submissions": {
            key: totals[key] for key in ("assigned", "submitted", "on_time", "late", "overdue_missing")
        },
        "waiting_review": totals["waiting_review"],
        "failed": totals["failed"],
        "pending_proposals": totals["pending_proposals"],
        "draft_reviews": draft_reviews,
        "score_by_assignment": score_by_assignment,
        "common_errors": common_errors,
        "attention": attention,
    }

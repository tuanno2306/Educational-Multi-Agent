from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from app.access import require_profile
from app.auth import User, require_staff
from app.db import get_conn

router = APIRouter(prefix="/api", tags=["history"])


@router.get("/profiles/{profile_id}/assessments")
def list_profile_assessments(profile_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        require_profile(cur, user, profile_id)
        cur.execute(
            """
            SELECT ar.id,
                   ar.run_id,
                   ar.created_at,
                   ar.source,
                   ar.grading_mode,
                   ar.error,
                   stats.question_count,
                   jsonb_build_object(
                     'correct', stats.correct_count,
                     'partially_correct', stats.partially_correct_count,
                     'incorrect', stats.incorrect_count,
                     'unknown', stats.unknown_count
                   ) AS correctness_counts,
                   EXISTS (
                     SELECT 1
                     FROM jsonb_each(
                       CASE WHEN jsonb_typeof(ar.generation_plan) = 'object'
                            THEN ar.generation_plan
                            ELSE '{}'::jsonb
                       END
                     ) AS kv(k, v)
                     WHERE CASE WHEN jsonb_typeof(kv.v) = 'array'
                                THEN jsonb_array_length(kv.v) > 0
                                ELSE false
                           END
                   ) AS has_plan
            FROM public.assessment_results ar
            CROSS JOIN LATERAL (
              SELECT COUNT(*)::int AS question_count,
                     COUNT(*) FILTER (WHERE q->'performance'->>'correctness' = 'correct')::int AS correct_count,
                     COUNT(*) FILTER (WHERE q->'performance'->>'correctness' = 'partially_correct')::int AS partially_correct_count,
                     COUNT(*) FILTER (WHERE q->'performance'->>'correctness' = 'incorrect')::int AS incorrect_count,
                     COUNT(*) FILTER (WHERE q->'performance'->>'correctness' = 'unknown')::int AS unknown_count
              FROM jsonb_array_elements(
                CASE WHEN jsonb_typeof(ar.assessment) = 'object'
                     THEN CASE WHEN jsonb_typeof(ar.assessment->'questions') = 'array'
                               THEN ar.assessment->'questions'
                               ELSE '[]'::jsonb
                          END
                     ELSE '[]'::jsonb
                END
              ) AS q
            ) stats
            WHERE ar.profile_id = %s
            ORDER BY ar.created_at DESC, ar.id DESC
            LIMIT 100
            """,
            (profile_id,),
        )
        return {"items": cur.fetchall()}


def fetch_assessment_result(cur, user: User, result_id: UUID) -> dict:
    cur.execute(
        """
        SELECT id, run_id, profile_id, source, grading_mode, error,
               assessment, parsed_questions, generation_plan,
               learning_profile, practice_config, created_at
        FROM public.assessment_results
        WHERE id = %s
        """,
        (result_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "Không tìm thấy kết quả đánh giá.")
    try:
        profile = require_profile(cur, user, row["profile_id"])
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "Không tìm thấy kết quả đánh giá.") from exc
        raise
    row["student_name"] = profile["full_name"]
    return row


@router.get("/assessments/{result_id}")
def get_assessment_result(result_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        return fetch_assessment_result(cur, user, result_id)


@router.get("/profiles/{profile_id}/practice-reviews")
def list_profile_practice_reviews(profile_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        require_profile(cur, user, profile_id)
        cur.execute(
            """
            SELECT pr.id,
                   pr.created_at,
                   pr.updated_at,
                   CASE WHEN jsonb_typeof(pr.data->'versions') = 'array'
                        THEN jsonb_array_length(pr.data->'versions')
                        ELSE 0
                   END AS version_count,
                   COALESCE(
                     (
                       SELECT SUM(
                         CASE WHEN jsonb_typeof(sec->'exercises') = 'array'
                              THEN jsonb_array_length(sec->'exercises')
                              ELSE 0
                         END
                       )::int
                       FROM jsonb_array_elements(
                         CASE WHEN jsonb_typeof(pr.data->'versions') = 'array'
                              THEN CASE WHEN jsonb_typeof(pr.data->'versions'->-1->'paper'->'sections') = 'array'
                                        THEN pr.data->'versions'->-1->'paper'->'sections'
                                        ELSE '[]'::jsonb
                                   END
                              ELSE '[]'::jsonb
                         END
                       ) AS sec
                     ),
                     0
                   ) AS question_count,
                   CASE WHEN NULLIF(btrim(pr.approved_version_id), '') IS NOT NULL
                        THEN 'approved'
                        ELSE 'draft'
                   END AS status
            FROM public.practice_reviews pr
            WHERE pr.profile_id = %s
            ORDER BY pr.created_at DESC, pr.id DESC
            LIMIT 100
            """,
            (profile_id,),
        )
        return {"items": cur.fetchall()}


@router.get("/profiles/{profile_id}/ability-history")
def list_profile_ability_history(profile_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        require_profile(cur, user, profile_id)
        cur.execute(
            """
            SELECT ad.code, ad.name_vi AS name
            FROM public.student_profiles sp
            JOIN public.ability_dimensions ad ON ad.ability_tree_id = sp.ability_tree_id
            WHERE sp.id = %s
            ORDER BY ad.display_order, ad.id
            """,
            (profile_id,),
        )
        dimensions = cur.fetchall()

        cur.execute(
            """
            SELECT sub.id,
                   sub.created_at,
                   sub.source,
                   sub.scores,
                   sub.total_score,
                   u.full_name AS changed_by_name,
                   a.title AS submission_title
            FROM (
              SELECT id, created_at, source, scores, total_score, changed_by, proposal_id
              FROM public.ability_score_history
              WHERE profile_id = %s
              ORDER BY created_at DESC, id DESC
              LIMIT 200
            ) sub
            LEFT JOIN public.users u ON u.id = sub.changed_by
            LEFT JOIN public.ability_proposals ap ON ap.id = sub.proposal_id
            LEFT JOIN public.submissions s ON s.id = ap.submission_id
            LEFT JOIN public.assignments a ON a.id = s.assignment_id
            ORDER BY sub.created_at ASC, sub.id ASC
            """,
            (profile_id,),
        )
        items = [
            {
                **row,
                "total_score": float(row["total_score"]) if row["total_score"] is not None else None,
            }
            for row in cur.fetchall()
        ]
        return {"dimensions": dimensions, "items": items}

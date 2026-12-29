from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from app.ability_scores import apply_scores
from app.access import require_profile
from app.auth import User, require_staff
from app.db import get_conn
from app.papers import assignment_questions, text_field

router = APIRouter(prefix="/api", tags=["history"])

TWO_PLACES = Decimal("0.01")
PROPOSAL_NOT_FOUND = "Không tìm thấy đề xuất điểm năng lực."
STALE_PROPOSAL_MESSAGE = "Điểm năng lực đã thay đổi sau khi có đề xuất này. Hãy xem lại."


class AcceptProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scores: dict[str, Any] | None = None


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


def _to_score_dec(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        dec = Decimal(str(raw))
    except Exception:
        return None
    if not dec.is_finite():
        return None
    return dec.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _score_float(raw: Any) -> float | None:
    dec = _to_score_dec(raw)
    return float(dec) if dec is not None else None


def _profile_dimensions_and_scores(cur: Any, profile_id: UUID) -> tuple[dict[str, str], dict[str, Decimal]]:
    cur.execute(
        """
        SELECT ad.code, ad.name_vi
        FROM public.student_profiles sp
        JOIN public.ability_dimensions ad ON ad.ability_tree_id = sp.ability_tree_id
        WHERE sp.id = %s
        """,
        (profile_id,),
    )
    dim_names = {row["code"]: row["name_vi"] for row in cur.fetchall()}

    cur.execute(
        """
        SELECT ad.code, sas.score
        FROM public.student_ability_scores sas
        JOIN public.ability_dimensions ad ON ad.id = sas.dimension_id
        WHERE sas.student_profile_id = %s
        """,
        (profile_id,),
    )
    live_scores = {
        row["code"]: Decimal(row["score"]).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        for row in cur.fetchall()
    }
    return dim_names, live_scores


def _serialize_proposal(
    row: dict[str, Any],
    dim_names: dict[str, str],
    live_scores: dict[str, Decimal],
) -> dict[str, Any]:
    labels_by_id = {
        q.exercise_id: text_field(q.exercise, "label").strip() or f"Câu {q.number}"
        for q in assignment_questions(row.get("kind"), row.get("paper"), row.get("parsed_questions"))
    }
    raw_changes = row.get("changes") if isinstance(row.get("changes"), list) else []
    is_stale = False
    changes: list[dict[str, Any]] = []
    for item in raw_changes:
        if not isinstance(item, dict):
            continue
        code = item.get("dimension_code") if isinstance(item.get("dimension_code"), str) else ""
        curr_dec = _to_score_dec(item.get("current_score"))
        live_dec = live_scores.get(code)
        if live_dec != curr_dec:
            is_stale = True
        raw_ev = item.get("evidence_question_ids") if isinstance(item.get("evidence_question_ids"), list) else []
        evidence = [
            {"exercise_id": qid, "label": labels_by_id.get(qid, qid)}
            for qid in raw_ev
            if isinstance(qid, str) and qid
        ]
        serialized: dict[str, Any] = {
            "dimension_code": code,
            "dimension_name": dim_names.get(code, code),
            "current_score": float(curr_dec) if curr_dec is not None else None,
            "proposed_score": _score_float(item.get("proposed_score")),
            "live_score": float(live_dec) if live_dec is not None else None,
            "reason": item.get("reason") if isinstance(item.get("reason"), str) else "",
            "evidence": evidence,
        }
        if item.get("accepted_score") is not None:
            serialized["accepted_score"] = _score_float(item.get("accepted_score"))
        changes.append(serialized)

    return {
        "id": row["id"],
        "status": row["status"],
        "created_at": row["created_at"],
        "decided_at": row["decided_at"],
        "decided_by_name": row["decided_by_name"],
        "summary": row["summary"],
        "submission_id": row["submission_id"],
        "assignment_title": row["assignment_title"],
        "is_stale": is_stale and row["status"] == "pending",
        "changes": changes,
    }


_SELECT_PROPOSALS = """
    SELECT ap.id,
           ap.profile_id,
           ap.submission_id,
           ap.status,
           ap.changes,
           ap.summary,
           ap.decided_at,
           ap.created_at,
           u.full_name AS decided_by_name,
           a.title AS assignment_title,
           a.kind,
           a.paper,
           a.parsed_questions
    FROM public.ability_proposals ap
    LEFT JOIN public.users u ON u.id = ap.decided_by
    LEFT JOIN public.submissions s ON s.id = ap.submission_id
    LEFT JOIN public.assignments a ON a.id = s.assignment_id
"""


def _fetch_proposal_row(cur: Any, proposal_id: UUID) -> dict[str, Any]:
    cur.execute(_SELECT_PROPOSALS + "    WHERE ap.id = %s", (proposal_id,))
    return cur.fetchone()


def _lock_proposal_for_decision(cur: Any, user: User, proposal_id: UUID) -> tuple[UUID, dict[str, Any]]:
    """Thứ tự khóa chung của hệ thống: bài nộp → hồ sơ → đề xuất (tránh deadlock với ability_jobs)."""
    cur.execute("SELECT profile_id FROM public.ability_proposals WHERE id = %s", (proposal_id,))
    meta = cur.fetchone()
    if meta is None:
        raise HTTPException(404, PROPOSAL_NOT_FOUND)

    profile_id = meta["profile_id"]
    try:
        require_profile(cur, user, profile_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, PROPOSAL_NOT_FOUND) from exc
        raise

    cur.execute("SELECT id FROM public.student_profiles WHERE id = %s FOR UPDATE", (profile_id,))
    if cur.fetchone() is None:
        raise HTTPException(404, PROPOSAL_NOT_FOUND)

    cur.execute(
        """
        SELECT id, profile_id, submission_id, status, changes, summary
        FROM public.ability_proposals
        WHERE id = %s
        FOR UPDATE
        """,
        (proposal_id,),
    )
    proposal = cur.fetchone()
    if proposal is None:
        raise HTTPException(404, PROPOSAL_NOT_FOUND)
    if proposal["status"] != "pending":
        raise HTTPException(409, "Đề xuất này đã được xử lý rồi.")
    return profile_id, proposal


@router.get("/profiles/{profile_id}/ability-proposals")
def list_profile_ability_proposals(
    profile_id: UUID,
    status: Literal["pending", "accepted", "dismissed", "all"] = "pending",
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        require_profile(cur, user, profile_id)
        dim_names, live_scores = _profile_dimensions_and_scores(cur, profile_id)

        cur.execute(
            _SELECT_PROPOSALS + """
            WHERE ap.profile_id = %s AND (%s = 'all' OR ap.status = %s)
            ORDER BY ap.created_at DESC, ap.id DESC
            LIMIT 50
            """,
            (profile_id, status, status),
        )
        rows = cur.fetchall()
        return {"items": [_serialize_proposal(row, dim_names, live_scores) for row in rows]}


@router.post("/ability-proposals/{proposal_id}/accept")
def accept_ability_proposal(
    proposal_id: UUID,
    payload: AcceptProposalRequest | None = None,
    user: User = Depends(require_staff),
):
    with get_conn() as conn, conn.cursor() as cur:
        try:
            profile_id, proposal = _lock_proposal_for_decision(cur, user, proposal_id)
            dim_names, live_scores = _profile_dimensions_and_scores(cur, profile_id)
            raw_changes = [dict(c) for c in proposal["changes"]] if isinstance(proposal["changes"], list) else []
            proposal_dims = {
                c["dimension_code"]
                for c in raw_changes
                if isinstance(c, dict) and isinstance(c.get("dimension_code"), str)
            }

            explicit_scores = payload.scores if payload is not None else None
            if explicit_scores is None:
                for change in raw_changes:
                    code = change.get("dimension_code")
                    if live_scores.get(code) != _to_score_dec(change.get("current_score")):
                        raise HTTPException(409, STALE_PROPOSAL_MESSAGE)
                scores_to_apply: dict[str, Any] = {
                    change["dimension_code"]: change["proposed_score"]
                    for change in raw_changes
                    if isinstance(change.get("dimension_code"), str)
                }
            else:
                if not explicit_scores:
                    raise HTTPException(400, "Cần gửi ít nhất một điểm năng lực.")
                for code in explicit_scores:
                    if code not in proposal_dims:
                        raise HTTPException(400, f"Mã năng lực không có trong đề xuất: {code}.")
                scores_to_apply = explicit_scores

            apply_scores(
                cur,
                profile_id,
                scores=scores_to_apply,
                plain_text_profile=None,
                input_mode=None,
                source="proposal",
                changed_by=user.id,
                proposal_id=proposal_id,
            )

            applied_rounded = {code: _score_float(val) for code, val in scores_to_apply.items()}
            updated_changes = []
            for change in raw_changes:
                item = dict(change)
                code = item.get("dimension_code")
                if code in applied_rounded:
                    item["accepted_score"] = applied_rounded[code]
                updated_changes.append(item)

            cur.execute(
                """
                UPDATE public.ability_proposals
                SET status = 'accepted',
                    changes = %s::jsonb,
                    decided_by = %s,
                    decided_at = now()
                WHERE id = %s AND status = 'pending'
                """,
                (Jsonb(updated_changes), user.id, proposal_id),
            )
            _, new_live_scores = _profile_dimensions_and_scores(cur, profile_id)
            refreshed = _fetch_proposal_row(cur, proposal_id)
            conn.commit()
            return _serialize_proposal(refreshed, dim_names, new_live_scores)
        except HTTPException:
            conn.rollback()
            raise
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(400, str(exc)) from exc


@router.post("/ability-proposals/{proposal_id}/dismiss")
def dismiss_ability_proposal(proposal_id: UUID, user: User = Depends(require_staff)):
    with get_conn() as conn, conn.cursor() as cur:
        try:
            profile_id, _proposal = _lock_proposal_for_decision(cur, user, proposal_id)
            cur.execute(
                """
                UPDATE public.ability_proposals
                SET status = 'dismissed',
                    decided_by = %s,
                    decided_at = now()
                WHERE id = %s AND status = 'pending'
                """,
                (user.id, proposal_id),
            )
            dim_names, live_scores = _profile_dimensions_and_scores(cur, profile_id)
            refreshed = _fetch_proposal_row(cur, proposal_id)
            conn.commit()
            return _serialize_proposal(refreshed, dim_names, live_scores)
        except HTTPException:
            conn.rollback()
            raise

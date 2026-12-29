"""Persist practice paper versions and merge targeted revisions."""

import copy
from uuid import UUID, uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.agents.exercise_evaluator import exercise_id
from app.agents.exercise_generator import SectionRevision
from app.db import get_conn


def load_review(review_id: UUID):
    rid = review_id if isinstance(review_id, UUID) else UUID(str(review_id))
    with get_conn() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT data FROM public.practice_reviews WHERE id = %s",
            (rid,),
        )
        row = cur.fetchone()
    if row is None:
        raise FileNotFoundError(str(rid))
    return row["data"]


def save_review(review):
    review_id = UUID(str(review["review_id"]))
    profile_id = UUID(str(review["generator_input"]["student_profile_id"]))
    raw_created_by = review.get("created_by")
    created_by = UUID(str(raw_created_by)) if raw_created_by else None
    approved_version_id = review.get("approved_version_id")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.practice_reviews
              (id, profile_id, created_by, approved_version_id, data)
            VALUES (%s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (id) DO UPDATE
            SET data = EXCLUDED.data,
                approved_version_id = EXCLUDED.approved_version_id,
                updated_at = now()
            """,
            (review_id, profile_id, created_by, approved_version_id, Jsonb(review)),
        )
        conn.commit()


def new_version(paper, revision=None):
    return {"version_id": uuid4().hex, "paper": paper, "evaluation": None, "revision": revision}


def start_review(payload, paper, materials, created_by=None):
    for section in paper["sections"]:
        for index, exercise in enumerate(section["exercises"]):
            exercise["exercise_id"] = exercise_id(section["question_type"], index)
    version = new_version(paper)
    review = {
        "review_id": uuid4().hex,
        "created_by": str(created_by) if created_by else None,
        "generator_input": payload.model_dump(),
        "materials": materials,
        "versions": [version],
        "approved_version_id": None,
        "pending_proposal": None,
    }
    save_review(review)
    return review


def public_review(review):
    return {key: review[key] for key in ("review_id", "versions", "approved_version_id", "pending_proposal")}


def revision_sections(version, proposal) -> dict[str, SectionRevision]:
    requested = {item["exercise_id"] for item in proposal["targets"]}
    feedback = {item["exercise_id"]: item for item in version["evaluation"]["exercises"]}
    revisions = {}
    for section in version["paper"]["sections"]:
        selected = [(index, exercise) for index, exercise in enumerate(section["exercises"])
                    if exercise["exercise_id"] in requested]
        if selected:
            revisions[section["question_type"]] = SectionRevision(
                indices=[index for index, _ in selected], instruction=proposal["instruction"],
                exercises=[exercise for _, exercise in selected],
                feedback=[feedback[exercise["exercise_id"]] for _, exercise in selected],
            )
    return revisions


def merge_revision(original, generated, revisions):
    """Copy the old paper and replace only exercise content at confirmed positions."""
    replacements = {section["question_type"]: section["exercises"] for section in generated["sections"]}
    if not generated["complete"] or set(replacements) != set(revisions) or len(replacements) != len(generated["sections"]):
        raise ValueError("Chưa sinh đủ các câu cần sửa.")
    paper = copy.deepcopy(original)
    for section in paper["sections"]:
        kind = section["question_type"]
        if kind not in revisions:
            continue
        for index, replacement in zip(revisions[kind].indices, replacements[kind], strict=True):
            exercise = section["exercises"][index]
            for field in ("question", "hints", "answer", "solution"):
                exercise[field] = replacement[field]
            if kind == "multiple_choice":
                exercise["options"] = replacement["options"]
    paper["warnings"] = list(generated["warnings"])
    if "processing_timings" in generated:
        paper["processing_timings"] = copy.deepcopy(generated["processing_timings"])
    return paper

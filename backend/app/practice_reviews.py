"""Persist practice paper versions and merge targeted revisions."""

import copy
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID, uuid4

from app.agents.exercise_evaluator import exercise_id
from app.agents.exercise_generator import SectionRevision
from app.config import ROOT_DIR


REVIEW_DIR = ROOT_DIR / "output" / "practice-reviews"


def load_review(review_id: UUID):
    return json.loads((REVIEW_DIR / f"{review_id.hex}.json").read_text(encoding="utf-8"))


def save_review(review):
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    path = REVIEW_DIR / f"{UUID(review['review_id']).hex}.json"
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", dir=REVIEW_DIR, encoding="utf-8", delete=False) as file:
            temporary = Path(file.name)
            json.dump(review, file, ensure_ascii=False, indent=2)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def new_version(paper, revision=None):
    return {"version_id": uuid4().hex, "paper": paper, "evaluation": None, "revision": revision}


def start_review(payload, paper, materials):
    for section in paper["sections"]:
        for index, exercise in enumerate(section["exercises"]):
            exercise["exercise_id"] = exercise_id(section["question_type"], index)
    version = new_version(paper)
    review = {
        "review_id": uuid4().hex, "generator_input": payload.model_dump(), "materials": materials,
        "versions": [version], "approved_version_id": None, "pending_proposal": None,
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

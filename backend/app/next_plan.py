"""Chuyển kết quả bài nộp đã duyệt sang đầu vào lập đề xuất và kế hoạch đề luyện tiếp theo."""

import copy
from typing import Any

from pydantic import ValidationError

from app.agents.assessment_baseline import Error, ParsedQuestion, Performance, Question
from app.papers import PaperQuestion, assignment_questions, option_fields, text_field
from app.submission_grading import result_questions

_DIAGRAM_MARKER = "\nMô tả hình: "


def _parsed_question(question: PaperQuestion) -> dict[str, Any] | None:
    raw = text_field(question.exercise, "question").strip()
    if _DIAGRAM_MARKER in raw:
        stem, diagram = raw.split(_DIAGRAM_MARKER, 1)
    else:
        stem, diagram = raw, ""
    stem = stem.strip()
    options = option_fields(question.exercise)
    lines = [stem, *(f"{opt_label}. {opt_text}" for opt_label, opt_text in options.items())]
    text = "\n".join(line for line in lines if line).strip()
    if not text:
        return None
    try:
        parsed = ParsedQuestion.model_validate({
            "id": question.exercise_id,
            "text": text,
            "diagram_description": diagram.strip(),
            "references": [],
            "source_pages": [],
        }).model_dump()
        # Tên câu trên đề, để giáo viên không phải đọc mã nội bộ như "q2" hay "multiple_choice:0".
        return {**parsed, "label": text_field(question.exercise, "label").strip() or f"Câu {question.number}"}
    except ValidationError:
        return None


def _valid_errors(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    errors: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            errors.append(Error.model_validate(item).model_dump())
        except ValidationError:
            continue
    return errors


def planning_input(submission: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Trả `(questions, assessed, for_planning)` từ bài nộp; bỏ dòng kết quả hoặc lỗi hỏng."""
    by_id: dict[str, dict[str, Any]] = {}
    for row in result_questions(submission.get("result")):
        exercise_id = row.get("exercise_id")
        if isinstance(exercise_id, str) and exercise_id and exercise_id not in by_id:
            by_id[exercise_id] = row

    questions: list[dict[str, Any]] = []
    assessed: list[dict[str, Any]] = []
    for question in assignment_questions(
        submission.get("kind"), submission.get("paper"), submission.get("parsed_questions")
    ):
        row = by_id.get(question.exercise_id)
        if row is None:
            continue
        parsed = _parsed_question(question)
        if parsed is None:
            continue
        try:
            performance = Performance.model_validate({
                "correctness": row.get("correctness"),
                "completion": row.get("completion"),
            })
            assessed_item = Question.model_validate({
                "question_id": question.exercise_id,
                "performance": performance.model_dump(),
                "errors": _valid_errors(row.get("errors")),
            }).model_dump()
        except ValidationError:
            continue
        questions.append(parsed)
        assessed.append(assessed_item)

    for_planning = copy.deepcopy(assessed)
    for item in for_planning:
        if item["performance"]["correctness"] == "partially_correct":
            item["performance"]["correctness"] = "incorrect"
    return questions, assessed, for_planning

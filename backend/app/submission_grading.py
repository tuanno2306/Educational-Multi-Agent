"""Chấm bài nộp (online và bài giấy của đề luyện) và tính điểm gợi ý. Không truy cập database."""

import asyncio
from decimal import ROUND_HALF_UP, Decimal
import re
from typing import Any

import httpx

from app.agents.assessment_baseline import read_answers
from app.agents.submission_grader import grade_answers
from app.auto_grade import grade_locally, same_value
from app.multimodal import file_parts_from_bytes
from app.papers import PaperQuestion, option_fields, paper_questions, text_field

_POINTS = {"correct": Decimal(1), "partially_correct": Decimal("0.5"), "incorrect": Decimal(0)}
_MC_SELECTION_RE = re.compile(
    r"^\s*(?:(?:câu|đáp\s*án|phương\s*án|chọn)\s+)?"
    r"(?:\(\s*([A-Da-d])\s*\)\.?|\[\s*([A-Da-d])\s*\]\.?|([A-Da-d])[\.\)\:]?)\s*$",
    re.IGNORECASE,
)


class PaperFileError(Exception):
    """Tệp PDF bài làm không mở được hoặc không hợp lệ."""


def _result(question: PaperQuestion, correctness: str, completion: str, feedback: str) -> dict[str, Any]:
    return {
        "exercise_id": question.exercise_id, "number": question.number, "correctness": correctness,
        "completion": completion, "errors": [], "feedback": feedback, "graded_by": "code",
    }


def _question_text(question: PaperQuestion) -> str:
    options = option_fields(question.exercise)
    lines = [text_field(question.exercise, "question"), *(f"{label}. {text}" for label, text in options.items())]
    return "\n".join(lines)


async def _grade_questions(
    questions: list[PaperQuestion],
    answers: dict[str, str],
    grade_level: int | None,
    settings,
    client: httpx.AsyncClient,
) -> dict[str, dict[str, Any]]:
    """Code chấm trước; các câu còn lại gom vào một lượt gọi AI."""
    results: dict[str, dict[str, Any]] = {}
    pending: list[tuple[PaperQuestion, str]] = []
    for question in questions:
        answer = answers.get(question.exercise_id)
        answer = answer if isinstance(answer, str) else ""
        grade = grade_locally(question.question_type, text_field(question.exercise, "answer"), answer)
        if not answer.strip():
            results[question.exercise_id] = _result(question, "incorrect", "not_attempted", "Em chưa làm câu này.")
        elif grade is not None:
            feedback = "" if grade == "correct" else "Em xem lại lời giải nhé."
            results[question.exercise_id] = _result(question, grade, "complete", feedback)
        else:
            pending.append((question, answer))

    if pending:
        graded = await grade_answers(client, settings, grade_level=grade_level, items=[{
            "question_id": question.exercise_id, "question_type": question.question_type,
            "question": _question_text(question), "reference_answer": text_field(question.exercise, "answer"),
            "solution": text_field(question.exercise, "solution"), "student_answer": answer,
            **({"same_value": True} if same_value(text_field(question.exercise, "answer"), answer) else {}),
        } for question, answer in pending])
        for (question, _), item in zip(pending, graded, strict=True):
            results[question.exercise_id] = {
                **_result(question, item.performance.correctness, item.performance.completion, item.feedback),
                "errors": [error.model_dump() for error in item.errors], "graded_by": "ai",
            }
    return results


async def grade_online(submission: dict, assignment: dict, settings, client: httpx.AsyncClient) -> dict[str, Any]:
    """Code chấm trước; các câu còn lại gom vào một lượt gọi AI."""
    answers = submission.get("answers") or {}
    questions = paper_questions(assignment.get("paper"))
    results = await _grade_questions(questions, answers, assignment.get("grade_level"), settings, client)
    return {"questions": [results[question.exercise_id] for question in questions]}


def _non_empty_lines(item: dict[str, Any]) -> list[str]:
    raw = item.get("student_answer")
    if not isinstance(raw, list):
        return []
    return [line.rstrip() for line in raw if isinstance(line, str) and line.strip()]


def _is_blank_item(item: dict[str, Any]) -> bool:
    selection = item.get("student_selection")
    has_selection = isinstance(selection, str) and bool(selection.strip())
    if has_selection or _non_empty_lines(item):
        return False
    return item.get("reading_status") == "blank" or item.get("answer_completion") == "not_attempted"


def _parse_mc_choice(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    match = _MC_SELECTION_RE.match(raw)
    if not match:
        return None
    letter = next(group for group in match.groups() if group is not None)
    return letter.upper()


def _part_prefix(item: dict[str, Any], *, shared_label: bool) -> str:
    label = item.get("part_label").strip() if isinstance(item.get("part_label"), str) else ""
    part_id = item.get("part_id").strip() if isinstance(item.get("part_id"), str) else ""
    chosen = part_id if (shared_label and part_id) else (label or part_id)
    if not chosen:
        return ""
    return chosen if chosen.endswith((":", ")", ".")) else f"{chosen}:"


def _join_readback_text(items: list[dict[str, Any]]) -> str:
    # Bộ đọc hay gắn nhãn "a" cho câu không có ý nhỏ, làm code không so được "a: 16" với "16".
    use_prefix = len(items) > 1
    labels = {
        item["part_label"].strip()
        for item in items
        if isinstance(item.get("part_label"), str) and item["part_label"].strip()
    }
    shared_label = len(items) > 1 and len(labels) == 1
    blocks: list[str] = []
    for item in items:
        lines = _non_empty_lines(item)
        if not lines:
            continue
        body = "\n".join(lines)
        if not use_prefix:
            blocks.append(body)
            continue
        prefix = _part_prefix(item, shared_label=shared_label)
        if not prefix:
            blocks.append(body)
        elif "\n" in body:
            blocks.append(f"{prefix}\n{body}")
        else:
            blocks.append(f"{prefix} {body}")
    return "\n".join(blocks)


def _extract_paper_answer(question: PaperQuestion, items: list[dict[str, Any]]) -> tuple[str, str]:
    if not items or any(item.get("reading_status") == "unclear" for item in items):
        return "unknown", ""
    if all(_is_blank_item(item) for item in items):
        return "blank", ""
    if question.question_type == "multiple_choice":
        choices: set[str] = set()
        for item in items:
            if _is_blank_item(item):
                continue
            choice = _parse_mc_choice(item.get("student_selection"))
            if choice is None:
                return "unknown", ""
            choices.add(choice)
        if len(choices) != 1:
            return "unknown", ""
        return "answered", next(iter(choices))
    text = _join_readback_text(items)
    return ("answered", text) if text.strip() else ("unknown", "")


async def grade_paper_practice(
    assignment: dict,
    pdf_bytes: bytes,
    settings,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    """Đọc bài giấy rồi chấm chung một đường với bài online."""
    questions = paper_questions(assignment.get("paper"))
    if not questions:
        return {"questions": []}

    reader_questions = [
        {
            "id": f"q{question.number}",
            "text": _question_text(question),
            "diagram_description": "",
            "references": [],
        }
        for question in questions
    ]
    exam = [
        {
            "type": "text",
            "text": "\n\n".join(f"Câu {question.number}: {_question_text(question)}" for question in questions),
        }
    ]
    try:
        answer = await asyncio.to_thread(file_parts_from_bytes, pdf_bytes, "bai-lam.pdf", "Bài làm học sinh")
    except Exception as exc:
        raise PaperFileError("Không mở được tệp PDF bài làm. Hãy kiểm tra lại tệp với học sinh.") from exc

    _, readback, _ = await read_answers(client, settings, reader_questions, exam=exam, answer=answer, debug=None)

    grouped: dict[str, list[dict[str, Any]]] = {f"q{question.number}": [] for question in questions}
    for item in readback:
        if isinstance(item, dict) and item.get("question_id") in grouped:
            grouped[item["question_id"]].append(item)

    parsed = {
        question.exercise_id: _extract_paper_answer(question, grouped[f"q{question.number}"])
        for question in questions
    }
    has_any_content = any(state == "answered" for state, _ in parsed.values())

    results: dict[str, dict[str, Any]] = {}
    gradable_questions: list[PaperQuestion] = []
    gradable_answers: dict[str, str] = {}
    for question in questions:
        state, text = parsed[question.exercise_id]
        if state == "unknown" or (state == "blank" and not has_any_content):
            results[question.exercise_id] = {
                **_result(question, "unknown", "unknown", ""),
                "read_answer": "",
            }
        else:
            gradable_questions.append(question)
            gradable_answers[question.exercise_id] = text

    if gradable_questions:
        graded = await _grade_questions(
            gradable_questions, gradable_answers, assignment.get("grade_level"), settings, client
        )
        for question in gradable_questions:
            results[question.exercise_id] = {
                **graded[question.exercise_id],
                "read_answer": gradable_answers[question.exercise_id],
            }

    return {"questions": [results[question.exercise_id] for question in questions]}


def result_questions(result: Any) -> list[dict[str, Any]]:
    rows = result.get("questions") if isinstance(result, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def suggest_score(result: Any) -> Decimal | None:
    """Thang 10, chia đều các câu. None khi còn câu chưa rõ đúng sai."""
    points = [_POINTS.get(row.get("correctness")) for row in result_questions(result)]
    if not points or None in points:
        return None
    return (sum(points) * 10 / len(points)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

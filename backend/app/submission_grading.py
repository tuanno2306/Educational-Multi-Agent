"""Chấm một bài nộp online và tính điểm gợi ý. Không truy cập database."""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from app.agents.submission_grader import grade_answers
from app.auto_grade import grade_locally
from app.papers import PaperQuestion, option_fields, paper_questions, text_field

_POINTS = {"correct": Decimal(1), "partially_correct": Decimal("0.5"), "incorrect": Decimal(0)}


def _result(question: PaperQuestion, correctness: str, completion: str, feedback: str) -> dict[str, Any]:
    return {
        "exercise_id": question.exercise_id, "number": question.number, "correctness": correctness,
        "completion": completion, "errors": [], "feedback": feedback, "graded_by": "code",
    }


def _question_text(question: PaperQuestion) -> str:
    options = option_fields(question.exercise)
    lines = [text_field(question.exercise, "question"), *(f"{label}. {text}" for label, text in options.items())]
    return "\n".join(lines)


async def grade_online(submission: dict, assignment: dict, settings, client: httpx.AsyncClient) -> dict[str, Any]:
    """Code chấm trước; các câu còn lại gom vào một lượt gọi AI."""
    answers = submission.get("answers") or {}
    results: dict[str, dict[str, Any]] = {}
    pending: list[tuple[PaperQuestion, str]] = []
    questions = paper_questions(assignment.get("paper"))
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
        graded = await grade_answers(client, settings, grade_level=assignment.get("grade_level"), items=[{
            "question_id": question.exercise_id, "question_type": question.question_type,
            "question": _question_text(question), "reference_answer": text_field(question.exercise, "answer"),
            "solution": text_field(question.exercise, "solution"), "student_answer": answer,
        } for question, answer in pending])
        for (question, _), item in zip(pending, graded, strict=True):
            results[question.exercise_id] = {
                **_result(question, item.performance.correctness, item.performance.completion, item.feedback),
                "errors": [error.model_dump() for error in item.errors], "graded_by": "ai",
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

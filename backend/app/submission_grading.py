"""Chấm bài nộp (online, bài giấy đề luyện và đề kiểm tra) và tính điểm gợi ý. Không truy cập database."""

import asyncio
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from app.agents.assessment_baseline import read_answers
from app.agents.assessment_pdf_text import embedded_text_parts
from app.agents.submission_grader import grade_answers
from app.auto_grade import grade_locally, same_value
from app.multimodal import file_parts_from_bytes
from app.papers import PaperQuestion, exam_questions, option_fields, paper_questions, parse_mc_choice, text_field

_POINTS = {"correct": Decimal(1), "partially_correct": Decimal("0.5"), "incorrect": Decimal(0)}
SUBMISSION_PDF_ERROR = "Không mở được tệp PDF bài làm. Hãy kiểm tra lại tệp với học sinh."
EXAM_PDF_ERROR = "Không mở được tệp PDF đề kiểm tra. Hãy kiểm tra lại tệp đề."
ANSWER_KEY_PDF_ERROR = "Không mở được tệp PDF đáp án. Hãy kiểm tra lại tệp đáp án."


class PaperFileError(Exception):
    """Tệp PDF bài làm hoặc đề kiểm tra không mở được hoặc không hợp lệ."""


async def pdf_parts(
    data: bytes,
    filename: str,
    label: str,
    *,
    error_message: str = SUBMISSION_PDF_ERROR,
) -> list[dict]:
    """Trích lớp chữ có sẵn và ảnh từng trang PDF (như luồng đánh giá)."""
    try:
        image_parts = await asyncio.to_thread(file_parts_from_bytes, data, filename, label)
    except Exception as exc:
        raise PaperFileError(error_message) from exc
    text_parts = await asyncio.to_thread(embedded_text_parts, data, label)
    return [*text_parts, *image_parts]


def _result(question: PaperQuestion, correctness: str, completion: str, feedback: str) -> dict[str, Any]:
    return {
        "exercise_id": question.exercise_id, "number": question.number, "correctness": correctness,
        "completion": completion, "errors": [], "feedback": feedback, "graded_by": "code",
    }


def _question_text(question: PaperQuestion) -> str:
    options = option_fields(question.exercise)
    lines = [text_field(question.exercise, "question"), *(f"{label}. {text}" for label, text in options.items())]
    return "\n".join(lines)


def _mc_answer_with_text(question: PaperQuestion, answer: str) -> str:
    label = answer.strip().upper()
    option_text = option_fields(question.exercise).get(label, "").strip()
    return f"{label}. {option_text}" if option_text else answer


def _local_reference(question: PaperQuestion) -> str:
    reference = text_field(question.exercise, "answer")
    return (parse_mc_choice(reference) or "") if question.question_type == "multiple_choice" else reference


def grade_multiple_choice(paper: Any, answers: Any) -> list[dict[str, str]]:
    """Đúng/sai các câu trắc nghiệm, tính bằng code để báo ngay cho học sinh sau khi nộp.

    Bỏ qua câu có đáp án không rõ A-D: câu đó phải chờ AI và giáo viên.
    """
    answers = answers if isinstance(answers, dict) else {}
    graded = []
    for question in paper_questions(paper):
        reference = _local_reference(question)
        if question.question_type != "multiple_choice" or not reference:
            continue
        answer = answers.get(question.exercise_id)
        correctness = grade_locally("multiple_choice", reference, answer if isinstance(answer, str) else "")
        if correctness is not None:
            graded.append({"exercise_id": question.exercise_id, "correctness": correctness})
    return graded


async def _grade_questions(
    questions: list[PaperQuestion],
    answers: dict[str, str],
    grade_level: int | None,
    settings,
    client: httpx.AsyncClient,
    *,
    context_parts: list[dict] | None = None,
) -> dict[str, dict[str, Any]]:
    """Code chấm trước; các câu còn lại gom vào một lượt gọi AI."""
    results: dict[str, dict[str, Any]] = {}
    pending: list[tuple[PaperQuestion, str]] = []
    for question in questions:
        answer = answers.get(question.exercise_id)
        answer = answer if isinstance(answer, str) else ""
        grade = grade_locally(question.question_type, _local_reference(question), answer)
        if not answer.strip():
            results[question.exercise_id] = _result(question, "incorrect", "not_attempted", "Em chưa làm câu này.")
        elif grade is not None:
            has_solution = bool(text_field(question.exercise, "solution").strip())  # đề kiểm tra không có lời giải
            feedback = "" if grade == "correct" else "Em xem lại lời giải nhé." if has_solution else "Em xem lại câu này nhé."
            results[question.exercise_id] = _result(question, grade, "complete", feedback)
        else:
            student_for_ai = _mc_answer_with_text(question, answer) if question.question_type == "multiple_choice" else answer
            pending.append((question, student_for_ai))

    if pending:
        items = []
        for question, student_for_ai in pending:
            reference = text_field(question.exercise, "answer")
            ref_or_none = reference if reference.strip() else None
            items.append({
                "question_id": question.exercise_id,
                "question_type": question.question_type,
                "question": _question_text(question),
                "reference_answer": ref_or_none,
                "solution": text_field(question.exercise, "solution"),
                "student_answer": student_for_ai,
                **({"same_value": True} if ref_or_none and same_value(ref_or_none, student_for_ai) else {}),
            })
        kwargs = {"context_parts": context_parts} if context_parts else {}
        graded = await grade_answers(client, settings, grade_level=grade_level, items=items, **kwargs)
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
            choice = parse_mc_choice(item.get("student_selection"))
            if choice is None:
                return "unknown", ""
            choices.add(choice)
        if len(choices) != 1:
            return "unknown", ""
        return "answered", next(iter(choices))
    text = _join_readback_text(items)
    return ("answered", text) if text.strip() else ("unknown", "")


async def _grade_paper(
    questions: list[PaperQuestion],
    exam_parts: list[dict],
    pdf_bytes: bytes,
    grade_level: int | None,
    settings,
    client: httpx.AsyncClient,
    *,
    context_parts: list[dict] | None = None,
) -> dict[str, Any]:
    """Đọc bài giấy rồi chấm chung một đường với bài online."""
    if not questions:
        return {"questions": []}

    reader_questions = []
    for question in questions:
        label = text_field(question.exercise, "label")
        text = f"{label}: {_question_text(question)}" if label else _question_text(question)
        reader_questions.append({
            "id": f"q{question.number}",
            "text": text,
            "diagram_description": "",
            "references": [],
        })
    try:
        answer = await asyncio.to_thread(file_parts_from_bytes, pdf_bytes, "bai-lam.pdf", "Bài làm học sinh")
    except Exception as exc:
        raise PaperFileError(SUBMISSION_PDF_ERROR) from exc

    _, readback, _ = await read_answers(client, settings, reader_questions, exam=exam_parts, answer=answer, debug=None)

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
            gradable_questions, gradable_answers, grade_level, settings, client, context_parts=context_parts
        )
        for question in gradable_questions:
            results[question.exercise_id] = {
                **graded[question.exercise_id],
                "read_answer": gradable_answers[question.exercise_id],
            }

    return {"questions": [results[question.exercise_id] for question in questions]}


async def grade_paper_practice(
    assignment: dict,
    pdf_bytes: bytes,
    settings,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    """Đọc bài giấy của đề luyện rồi chấm chung một đường với bài online."""
    questions = paper_questions(assignment.get("paper"))
    if not questions:
        return {"questions": []}
    exam = [
        {
            "type": "text",
            "text": "\n\n".join(f"Câu {question.number}: {_question_text(question)}" for question in questions),
        }
    ]
    return await _grade_paper(questions, exam, pdf_bytes, assignment.get("grade_level"), settings, client)


async def grade_paper_exam(
    assignment: dict,
    pdf_bytes: bytes,
    exam_bytes: bytes,
    settings,
    client: httpx.AsyncClient,
    *,
    exam_parts: list[dict] | None = None,
) -> dict[str, Any]:
    """Đọc bài giấy của đề kiểm tra rồi chấm kèm ảnh và chữ của đề."""
    questions = exam_questions(assignment.get("parsed_questions"))
    if not questions:
        return {"questions": []}
    prepared_exam = (
        exam_parts
        if exam_parts is not None
        else await pdf_parts(exam_bytes, "de-kiem-tra.pdf", "Đề kiểm tra", error_message=EXAM_PDF_ERROR)
    )
    return await _grade_paper(
        questions, prepared_exam, pdf_bytes, assignment.get("grade_level"), settings, client, context_parts=prepared_exam
    )


def result_questions(result: Any) -> list[dict[str, Any]]:
    rows = result.get("questions") if isinstance(result, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def suggest_score(result: Any) -> Decimal | None:
    """Thang 10, chia đều các câu. None khi còn câu chưa rõ đúng sai."""
    points = [_POINTS.get(row.get("correctness")) for row in result_questions(result)]
    if not points or None in points:
        return None
    return (sum(points) * 10 / len(points)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

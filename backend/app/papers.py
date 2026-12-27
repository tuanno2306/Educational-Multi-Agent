"""Đọc bản chụp đề luyện và đề kiểm tra đã tách câu, dùng chung cho học sinh, bộ chấm và giáo viên."""

from typing import Any, NamedTuple

_EXAM_QUESTION_TYPES = frozenset({"multiple_choice", "fill_blank", "short_answer", "written"})


class PaperQuestion(NamedTuple):
    exercise_id: str
    number: int
    question_type: str
    exercise: dict[str, Any]


def paper_questions(paper: Any) -> list[PaperQuestion]:
    """Các câu theo thứ tự đề. Bỏ qua phần hỏng thay vì lỗi, vì đề được lưu dạng jsonb tự do."""
    questions: list[PaperQuestion] = []
    sections = paper.get("sections") if isinstance(paper, dict) else None
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict):
            continue
        question_type, exercises = section.get("question_type"), section.get("exercises")
        if not isinstance(question_type, str) or not isinstance(exercises, list):
            continue
        for index, exercise in enumerate(exercises):
            if not isinstance(exercise, dict):
                continue
            raw_id = exercise.get("exercise_id")
            exercise_id = raw_id if isinstance(raw_id, str) and raw_id else f"{question_type}:{index}"
            questions.append(PaperQuestion(exercise_id, len(questions) + 1, question_type, exercise))
    return questions


def _exam_option_map(raw: Any) -> dict[str, str]:
    if isinstance(raw, list):
        mapped: dict[str, str] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            label, text = item.get("label"), item.get("text")
            if isinstance(label, str) and len(label) == 1 and label in "ABCD" and isinstance(text, str):
                if label in mapped:
                    return {}
                mapped[label] = text.strip()
        return mapped
    if isinstance(raw, dict):
        return {label: raw[label].strip() for label in "ABCD" if isinstance(raw.get(label), str)}
    return {}


def exam_questions(parsed: Any) -> list[PaperQuestion]:
    """Đổi `assignments.parsed_questions` sang `PaperQuestion`; bỏ qua phần tử hỏng."""
    if not isinstance(parsed, list):
        return []
    questions: list[PaperQuestion] = []
    seen_ids: set[str] = set()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        raw_text = item.get("text")
        question_type = item.get("question_type")
        if not isinstance(raw_text, str) or not raw_text.strip():
            continue
        if not isinstance(question_type, str) or question_type not in _EXAM_QUESTION_TYPES:
            continue
        number = len(questions) + 1
        raw_id = item.get("id")
        exercise_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else f"q{number}"
        if exercise_id in seen_ids:
            continue
        seen_ids.add(exercise_id)

        raw_label = item.get("label")
        label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else f"Câu {number}"
        raw_diagram = item.get("diagram_description")
        diagram = raw_diagram.strip() if isinstance(raw_diagram, str) else ""
        text = raw_text.strip()
        question_text = f"{text}\nMô tả hình: {diagram}" if diagram else text
        raw_ref = item.get("reference_answer")
        answer = raw_ref.strip() if isinstance(raw_ref, str) else ""

        options = _exam_option_map(item.get("options")) if question_type == "multiple_choice" else {}
        if question_type == "multiple_choice" and len(options) < 2:
            question_type = "short_answer"
            options = {}

        exercise: dict[str, Any] = {
            "question": question_text,
            "answer": answer,
            "solution": "",
            "label": label,
        }
        if options:
            exercise["options"] = options
        questions.append(PaperQuestion(exercise_id, number, question_type, exercise))
    return questions


def assignment_questions(kind: str | None, paper: Any, parsed_questions: Any) -> list[PaperQuestion]:
    if kind == "exam":
        return exam_questions(parsed_questions)
    if kind == "practice":
        return paper_questions(paper)
    return []


def text_field(exercise: dict[str, Any], key: str) -> str:
    value = exercise.get(key)
    return value if isinstance(value, str) else ""


def option_fields(exercise: dict[str, Any]) -> dict[str, str]:
    options = exercise.get("options")
    if not isinstance(options, dict):
        return {}
    return {label: options[label] for label in "ABCD" if isinstance(options.get(label), str)}

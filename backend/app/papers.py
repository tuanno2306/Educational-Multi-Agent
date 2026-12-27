"""Đọc bản chụp đề luyện đã giao, dùng chung cho học sinh, bộ chấm và giáo viên."""

from typing import Any, NamedTuple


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


def text_field(exercise: dict[str, Any], key: str) -> str:
    value = exercise.get(key)
    return value if isinstance(value, str) else ""


def option_fields(exercise: dict[str, Any]) -> dict[str, str]:
    options = exercise.get("options")
    if not isinstance(options, dict):
        return {}
    return {label: options[label] for label in "ABCD" if isinstance(options.get(label), str)}

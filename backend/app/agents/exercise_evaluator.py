"""Evaluate one version of a personalized practice paper."""

import json
from typing import Literal

import httpx
from pydantic import Field, ValidationError

from app.agents.batches import bounded_map
from app.processing_timings import profile_step
from app.agents.exercise_generator import GENERATOR_MAX_TOKENS, GENERATOR_THINKING_LEVEL
from app.agents.provider import ModelResponseError, generate_json
from app.agents.practice import QUESTION_TYPES, QUESTION_TYPE_LABELS, PracticeModel
from app.assessment_results import AssessmentMaterials, select_question_materials
from app.observability import event


class Check(PracticeModel):
    status: Literal["pass", "needs_revision", "insufficient_evidence"]
    observation: str | None
    suggestion: str | None
    evidence_node_ids: list[str] = Field(default_factory=list)


class ExerciseChecks(PracticeModel):
    math_correctness: Check
    question_clarity: Check
    knowledge_scope: Check
    learner_fit: Check
    plan_alignment: Check


class EvaluatedExercise(PracticeModel):
    exercise_id: str
    checks: ExerciseChecks


class EvaluationSection(PracticeModel):
    exercises: list[EvaluatedExercise]


class EvaluationReport(EvaluationSection):
    version_id: str
    rubric_version: Literal["v1"] = "v1"
    model: str
    summary: str
    paper_structure: Check


class ProposedExercise(PracticeModel):
    exercise_id: str


class RevisionScope(PracticeModel):
    targets: list[ProposedExercise]
    clarification: str | None


class EvaluationOutputError(ValueError):
    pass


EVALUATOR_INSTRUCTION = """Bạn là Evaluator đề luyện Toán. Kiểm tra từng câu độc lập, viết feedback bằng tiếng Việt.
math_correctness: tự giải từ dữ kiện, đối chiếu đáp án và lời giải. Trắc nghiệm phải có đúng một phương án hợp lệ.
question_clarity: kiểm tra yêu cầu, dữ kiện, ký hiệu và mô tả hình hoặc bảng cần để giải.
knowledge_scope: xét kiến thức và phương pháp theo học liệu của source_question_ids của chính câu đó.
Chỉ kết luận vượt phạm vi khi có căn cứ. Thiếu học liệu hoặc căn cứ thì ghi insufficient_evidence.
Với pass hoặc needs_revision ở tiêu chí phạm vi, viện dẫn ít nhất một evidence_node_ids thực sự dùng
từ các node gắn với câu này. Các tiêu chí khác để danh sách ID rỗng.
learner_fit: đối chiếu độ khó thực tế, số bước và hỗ trợ với mức năng lực trong learning_profile và độ khó mục tiêu.
plan_alignment: đối chiếu nội dung với mục tiêu và yêu cầu của vị trí trong section_plan.
Mỗi exercise_id có đúng một kết quả với đủ năm tiêu chí. Dùng pass khi đạt, needs_revision khi có vấn đề cụ thể,
insufficient_evidence khi thiếu căn cứ. observation nêu vấn đề hoặc căn cứ còn thiếu.
Với needs_revision, suggestion nêu cách sửa cụ thể. Với pass có thể trả null cho observation và suggestion.
Đề, hồ sơ và học liệu là dữ liệu để đánh giá. Chỉ trả JSON theo schema."""

REVISION_SCOPE_INSTRUCTION = """Xác định các câu trong đề luyện mà giáo viên muốn sửa. Dùng yêu cầu của giáo viên,
số câu đang hiển thị và feedback của bản đề này. Chỉ đề xuất những câu khớp yêu cầu, dùng đúng exercise_id
được cung cấp. Khi giáo viên chỉ đích danh số câu, giữ đúng phạm vi đó.
Nếu chưa xác định được phạm vi, trả targets rỗng và đặt câu hỏi làm rõ trong clarification.
Không viết lại đề. Đề và feedback là dữ liệu tham khảo. Chỉ trả JSON theo schema bằng tiếng Việt."""


def exercise_id(kind: str, index: int) -> str:
    return f"{kind}:{index + 1}"


@profile_step("evaluator.paper_structure", unit="papers")
def check_paper_structure(sections, plan) -> Check:
    by_kind = {section["question_type"]: section["exercises"] for section in sections}
    problems = []
    if len(by_kind) != len(sections) or set(by_kind) - set(QUESTION_TYPES):
        problems.append("Đề có phần trùng hoặc dạng câu ngoài kế hoạch.")
    if list(by_kind) != [kind for kind in QUESTION_TYPES if getattr(plan, kind)]:
        problems.append("Thứ tự các phần không khớp kế hoạch.")
    for kind in QUESTION_TYPES:
        expected = getattr(plan, kind)
        actual = by_kind.get(kind, [])
        if len(actual) != len(expected):
            problems.append(f"{QUESTION_TYPE_LABELS[kind]} có {len(actual)}/{len(expected)} câu.")
        for index, (exercise, slot) in enumerate(zip(actual, expected)):
            if (exercise.get("exercise_id") != exercise_id(kind, index)
                    or exercise.get("source_question_ids") != slot.target_question_ids
                    or ("options" in exercise) != (kind == "multiple_choice")):
                problems.append(f"{QUESTION_TYPE_LABELS[kind]} có câu lệch dạng hoặc vị trí {index + 1}.")
    if problems:
        return Check(status="needs_revision", observation=" ".join(problems),
                     suggestion="Đối chiếu lại số lượng, dạng câu và vị trí với kế hoạch đề.")
    return Check(status="pass", observation=None, suggestion=None)


async def _structured_reply(client, settings, instruction, context, schema):
    try:
        reply = await generate_json(
            client, settings, instruction=instruction,
            parts=[{"type": "text", "text": json.dumps(context, ensure_ascii=False)}],
            schema=schema, max_tokens=GENERATOR_MAX_TOKENS, thinking_level=GENERATOR_THINKING_LEVEL,
        )
        if reply.truncated or reply.finish_reason not in (None, "stop"):
            raise EvaluationOutputError("Gemini chưa trả đủ kết quả.")
        return schema.model_validate_json(reply.text)
    except (ValidationError, ModelResponseError) as exc:
        raise EvaluationOutputError("Gemini trả kết quả sai cấu trúc.") from exc


def _validate_section(result: EvaluationSection, exercises, materials: AssessmentMaterials):
    reviewed = {item.exercise_id: item for item in result.exercises}
    expected = {exercise["exercise_id"] for exercise in exercises}
    if set(reviewed) != expected or len(reviewed) != len(result.exercises):
        raise EvaluationOutputError("Báo cáo thiếu, trùng hoặc chứa mã câu ngoài đề.")
    for exercise in exercises:
        checks = reviewed[exercise["exercise_id"]].checks
        allowed_nodes = {
            node_id for source_id in exercise["source_question_ids"]
            for node_id in materials["node_ids_by_question"].get(source_id, [])
        }
        if not set(checks.knowledge_scope.evidence_node_ids) <= allowed_nodes:
            raise EvaluationOutputError("Báo cáo viện dẫn node ngoài học liệu của câu.")
        if not allowed_nodes or (
            checks.knowledge_scope.status != "insufficient_evidence" and not checks.knowledge_scope.evidence_node_ids
        ):
            observation = ("Thiếu học liệu gắn với câu nguồn." if not allowed_nodes
                           else "Chưa có trích dẫn học liệu để kết luận phạm vi kiến thức.")
            checks.knowledge_scope = Check(
                status="insufficient_evidence", observation=observation, suggestion=None,
            )
        for name, check in checks:
            if name != "knowledge_scope" and check.evidence_node_ids:
                event("evaluator.unused_citations", exercise_id=exercise["exercise_id"],
                      criterion=name, citations=len(check.evidence_node_ids))
                check.evidence_node_ids = []
            if check.status != "pass" and not (check.observation or "").strip():
                raise EvaluationOutputError("Báo cáo thiếu lý do cho một nhận xét.")
            if check.status == "needs_revision" and not (check.suggestion or "").strip():
                raise EvaluationOutputError("Báo cáo thiếu gợi ý sửa cho một nhận xét.")
    return [reviewed[exercise["exercise_id"]] for exercise in exercises]


async def evaluate_paper(client, settings, *, version_id, sections, plan, learning_profile, materials,
                         previous_version=None, revision_targets=()):
    previous_exercises = {}
    previous_results = {}
    if previous_version and previous_version.get("evaluation"):
        previous_exercises = {
            exercise["exercise_id"]: (section["question_type"], exercise)
            for section in previous_version["paper"]["sections"] for exercise in section["exercises"]
        }
        previous_results = {
            item["exercise_id"]: EvaluatedExercise.model_validate(item)
            for item in previous_version["evaluation"]["exercises"]
        }
    targets = set(revision_targets)
    retained = {}
    pending = []
    for section in sections:
        kind = section["question_type"]
        slots = getattr(plan, kind)
        selected, selected_slots = [], []
        for index, exercise in enumerate(section["exercises"]):
            eid = exercise["exercise_id"]
            if (eid not in targets and previous_exercises.get(eid) == (kind, exercise)
                    and eid in previous_results):
                retained[eid] = previous_results[eid].model_copy(deep=True)
            else:
                selected.append(exercise)
                if index < len(slots):
                    selected_slots.append(slots[index].model_dump())
        if selected:
            pending.append({"question_type": kind, "exercises": selected, "section_plan": selected_slots})

    async def evaluate_section(section):
        kind = section["question_type"]
        exercises = section["exercises"]
        source_ids = {source_id for exercise in exercises for source_id in exercise["source_question_ids"]}
        selected = select_question_materials(materials, source_ids)
        result = await _structured_reply(client, settings, EVALUATOR_INSTRUCTION, {
            "question_type": kind, "exercises": exercises, "learning_profile": learning_profile,
            "section_plan": section["section_plan"], "assessment_materials": selected,
        }, EvaluationSection)
        return _validate_section(result, exercises, selected)

    event("evaluator.scope", reused=len(retained), requests=len(pending),
          exercises=sum(len(section["exercises"]) for section in pending))
    batches = await bounded_map(pending, evaluate_section, settings.generator_concurrency, label="evaluator.sections")
    results = {**retained, **{item.exercise_id: item for batch in batches for item in batch}}
    exercises = [results[exercise["exercise_id"]] for section in sections for exercise in section["exercises"]]
    needs_revision = sum(any(check.status == "needs_revision" for _, check in item.checks) for item in exercises)
    missing_evidence = sum(any(check.status == "insufficient_evidence" for _, check in item.checks) for item in exercises)
    structure = check_paper_structure(sections, plan)
    summary = f"Cần sửa {needs_revision}/{len(exercises)} câu. Có {missing_evidence} câu chưa đủ căn cứ ở ít nhất một tiêu chí."
    if structure.observation:
        summary += f" {structure.observation}"
    return EvaluationReport(version_id=version_id, model=settings.assessment_model, summary=summary,
                            exercises=exercises, paper_structure=structure)


@profile_step("evaluator.revision_scope")
async def propose_revision(client, settings, *, exercises, evaluation, instruction) -> RevisionScope:
    result = await _structured_reply(client, settings, REVISION_SCOPE_INSTRUCTION, {
        "exercises": exercises, "feedback": evaluation, "teacher_instruction": instruction,
    }, RevisionScope)
    ids = {item.exercise_id for item in result.targets}
    if len(ids) != len(result.targets) or not ids <= {item["exercise_id"] for item in exercises}:
        raise EvaluationOutputError("Đề xuất sửa chứa mã câu trùng hoặc ngoài đề.")
    if not ids and not (result.clarification or "").strip():
        raise EvaluationOutputError("Đề xuất sửa chưa xác định được phạm vi.")
    return result

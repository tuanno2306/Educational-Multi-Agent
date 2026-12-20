"""Teacher quotas and a shared paper plan, independent of recommendation count."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator


QUESTION_TYPES = ("multiple_choice", "fill_blank", "short_answer", "written")
QUESTION_TYPE_LABELS = {
    "multiple_choice": "Trắc nghiệm", "fill_blank": "Điền khuyết",
    "short_answer": "Trả lời ngắn", "written": "Tự luận",
}
QuestionType = Literal["multiple_choice", "fill_blank", "short_answer", "written"]


class PracticeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PracticeConfig(PracticeModel):
    multiple_choice: int = Field(default=5, ge=0, le=100)
    fill_blank: int = Field(default=0, ge=0, le=100)
    short_answer: int = Field(default=0, ge=0, le=100)
    written: int = Field(default=3, ge=0, le=100)

    @model_validator(mode="after")
    def limit_total(self):
        if sum(self.model_dump().values()) > 100:
            raise ValueError("Tổng số câu cho một đề tối đa là 100.")
        return self


class PlannedExercise(PracticeModel):
    target_question_ids: list[str] = Field(min_length=1)
    learning_objective: str = Field(min_length=1)
    difficulty: Literal["foundation", "standard", "application", "advanced"]
    difficulty_reason: str = Field(min_length=1)
    support: str


class GenerationPlan(PracticeModel):
    multiple_choice: list[PlannedExercise] = Field(default_factory=list)
    fill_blank: list[PlannedExercise] = Field(default_factory=list)
    short_answer: list[PlannedExercise] = Field(default_factory=list)
    written: list[PlannedExercise] = Field(default_factory=list)


def generation_plan_schema(config: PracticeConfig, incorrect_ids: list[str]):
    # Constrain IDs to the actual incorrect questions; the generator never writes IDs.
    allowed_id = Literal[tuple(incorrect_ids)]
    item = create_model("PlannedExercise", __base__=PlannedExercise,
                        target_question_ids=(list[allowed_id], Field(min_length=1)))
    return create_model("GenerationPlan", __base__=PracticeModel, **{
        kind: (list[item], Field(min_length=count, max_length=count))
        for kind, count in config.model_dump().items()
    })

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


# --- Classrooms & Students ---
class ClassroomCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    grade_level: int = Field(..., ge=1, le=12)
    academic_year: str | None = "2025-2026"


class StudentCreate(BaseModel):
    classroom_id: UUID
    student_code: str | None = None
    full_name: str = Field(..., min_length=1, max_length=160)
    grade_level: int = Field(..., ge=1, le=12)
    input_mode: Literal["plain_text", "structured", "hybrid"] = "hybrid"
    plain_text_profile: str | None = None
    initial_scores: dict[str, float] | None = None


class TeacherProfileUpdate(BaseModel):
    ability_scores: dict[str, float] | None = None
    plain_text_profile: str | None = None
    input_mode: Literal["plain_text", "structured", "hybrid"] | None = None
    note: str | None = None


class ExamRecordCreate(BaseModel):
    exam_title: str = Field(..., min_length=1, max_length=200)
    grade_level: int = Field(..., ge=1, le=12)
    topic_name: str | None = None
    overall_score: float = Field(..., ge=0.0, le=10.0)
    ability_scores: dict[str, float] = Field(default_factory=dict)
    taken_at: datetime | None = None


# --- Documents & Questions ---
class DocumentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=240)
    doc_type: Literal["syllabus", "textbook", "lesson_plan", "worksheet", "reference"] = "syllabus"
    grade_level: int = Field(..., ge=1, le=12)
    topic_name: str | None = None
    storage_path: str | None = None
    extracted_text: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class QuestionCreate(BaseModel):
    document_id: UUID | None = None
    grade_level: int = Field(..., ge=1, le=12)
    topic_name: str | None = None
    question_type: Literal["multiple_choice", "short_answer", "essay", "word_problem"] = "essay"
    content: str = Field(..., min_length=1)
    reference_answer: str | None = None
    difficulty_level: int | None = Field(default=5, ge=1, le=10)
    target_dimensions: list[str] = Field(default_factory=list)
    image_object_key: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# --- Simulator Agent ---
class SimulationStreamRequest(BaseModel):
    classroom_id: UUID | None = None
    document_id: UUID | None = None
    student_profile_ids: list[UUID] = Field(..., min_length=1)
    question_id: UUID | None = None
    # Cho phép nhập nhanh câu hỏi trực tiếp trong Simulator Studio
    ad_hoc_question_content: str | None = None
    ad_hoc_question_image_key: str | None = None
    ad_hoc_question_grade_level: int | None = Field(default=None, ge=1, le=12)
    ad_hoc_question_topic: str | None = None
    title: str | None = None
    enable_thinking: bool = True
    temperature: float | None = Field(default=None, ge=0.0, le=1.5)
    max_completion_tokens: int = Field(default=6144, ge=256, le=16384)
    seed: int = 42

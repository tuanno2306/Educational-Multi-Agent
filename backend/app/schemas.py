from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.school_year import current_school_year


# --- Classrooms & Students ---
class ClassroomCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    grade_level: int = Field(..., ge=1, le=12)
    academic_year: str | None = Field(default_factory=current_school_year)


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


# --- Documents ---
DocumentLibrary = Literal["materials", "reference_exams"]


class DocumentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=240)
    doc_type: Literal["syllabus", "textbook", "lesson_plan", "reference"] = "syllabus"
    grade_level: int = Field(..., ge=1, le=12)
    topic_name: str | None = None
    storage_path: str | None = None
    extracted_text: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_pdf(self):
        if not self.storage_path or not self.storage_path.lower().endswith(".pdf"):
            raise ValueError("Học liệu cần có tệp PDF")
        return self



from functools import lru_cache
from pathlib import Path
from typing import Literal
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT_DIR / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    log_level: str = "INFO"
    ability_tree_path: str = "ability_tree.json"

    # Supabase PostgreSQL (Session Pooler)
    supabase_db_url: str = ""

    # Gemini online generation; concurrency is controlled by the agent callers.
    llm_provider: Literal["gemini", "nvidia", "openrouter"] = "gemini"
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    nvidia_api_key: str = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    assessment_model: str = "gemini-3.5-flash-lite"
    # Shared generation budget: at most this many attempts per rolling 70 s.
    gemini_requests_per_window: int = Field(default=15, ge=1, le=15)
    assessment_concurrency: int = Field(default=5, ge=1, le=16)
    generator_concurrency: int = Field(default=5, ge=1, le=16)

    # Chấm bài online chạy nền trong tiến trình backend; chỉ bật ở một tiến trình.
    grading_worker_enabled: bool = True

    # Embeddings may retain a separate provider for an existing vector index.
    embedding_provider: Literal["gemini", "nvidia", "openrouter"] | None = None
    # Online batch embeddings; revision identifies the model/format of an index.
    embedding_model: str = "gemini-embedding-2"
    embedding_revision: str = "gemini-embedding-2/search-result-v1"
    embedding_dimensions: int = 1024
    embedding_batch_size: int = Field(default=40, ge=1, le=40)
    embedding_items_per_minute: int = Field(default=100, ge=1, le=100)
    embedding_timeout_seconds: int = Field(default=120, ge=1, le=600)

    # Qdrant Cloud; collections are separated by purpose.
    qdrant_url: str = ""
    qdrant_api_key: str = ""
    qdrant_materials_collection: str = "learning_materials_gemini"
    qdrant_reference_exams_collection: str = "reference_exams_gemini"
    qdrant_questions_collection: str = "question_dataset_gemini"

    # Supabase Storage
    supabase_url: str = ""
    supabase_secret_key: str = ""
    supabase_storage_bucket: str = "educational-assets"
    local_storage_dir: str = ""

    # Frontend CORS
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Phiên đăng nhập
    session_hours: int = Field(default=168, ge=1, le=720)
    cookie_secure: bool = False

    @property
    def ai_api_key(self) -> str:
        return configured_ai_key(self)

    @property
    def ai_base_url(self) -> str:
        if self.llm_provider == "openrouter":
            return self.openrouter_base_url
        return self.nvidia_base_url if self.llm_provider == "nvidia" else self.gemini_base_url

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


def configured_ai_key(settings) -> str:
    if getattr(settings, "llm_provider", "gemini") == "openrouter":
        return settings.openrouter_api_key
    if getattr(settings, "llm_provider", "gemini") == "nvidia":
        return settings.nvidia_api_key
    return settings.gemini_api_key


@lru_cache
def get_settings() -> Settings:
    return Settings()

from functools import lru_cache
from pathlib import Path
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

    # Gemini text and multimodal generation
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_model: str = "gemini-3.5-flash-lite"

    # NVIDIA embeddings
    nvidia_api_key: str = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"

    # Qdrant Cloud; collections are separated by purpose.
    qdrant_url: str = ""
    qdrant_api_key: str = ""
    qdrant_materials_collection: str = "learning_materials"
    qdrant_reference_exams_collection: str = "reference_exams"
    qdrant_questions_collection: str = "question_dataset"
    nvidia_embedding_model: str = "nvidia/nemotron-3.5-embed-1b"
    nvidia_embedding_dimensions: int = 2048

    # Supabase Storage
    supabase_url: str = ""
    supabase_secret_key: str = ""
    supabase_storage_bucket: str = "educational-assets"

    # Frontend CORS
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()

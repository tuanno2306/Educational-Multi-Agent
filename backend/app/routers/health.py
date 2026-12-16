from fastapi import APIRouter

from app.config import get_settings
from app.db import check_db_health
from app.storage import storage_service

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health_check():
    settings = get_settings()
    db_ok, db_msg = check_db_health()
    storage_ok, storage_msg = storage_service.check_health()
    gemini_ok = bool(settings.gemini_api_key and not settings.gemini_api_key.startswith("your-"))
    nvidia_ok = bool(settings.nvidia_api_key and not settings.nvidia_api_key.startswith(("your-", "nvapi-your-")))

    return {
        "status": "ok" if (db_ok and gemini_ok and nvidia_ok) else "degraded",
        "services": {
            "supabase_db": {"ok": db_ok, "message": db_msg},
            "storage": {"ok": storage_ok, "message": storage_msg},
            "gemini": {
                "ok": gemini_ok,
                "model": settings.gemini_model,
                "base_url": settings.gemini_base_url,
                "message": "GEMINI_API_KEY đã cấu hình" if gemini_ok else "Thiếu GEMINI_API_KEY trong .env",
            },
            "nvidia_nim": {
                "ok": nvidia_ok,
                "model": settings.nvidia_embedding_model,
                "base_url": settings.nvidia_base_url,
                "message": "NVIDIA_API_KEY đã cấu hình" if nvidia_ok else "Thiếu NVIDIA_API_KEY trong .env",
            },
        },
    }

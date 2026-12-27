from fastapi import APIRouter, Depends

from app.auth import require_admin
from app.config import get_settings
from app.db import check_db_health
from app.embeddings import embedding_health
from app.storage import storage_service

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/live")
def liveness():
    return {"status": "alive"}


@router.get("/health", dependencies=[Depends(require_admin)])
def health_check():
    settings = get_settings()
    db_ok, db_msg = check_db_health()
    storage_ok, storage_msg = storage_service.check_health()
    gemini_ok = bool(settings.gemini_api_key and not settings.gemini_api_key.startswith("your-"))
    embedding = embedding_health(settings)

    return {
        "status": "ok" if (db_ok and gemini_ok and embedding["ok"]) else "degraded",
        "services": {
            "supabase_db": {"ok": db_ok, "message": db_msg},
            "storage": {"ok": storage_ok, "message": storage_msg},
            "gemini": {
                "ok": gemini_ok,
                "model": settings.assessment_model,
                "base_url": settings.gemini_base_url,
                "message": "GEMINI_API_KEY đã cấu hình" if gemini_ok else "Thiếu GEMINI_API_KEY trong .env",
            },
            "embeddings": embedding,
        },
    }

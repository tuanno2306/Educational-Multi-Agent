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
    generation_ok = bool(settings.ai_api_key and not settings.ai_api_key.startswith("your-"))
    embedding = embedding_health(settings)

    return {
        "status": "ok" if (db_ok and generation_ok and embedding["ok"]) else "degraded",
        "services": {
            "supabase_db": {"ok": db_ok, "message": db_msg},
            "storage": {"ok": storage_ok, "message": storage_msg},
            "generation": {
                "provider": settings.llm_provider,
                "ok": generation_ok,
                "model": settings.assessment_model,
                "base_url": settings.ai_base_url,
                "message": "API key đã cấu hình" if generation_ok else "Thiếu API key của nhà cung cấp AI trong .env",
            },
            "embeddings": embedding,
        },
    }

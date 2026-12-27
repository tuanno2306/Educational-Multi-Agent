from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import close_pool, init_pool
from app.observability import RequestTimingMiddleware, configure_logging, event, log_step
from app.routers import assessment, auth, classrooms, generator, health, materials, practice_review, vectors


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        with log_step("database.initialize"):
            init_pool()
    except Exception as exc:
        # Cho phép app khởi động để /api/health báo rõ trạng thái DB
        event("database.unavailable", error_type=type(exc).__name__)
    yield
    close_pool()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    event("app.config", provider="gemini", model=settings.assessment_model, assessment_concurrency=settings.assessment_concurrency,
          generator_concurrency=settings.generator_concurrency, embedding_model=settings.embedding_model)
    app = FastAPI(
        title="Educational Multi-Agent API (Assessment demo)",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestTimingMiddleware)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(classrooms.router)
    app.include_router(materials.router)
    app.include_router(assessment.router)
    app.include_router(generator.router)
    app.include_router(practice_review.router)
    app.include_router(vectors.router)
    return app


app = create_app()

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import close_pool, init_pool
from app.routers import assessment, classrooms, generator, health, materials, vectors


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        init_pool()
    except Exception:
        # Cho phép app khởi động để /api/health báo rõ trạng thái DB
        pass
    yield
    close_pool()


def create_app() -> FastAPI:
    settings = get_settings()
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

    app.include_router(health.router)
    app.include_router(classrooms.router)
    app.include_router(materials.router)
    app.include_router(assessment.router)
    app.include_router(generator.router)
    app.include_router(vectors.router)
    return app


app = create_app()

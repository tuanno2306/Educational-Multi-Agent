import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import ability_jobs, ai_usage, grading_worker
from app.auth import require_admin, require_staff, require_student
from app.config import get_settings
from app.db import close_pool, init_pool
from app.observability import RequestTimingMiddleware, configure_logging, event, log_step
from app.routers import admin, assessment, assignments, auth, classrooms, generator, health, history, materials, overview, practice_review, student, vectors


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        with log_step("database.initialize"):
            init_pool()
    except Exception as exc:
        # Cho phép app khởi động để /api/health báo rõ trạng thái DB
        event("database.unavailable", error_type=type(exc).__name__)
    settings = get_settings()
    stop = asyncio.Event()
    workers: list[asyncio.Task] = []
    if settings.grading_worker_enabled and settings.supabase_db_url:
        workers = [
            asyncio.create_task(grading_worker.run_worker(stop), name="grading-worker"),
            asyncio.create_task(ability_jobs.run_worker(stop), name="ability-worker"),
        ]
    yield
    try:
        if workers:
            stop.set()
            _, pending = await asyncio.wait(workers, timeout=5.0)
            for task in pending:
                task.cancel()  # đang xử lý dở: grading_worker trả bài về hàng chờ, ability_jobs dừng gọn
            for task in workers:
                with suppress(asyncio.CancelledError):
                    await task
        await asyncio.to_thread(ai_usage.flush, timeout=5.0)
    finally:
        close_pool()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    event("app.config", provider=settings.llm_provider, model=settings.assessment_model, assessment_concurrency=settings.assessment_concurrency,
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
    app.include_router(classrooms.router, dependencies=[Depends(require_staff)])
    app.include_router(overview.router, dependencies=[Depends(require_staff)])
    app.include_router(materials.router, dependencies=[Depends(require_staff)])
    app.include_router(assessment.router, dependencies=[Depends(require_staff)])
    app.include_router(generator.router, dependencies=[Depends(require_staff)])
    app.include_router(practice_review.router, dependencies=[Depends(require_staff)])
    app.include_router(assignments.router, dependencies=[Depends(require_staff)])
    app.include_router(student.router, dependencies=[Depends(require_student)])
    app.include_router(history.router, dependencies=[Depends(require_staff)])
    app.include_router(admin.router, dependencies=[Depends(require_admin)])
    app.include_router(vectors.router, dependencies=[Depends(require_admin)])
    return app


app = create_app()

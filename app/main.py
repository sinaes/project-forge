import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.api.workflows import artifact_router
from app.api.workflows import router as workflows_router
from app.core.config import get_settings
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import APIKeyMiddleware, RequestContextMiddleware
from app.db.session import dispose_engine
from app.services.worker import WorkflowWorker, stop_worker


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.validate_production()
    settings.ensure_directories()
    configure_logging(settings.log_level)
    worker: WorkflowWorker | None = None
    worker_task: asyncio.Task[None] | None = None
    if settings.worker_enabled:
        worker = WorkflowWorker(settings)
        worker_task = asyncio.create_task(worker.run(), name="forge-workflow-worker")
    application.state.worker_task = worker_task
    try:
        yield
    finally:
        if worker is not None and worker_task is not None:
            await stop_worker(worker, worker_task)
        dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )
    application.add_middleware(APIKeyMiddleware)
    application.add_middleware(RequestContextMiddleware)
    application.include_router(router)
    application.include_router(workflows_router)
    application.include_router(artifact_router)
    register_error_handlers(application)
    return application


app = create_app()

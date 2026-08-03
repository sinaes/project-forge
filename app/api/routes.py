from pathlib import Path

from fastapi import APIRouter, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.errors import ApplicationError
from app.db.session import session_scope

router = APIRouter()


@router.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


def _verify_writable(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    probe = directory / ".write-probe"
    try:
        probe.write_text("ready", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ApplicationError(
            message=f"Required directory is not writable: {directory}",
            status_code=503,
            code="directory_unavailable",
        ) from exc


@router.get("/ready", tags=["system"])
def ready(request: Request) -> dict[str, object]:
    settings = get_settings()
    try:
        with session_scope() as session:
            session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise ApplicationError(
            message="Database is unavailable",
            status_code=503,
            code="database_unavailable",
        ) from exc

    directories = [settings.artifacts_dir]
    if settings.database_url.startswith("sqlite"):
        directories.append(settings.data_dir)
    for directory in directories:
        _verify_writable(directory)

    worker_status = "inline"
    if settings.worker_enabled:
        worker_task = getattr(request.app.state, "worker_task", None)
        if worker_task is None or worker_task.done():
            raise ApplicationError(
                message="Workflow worker is unavailable",
                status_code=503,
                code="worker_unavailable",
            )
        worker_status = "running"

    return {
        "status": "ready",
        "checks": {
            "configuration": "ok",
            "database": "ok",
            "artifact_storage": "ok",
            "worker": worker_status,
        },
    }


@router.get("/api/v1/version", tags=["system"])
def version() -> dict[str, str]:
    settings = get_settings()
    return {
        "application": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_env,
    }

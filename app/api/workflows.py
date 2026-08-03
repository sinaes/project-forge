from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.errors import ApplicationError
from app.db.session import get_db
from app.models.runtime import Artifact, Task, WorkflowRun
from app.schemas.products import ArtifactRead
from app.schemas.workflows import (
    TaskRead,
    WorkflowCreate,
    WorkflowDetail,
    WorkflowRead,
    WorkflowSummary,
)
from app.services.coordinator import (
    Coordinator,
    default_registry,
    run_workflow_by_id,
)

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"])
artifact_router = APIRouter(prefix="/api/v1/artifacts", tags=["artifacts"])
DatabaseSession = Annotated[Session, Depends(get_db)]


@router.post("", response_model=WorkflowRead, status_code=202)
def create_workflow(
    payload: WorkflowCreate,
    background_tasks: BackgroundTasks,
    session: DatabaseSession,
) -> WorkflowRun:
    coordinator = Coordinator(session, default_registry, get_settings())
    workflow = coordinator.create_workflow(
        goal=payload.goal,
        workflow_type=payload.workflow_type,
        metadata=(
            {"max_estimated_cost": payload.max_workflow_cost}
            if payload.max_workflow_cost is not None
            else None
        ),
        input_data={
            **payload.input_data,
            **({"niche": payload.niche} if payload.niche else {}),
            **(
                {"product_direction": payload.product_direction}
                if payload.product_direction
                else {}
            ),
        },
    )
    if not get_settings().worker_enabled:
        background_tasks.add_task(run_workflow_by_id, workflow.id)
    return workflow


@router.get("", response_model=list[WorkflowSummary])
def list_workflows(session: DatabaseSession) -> list[WorkflowSummary]:
    workflows = session.scalars(
        select(WorkflowRun)
        .options(selectinload(WorkflowRun.tasks))
        .order_by(WorkflowRun.created_at.desc())
    ).all()
    return [_workflow_summary(workflow) for workflow in workflows]


@router.get("/{workflow_id}", response_model=WorkflowDetail)
def get_workflow(workflow_id: str, session: DatabaseSession) -> WorkflowRun:
    workflow = session.scalar(
        select(WorkflowRun)
        .where(WorkflowRun.id == workflow_id)
        .options(
            selectinload(WorkflowRun.tasks),
            selectinload(WorkflowRun.agent_runs),
            selectinload(WorkflowRun.artifacts),
        )
    )
    if workflow is None:
        raise ApplicationError(
            message="Workflow not found",
            status_code=404,
            code="workflow_not_found",
        )
    return workflow


@router.post("/{workflow_id}/cancel", response_model=WorkflowRead)
def cancel_workflow(workflow_id: str, session: DatabaseSession) -> WorkflowRun:
    coordinator = Coordinator(session, default_registry, get_settings())
    return coordinator.cancel_workflow(workflow_id)


@router.post("/{workflow_id}/retry", response_model=WorkflowRead, status_code=202)
def retry_workflow(
    workflow_id: str,
    background_tasks: BackgroundTasks,
    session: DatabaseSession,
) -> WorkflowRun:
    coordinator = Coordinator(session, default_registry, get_settings())
    workflow = coordinator.retry_workflow(workflow_id)
    if not get_settings().worker_enabled:
        background_tasks.add_task(run_workflow_by_id, workflow.id)
    return workflow


@router.get("/{workflow_id}/tasks", response_model=list[TaskRead])
def list_tasks(workflow_id: str, session: DatabaseSession) -> list[Task]:
    if session.get(WorkflowRun, workflow_id) is None:
        raise ApplicationError(
            message="Workflow not found",
            status_code=404,
            code="workflow_not_found",
        )
    return list(
        session.scalars(
            select(Task)
            .where(Task.workflow_run_id == workflow_id)
            .order_by(Task.created_at)
        )
    )


@router.get("/{workflow_id}/artifacts", response_model=list[ArtifactRead])
def list_artifacts(workflow_id: str, session: DatabaseSession) -> list[Artifact]:
    if session.get(WorkflowRun, workflow_id) is None:
        raise ApplicationError(
            message="Workflow not found",
            status_code=404,
            code="workflow_not_found",
        )
    return list(
        session.scalars(
            select(Artifact)
            .where(Artifact.workflow_run_id == workflow_id)
            .order_by(Artifact.created_at)
        )
    )


@artifact_router.get("/{artifact_id}/download")
def download_artifact(artifact_id: str, session: DatabaseSession) -> FileResponse:
    artifact = session.get(Artifact, artifact_id)
    if artifact is None:
        raise ApplicationError(
            message="Artifact not found",
            status_code=404,
            code="artifact_not_found",
        )
    root = get_settings().artifacts_dir.resolve()
    path = (root / artifact.relative_path).resolve()
    if root != path and root not in path.parents:
        raise ApplicationError(
            message="Artifact path is invalid",
            status_code=500,
            code="artifact_path_invalid",
        )
    if not path.is_file():
        raise ApplicationError(
            message="Artifact file is unavailable",
            status_code=404,
            code="artifact_file_unavailable",
        )
    return FileResponse(
        path,
        media_type=artifact.mime_type,
        filename=artifact.filename,
    )


def _workflow_summary(workflow: WorkflowRun) -> WorkflowSummary:
    current = next(
        (task for task in workflow.tasks if task.id == workflow.current_task_id),
        None,
    )
    terminal = {"completed", "failed", "cancelled"}
    completed_tasks = sum(task.status in terminal for task in workflow.tasks)
    total_tasks = len(workflow.tasks)
    progress = 1.0 if workflow.status == "completed" else (
        completed_tasks / total_tasks if total_tasks else 0.0
    )
    return WorkflowSummary(
        **WorkflowRead.model_validate(workflow).model_dump(),
        current_agent=current.assigned_agent if current else None,
        current_task_type=current.task_type if current else None,
        completed_tasks=completed_tasks,
        total_tasks=total_tasks,
        progress=progress,
    )

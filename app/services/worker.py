import asyncio
import logging
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import Settings
from app.db.session import SessionLocal
from app.models.runtime import (
    AgentRun,
    AgentRunStatus,
    Task,
    TaskStatus,
    WorkflowRun,
    WorkflowStatus,
    utc_now,
)
from app.services.coordinator import Coordinator, default_registry

logger = logging.getLogger(__name__)


class WorkflowWorker:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.stop_event = asyncio.Event()

    async def run(self) -> None:
        recovered = self.recover_stale_tasks()
        logger.info("Workflow worker started", extra={"recovered_tasks": recovered})
        while not self.stop_event.is_set():
            processed = await self.process_batch()
            if processed:
                continue
            try:
                await asyncio.wait_for(
                    self.stop_event.wait(),
                    timeout=self.settings.worker_poll_seconds,
                )
            except TimeoutError:
                pass
        logger.info("Workflow worker stopped")

    def stop(self) -> None:
        self.stop_event.set()

    async def process_batch(self) -> int:
        with SessionLocal() as session:
            workflow_ids = list(
                session.scalars(
                    select(WorkflowRun.id)
                    .where(
                        WorkflowRun.status.in_(
                            (WorkflowStatus.PENDING, WorkflowStatus.RUNNING)
                        )
                    )
                    .order_by(WorkflowRun.created_at)
                    .limit(self.settings.worker_batch_size)
                )
            )

        for workflow_id in workflow_ids:
            try:
                with SessionLocal() as session:
                    coordinator = Coordinator(
                        session,
                        default_registry,
                        self.settings,
                    )
                    await coordinator.run_workflow(workflow_id)
            except Exception:
                logger.exception(
                    "Workflow worker execution failed",
                    extra={"workflow_id": workflow_id},
                )
        return len(workflow_ids)

    def recover_stale_tasks(self) -> int:
        cutoff = datetime.now(UTC) - timedelta(minutes=self.settings.stale_task_minutes)
        recovered = 0
        with SessionLocal() as session:
            tasks = session.scalars(
                select(Task).where(
                    Task.status == TaskStatus.RUNNING,
                    Task.started_at.is_not(None),
                    Task.started_at < cutoff,
                )
            ).all()
            for task in tasks:
                workflow = session.get(WorkflowRun, task.workflow_run_id)
                if workflow is None or workflow.status != WorkflowStatus.RUNNING:
                    continue
                runs = session.scalars(
                    select(AgentRun).where(
                        AgentRun.task_id == task.id,
                        AgentRun.status == AgentRunStatus.RUNNING,
                    )
                )
                for run in runs:
                    run.status = AgentRunStatus.FAILED
                    run.error_message = "Interrupted by application restart"
                    run.completed_at = utc_now()
                if task.attempt_count < task.max_attempts:
                    task.status = TaskStatus.PENDING
                    task.error_message = "Recovered after application restart"
                else:
                    task.status = TaskStatus.FAILED
                    task.error_message = "Restart recovery exhausted task attempts"
                    task.completed_at = utc_now()
                    workflow.status = WorkflowStatus.FAILED
                    workflow.error_message = task.error_message
                    workflow.failed_at = utc_now()
                    workflow.completed_at = utc_now()
                recovered += 1
            session.commit()
        return recovered


async def stop_worker(worker: WorkflowWorker, task: asyncio.Task[None]) -> None:
    worker.stop()
    try:
        await asyncio.wait_for(task, timeout=worker.settings.graceful_shutdown_seconds)
    except TimeoutError:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

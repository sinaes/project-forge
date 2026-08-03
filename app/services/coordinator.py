import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.agents.opportunity_agents import build_opportunity_agents
from app.agents.product_agents import build_product_agents
from app.agents.registry import AgentRegistry
from app.agents.test_agents import build_default_registry
from app.core.config import Settings, get_settings
from app.core.errors import ApplicationError
from app.core.prompts import PromptLoader
from app.db.session import SessionLocal
from app.llm.openai import OpenAILLMClient
from app.models.runtime import (
    AgentRun,
    AgentRunStatus,
    Artifact,
    Task,
    TaskStatus,
    WorkflowRun,
    WorkflowStatus,
    utc_now,
)
from app.schemas.agents import AgentContext, AgentResult
from app.schemas.products import ArtifactDescriptor

logger = logging.getLogger(__name__)

WORKFLOW_STARTS: dict[str, tuple[str, str]] = {
    "runtime_test": ("echo", "echo"),
    "opportunity_discovery": ("market_research", "market_research"),
    "product_generation": ("product_planner", "product_planning"),
}


class Coordinator:
    def __init__(
        self,
        session: Session,
        registry: AgentRegistry,
        settings: Settings,
    ) -> None:
        self.session = session
        self.registry = registry
        self.settings = settings

    def create_workflow(
        self,
        *,
        goal: str,
        workflow_type: str,
        metadata: dict[str, Any] | None = None,
        input_data: dict[str, Any] | None = None,
    ) -> WorkflowRun:
        try:
            initial_agent, initial_task_type = WORKFLOW_STARTS[workflow_type]
        except KeyError as exc:
            raise ApplicationError(
                message=f"Unsupported workflow type: {workflow_type}",
                status_code=422,
                code="workflow_type_not_supported",
            ) from exc

        self._enforce_creation_limits()
        self.registry.get(initial_agent)
        workflow = WorkflowRun(
            goal=goal,
            workflow_type=workflow_type,
            metadata_json=metadata or {},
        )
        initial_task = Task(
            workflow_run=workflow,
            assigned_agent=initial_agent,
            task_type=initial_task_type,
            input_json={**(input_data or {}), "goal": goal},
            max_attempts=self.settings.max_agent_attempts,
        )
        self.session.add_all((workflow, initial_task))
        self.session.flush()
        workflow.current_task_id = initial_task.id
        self.session.commit()
        self.session.refresh(workflow)
        return workflow

    async def run_workflow(self, workflow_id: str) -> WorkflowRun:
        workflow = self._get_workflow(workflow_id)
        if workflow.status in {
            WorkflowStatus.COMPLETED,
            WorkflowStatus.FAILED,
            WorkflowStatus.CANCELLED,
        }:
            return workflow

        if workflow.status == WorkflowStatus.PENDING:
            workflow.status = WorkflowStatus.RUNNING
            workflow.started_at = utc_now()
            self.session.commit()

        while workflow.status == WorkflowStatus.RUNNING:
            self.session.refresh(workflow)
            if not self._within_runtime_limit(workflow):
                self._fail_workflow(workflow, "Maximum workflow runtime exceeded")
                break
            if workflow.estimated_cost >= self._workflow_cost_limit(workflow):
                self._fail_workflow(workflow, "Maximum estimated workflow cost reached")
                break
            if (
                self._workflow_tokens(workflow.id)
                >= self.settings.max_tokens_per_workflow
            ):
                self._fail_workflow(workflow, "Maximum workflow token limit reached")
                break
            if self._daily_estimated_cost() >= self.settings.max_daily_estimated_cost:
                self._fail_workflow(workflow, "Maximum daily estimated cost reached")
                break
            if workflow.current_task_id is None:
                self._fail_workflow(workflow, "Workflow has no current task")
                break

            task = self.session.get(Task, workflow.current_task_id)
            if task is None:
                self._fail_workflow(workflow, "Current task does not exist")
                break
            if task.status == TaskStatus.RUNNING:
                logger.info(
                    "Skipped duplicate task execution",
                    extra={"workflow_id": workflow.id, "task_id": task.id},
                )
                break
            if task.status != TaskStatus.PENDING:
                self._fail_workflow(
                    workflow, f"Current task has invalid status: {task.status}"
                )
                break

            claimed = cast(
                CursorResult[Any],
                self.session.execute(
                    update(Task)
                    .where(Task.id == task.id, Task.status == TaskStatus.PENDING)
                    .values(
                        status=TaskStatus.RUNNING,
                        attempt_count=Task.attempt_count + 1,
                        started_at=task.started_at or utc_now(),
                    )
                ),
            ).rowcount
            self.session.commit()
            if claimed != 1:
                break

            self.session.refresh(task)
            await self._execute_task(workflow, task)

        self.session.refresh(workflow)
        return workflow

    def cancel_workflow(self, workflow_id: str) -> WorkflowRun:
        workflow = self._get_workflow(workflow_id)
        if workflow.status in {
            WorkflowStatus.COMPLETED,
            WorkflowStatus.FAILED,
            WorkflowStatus.CANCELLED,
        }:
            raise ApplicationError(
                message=f"Cannot cancel a {workflow.status} workflow",
                status_code=409,
                code="workflow_not_cancellable",
            )
        workflow.status = WorkflowStatus.CANCELLED
        workflow.completed_at = utc_now()
        self.session.execute(
            update(Task)
            .where(
                Task.workflow_run_id == workflow.id,
                Task.status == TaskStatus.PENDING,
            )
            .values(status=TaskStatus.CANCELLED, completed_at=utc_now())
        )
        self.session.commit()
        self.session.refresh(workflow)
        return workflow

    def retry_workflow(self, workflow_id: str) -> WorkflowRun:
        workflow = self._get_workflow(workflow_id)
        if workflow.status != WorkflowStatus.FAILED:
            raise ApplicationError(
                message=f"Cannot retry a {workflow.status} workflow",
                status_code=409,
                code="workflow_not_retryable",
            )
        if workflow.current_task_id is None:
            raise ApplicationError(
                message="Failed workflow has no current task",
                status_code=409,
                code="workflow_retry_task_missing",
            )
        task = self.session.get(Task, workflow.current_task_id)
        if task is None or task.status != TaskStatus.FAILED:
            raise ApplicationError(
                message="Failed workflow task is unavailable",
                status_code=409,
                code="workflow_retry_task_missing",
            )
        task.status = TaskStatus.PENDING
        task.attempt_count = 0
        task.error_message = None
        task.started_at = None
        task.completed_at = None
        workflow.status = WorkflowStatus.PENDING
        workflow.error_message = None
        workflow.failed_at = None
        workflow.completed_at = None
        workflow.started_at = None
        self.session.commit()
        self.session.refresh(workflow)
        return workflow

    async def _execute_task(self, workflow: WorkflowRun, task: Task) -> None:
        try:
            agent = self.registry.get(task.assigned_agent)
        except ApplicationError as exc:
            self._record_task_failure(workflow, task, exc.message, retryable=False)
            return

        agent_run = AgentRun(
            workflow_run_id=workflow.id,
            task_id=task.id,
            agent_name=agent.name,
            model=agent.model,
            prompt_version=agent.prompt_version,
            input_json=task.input_json,
        )
        self.session.add(agent_run)
        self.session.commit()
        started = time.perf_counter()

        context = AgentContext(
            workflow_id=workflow.id,
            task_id=task.id,
            goal=workflow.goal,
            task_type=task.task_type,
            input_data=task.input_json,
            attempt=task.attempt_count,
            workflow_created_at=workflow.created_at,
        )
        try:
            raw_result = await agent.execute(context)
            result = AgentResult.model_validate(raw_result)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            self._finish_agent_run(
                agent_run,
                status=AgentRunStatus.FAILED,
                duration_ms=self._duration_ms(started),
                error_message=message,
            )
            self._record_task_failure(workflow, task, message, retryable=True)
            return

        self._finish_agent_run(
            agent_run,
            status=(
                AgentRunStatus.COMPLETED
                if result.status == "completed"
                else AgentRunStatus.FAILED
            ),
            duration_ms=self._duration_ms(started),
            output=result.model_dump(mode="json"),
            error_message=None if result.status == "completed" else result.summary,
            result=result,
        )
        self.session.refresh(workflow)
        if workflow.status == WorkflowStatus.CANCELLED:
            task.status = TaskStatus.CANCELLED
            task.completed_at = utc_now()
            self.session.commit()
            return
        workflow.estimated_cost += result.estimated_cost

        if self._workflow_tokens(workflow.id) > self.settings.max_tokens_per_workflow:
            self._fail_task_and_workflow(
                workflow,
                task,
                "Maximum workflow token limit exceeded",
            )
            return
        if self._daily_estimated_cost() > self.settings.max_daily_estimated_cost:
            self._fail_task_and_workflow(
                workflow,
                task,
                "Maximum daily estimated cost exceeded",
            )
            return

        if result.status == "failed":
            task.output_json = result.structured_output
            self._record_task_failure(
                workflow,
                task,
                result.summary,
                retryable=result.retry_requested,
            )
            return

        task.status = TaskStatus.COMPLETED
        task.output_json = result.structured_output
        task.error_message = None
        task.completed_at = utc_now()

        if workflow.estimated_cost > self._workflow_cost_limit(workflow):
            self._fail_workflow(workflow, "Maximum estimated workflow cost exceeded")
            self.session.commit()
            return

        artifacts = result.structured_output.get("artifacts")
        descriptors: list[ArtifactDescriptor] = []
        if isinstance(artifacts, list):
            descriptors = [
                ArtifactDescriptor.model_validate(item) for item in artifacts
            ]
            try:
                self._record_artifacts(workflow, task, descriptors)
            except ApplicationError as exc:
                self._remove_artifact_files(descriptors)
                self._fail_task_and_workflow(workflow, task, exc.message)
                return

        if result.completion_requested:
            if isinstance(artifacts, dict):
                workflow.metadata_json = {
                    **workflow.metadata_json,
                    "artifacts": artifacts,
                }
            elif descriptors:
                workflow.metadata_json = {
                    **workflow.metadata_json,
                    "artifacts": [
                        descriptor.model_dump(mode="json") for descriptor in descriptors
                    ],
                }
            approved_version = result.structured_output.get("approved_version")
            if isinstance(approved_version, int):
                self._mark_product_version_approved(workflow, approved_version)
                workflow.metadata_json = {
                    **workflow.metadata_json,
                    "approved_version": approved_version,
                    "quality_review": result.structured_output.get("quality_review"),
                    "quality_gate": result.structured_output.get("quality_gate"),
                    "review_history": result.structured_output.get(
                        "review_history", []
                    ),
                }
            workflow.status = WorkflowStatus.COMPLETED
            workflow.current_task_id = None
            workflow.completed_at = utc_now()
            self.session.commit()
            return

        task_count = self.session.scalar(
            select(func.count(Task.id)).where(Task.workflow_run_id == workflow.id)
        )
        if task_count is None or task_count >= self.settings.max_tasks_per_workflow:
            self._fail_workflow(workflow, "Maximum task count reached")
            self.session.commit()
            return

        assert result.next_agent is not None
        assert result.next_task_type is not None
        try:
            self.registry.get(result.next_agent)
        except ApplicationError as exc:
            self._fail_workflow(workflow, exc.message)
            self.session.commit()
            return

        next_task = Task(
            workflow_run_id=workflow.id,
            parent_task_id=task.id,
            assigned_agent=result.next_agent,
            task_type=result.next_task_type,
            input_json=result.structured_output,
            max_attempts=self.settings.max_agent_attempts,
        )
        self.session.add(next_task)
        self.session.flush()
        workflow.current_task_id = next_task.id
        self.session.commit()

    def _record_task_failure(
        self,
        workflow: WorkflowRun,
        task: Task,
        message: str,
        *,
        retryable: bool,
    ) -> None:
        task.error_message = message
        if retryable and task.attempt_count < task.max_attempts:
            task.status = TaskStatus.PENDING
            self.session.commit()
            return

        task.status = TaskStatus.FAILED
        task.completed_at = utc_now()
        self._fail_workflow(workflow, message)
        self.session.commit()

    def _finish_agent_run(
        self,
        agent_run: AgentRun,
        *,
        status: AgentRunStatus,
        duration_ms: int,
        output: dict[str, Any] | None = None,
        error_message: str | None = None,
        result: AgentResult | None = None,
    ) -> None:
        agent_run.status = status
        agent_run.duration_ms = duration_ms
        agent_run.output_json = output
        agent_run.error_message = error_message
        agent_run.completed_at = utc_now()
        if result is not None:
            agent_run.token_input = result.token_input
            agent_run.token_output = result.token_output
            agent_run.estimated_cost = result.estimated_cost
        self.session.commit()

    def _fail_workflow(self, workflow: WorkflowRun, message: str) -> None:
        workflow.status = WorkflowStatus.FAILED
        workflow.error_message = message
        workflow.failed_at = utc_now()
        workflow.completed_at = utc_now()
        self.session.commit()

    def _fail_task_and_workflow(
        self,
        workflow: WorkflowRun,
        task: Task,
        message: str,
    ) -> None:
        task.status = TaskStatus.FAILED
        task.error_message = message
        task.completed_at = utc_now()
        self._fail_workflow(workflow, message)

    def _record_artifacts(
        self,
        workflow: WorkflowRun,
        task: Task,
        descriptors: list[ArtifactDescriptor],
    ) -> None:
        existing_size = self.session.scalar(
            select(func.coalesce(func.sum(Artifact.size_bytes), 0)).where(
                Artifact.workflow_run_id == workflow.id
            )
        )
        added_size = sum(descriptor.size_bytes for descriptor in descriptors)
        if int(existing_size or 0) + added_size > (
            self.settings.max_artifact_storage_bytes_per_workflow
        ):
            raise ApplicationError(
                message="Maximum artifact storage per workflow exceeded",
                status_code=422,
                code="artifact_storage_limit_exceeded",
            )
        self.session.add_all(
            [
                Artifact(
                    workflow_run_id=workflow.id,
                    task_id=task.id,
                    **descriptor.model_dump(),
                )
                for descriptor in descriptors
            ]
        )
        self.session.flush()

    def _remove_artifact_files(
        self, descriptors: list[ArtifactDescriptor]
    ) -> None:
        root = self.settings.artifacts_dir.resolve()
        for descriptor in descriptors:
            path = (root / descriptor.relative_path).resolve()
            if root in path.parents and path.is_file():
                path.unlink()

    def _mark_product_version_approved(
        self, workflow: WorkflowRun, version: int
    ) -> None:
        artifacts = self.session.scalars(
            select(Artifact).where(
                Artifact.workflow_run_id == workflow.id,
                Artifact.version == version,
            )
        )
        for artifact in artifacts:
            artifact.metadata_json = {
                **artifact.metadata_json,
                "approved": True,
                "approved_version": version,
            }

    def _get_workflow(self, workflow_id: str) -> WorkflowRun:
        workflow = self.session.get(WorkflowRun, workflow_id)
        if workflow is None:
            raise ApplicationError(
                message="Workflow not found",
                status_code=404,
                code="workflow_not_found",
            )
        return workflow

    def _within_runtime_limit(self, workflow: WorkflowRun) -> bool:
        if workflow.started_at is None:
            return True
        started_at = workflow.started_at
        if started_at.tzinfo is None:
            now = datetime.now(UTC).replace(tzinfo=None)
        else:
            now = datetime.now(UTC)
        return now - started_at <= timedelta(
            minutes=self.settings.max_workflow_runtime_minutes
        )

    def _workflow_cost_limit(self, workflow: WorkflowRun) -> float:
        configured = workflow.metadata_json.get("max_estimated_cost")
        if isinstance(configured, int | float) and configured >= 0:
            return float(configured)
        return self.settings.max_estimated_cost_per_workflow

    def _enforce_creation_limits(self) -> None:
        active = self.session.scalar(
            select(func.count(WorkflowRun.id)).where(
                WorkflowRun.status.in_(
                    (WorkflowStatus.PENDING, WorkflowStatus.RUNNING)
                )
            )
        )
        if int(active or 0) >= self.settings.max_active_workflows:
            raise ApplicationError(
                message="Maximum active workflow count reached",
                status_code=429,
                code="active_workflow_limit_reached",
            )
        if self._daily_estimated_cost() >= self.settings.max_daily_estimated_cost:
            raise ApplicationError(
                message="Maximum daily estimated cost reached",
                status_code=429,
                code="daily_cost_limit_reached",
            )

    def _daily_estimated_cost(self) -> float:
        start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        total = self.session.scalar(
            select(func.coalesce(func.sum(AgentRun.estimated_cost), 0.0)).where(
                AgentRun.created_at >= start
            )
        )
        return float(total or 0.0)

    def _workflow_tokens(self, workflow_id: str) -> int:
        total = self.session.scalar(
            select(
                func.coalesce(
                    func.sum(AgentRun.token_input + AgentRun.token_output),
                    0,
                )
            ).where(AgentRun.workflow_run_id == workflow_id)
        )
        return int(total or 0)

    @staticmethod
    def _duration_ms(started: float) -> int:
        return max(0, round((time.perf_counter() - started) * 1000))


def build_application_registry(settings: Settings) -> AgentRegistry:
    registry = build_default_registry()
    llm = OpenAILLMClient(
        settings.openai_api_key,
        reasoning_effort=settings.openai_reasoning_effort,
    )
    for agent in build_opportunity_agents(
        llm=llm,
        model=settings.openai_model,
        prompts=PromptLoader(),
        artifacts_root=settings.artifacts_dir,
        max_revisions=settings.max_opportunity_revisions,
    ):
        registry.register(agent)
    for agent in build_product_agents(
        llm=llm,
        model=settings.openai_model,
        prompts=PromptLoader(),
        artifacts_root=settings.artifacts_dir,
        minimum_overall_score=settings.minimum_product_quality_score,
        max_revisions=settings.max_product_revisions,
        max_file_size_bytes=settings.max_product_file_size_bytes,
    ):
        registry.register(agent)
    return registry


default_registry = build_application_registry(get_settings())


async def run_workflow_by_id(workflow_id: str) -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(session, default_registry, get_settings())
        await coordinator.run_workflow(workflow_id)

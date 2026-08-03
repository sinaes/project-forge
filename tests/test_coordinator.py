import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.agents.base import Agent
from app.agents.registry import AgentRegistry
from app.core.config import Settings
from app.db.session import SessionLocal
from app.models.runtime import AgentRun, Task, TaskStatus, WorkflowRun
from app.schemas.agents import AgentContext, AgentResult
from app.services.coordinator import Coordinator


class CompleteAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="completed",
            summary="Done",
            structured_output={"attempt": context.attempt},
            completion_requested=True,
        )


class RetryOnceAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        if context.attempt == 1:
            raise TimeoutError("temporary")
        return AgentResult(
            status="completed",
            summary="Recovered",
            completion_requested=True,
        )


class AlwaysFailAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        raise TimeoutError(f"failure {context.attempt}")


class DeclaredFailureAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="failed",
            summary=f"Rejected attempt {context.attempt}",
        )


class InvalidOutputAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> Any:
        return {"status": "completed", "summary": f"Bad {context.attempt}"}


class LoopAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="completed",
            summary="Loop",
            structured_output={"iteration": context.input_data.get("iteration", 0) + 1},
            next_agent="echo",
            next_task_type="loop",
        )


class CostlyAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="completed",
            summary=f"Spent budget on {context.task_id}",
            completion_requested=True,
            estimated_cost=1.0,
        )


def _registry(agent: Agent) -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(agent)
    return registry


def _settings(**updates: object) -> Settings:
    return Settings(_env_file=None).model_copy(update=updates)


def test_workflow_creation_and_persistence() -> None:
    with SessionLocal() as session:
        workflow = Coordinator(
            session, _registry(CompleteAgent()), _settings()
        ).create_workflow(goal="Persist this", workflow_type="runtime_test")
        workflow_id = workflow.id
        assert workflow.status == "pending"
        assert len(workflow.tasks) == 1
        assert workflow.tasks[0].assigned_agent == "echo"

    with SessionLocal() as session:
        persisted = session.get(WorkflowRun, workflow_id)
        assert persisted is not None
        assert persisted.goal == "Persist this"


def test_successful_agent_execution() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(CompleteAgent()), _settings())
        workflow = coordinator.create_workflow(
            goal="Complete", workflow_type="runtime_test"
        )

        completed = asyncio.run(coordinator.run_workflow(workflow.id))

        assert completed.status == "completed"
        assert completed.current_task_id is None
        task = session.scalar(select(Task).where(Task.workflow_run_id == completed.id))
        assert task is not None
        assert task.output_json == {"attempt": 1}
        assert session.scalar(select(func.count(AgentRun.id))) == 1


def test_retry_then_success() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(RetryOnceAgent()), _settings())
        workflow = coordinator.create_workflow(
            goal="Retry", workflow_type="runtime_test"
        )

        completed = asyncio.run(coordinator.run_workflow(workflow.id))

        task = session.scalar(select(Task).where(Task.workflow_run_id == workflow.id))
        assert completed.status == "completed"
        assert task is not None
        assert task.attempt_count == 2
        assert session.scalar(select(func.count(AgentRun.id))) == 2


def test_retry_exhaustion_fails_workflow() -> None:
    with SessionLocal() as session:
        settings = _settings(max_agent_attempts=2)
        coordinator = Coordinator(session, _registry(AlwaysFailAgent()), settings)
        workflow = coordinator.create_workflow(
            goal="Exhaust retries", workflow_type="runtime_test"
        )

        failed = asyncio.run(coordinator.run_workflow(workflow.id))

        task = session.scalar(select(Task).where(Task.workflow_run_id == workflow.id))
        assert failed.status == "failed"
        assert task is not None
        assert task.status == "failed"
        assert task.attempt_count == 2
        assert session.scalar(select(func.count(AgentRun.id))) == 2


def test_declared_unrecoverable_failure_does_not_retry() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(
            session, _registry(DeclaredFailureAgent()), _settings()
        )
        workflow = coordinator.create_workflow(
            goal="Reject", workflow_type="runtime_test"
        )

        failed = asyncio.run(coordinator.run_workflow(workflow.id))

        assert failed.status == "failed"
        assert "Rejected attempt 1" in (failed.error_message or "")
        assert session.scalar(select(func.count(AgentRun.id))) == 1


def test_invalid_agent_output_exhausts_retries() -> None:
    with SessionLocal() as session:
        settings = _settings(max_agent_attempts=2)
        coordinator = Coordinator(session, _registry(InvalidOutputAgent()), settings)
        workflow = coordinator.create_workflow(
            goal="Invalid", workflow_type="runtime_test"
        )

        failed = asyncio.run(coordinator.run_workflow(workflow.id))

        assert failed.status == "failed"
        assert "ValidationError" in (failed.error_message or "")
        assert session.scalar(select(func.count(AgentRun.id))) == 2


def test_maximum_task_limit_prevents_loop() -> None:
    with SessionLocal() as session:
        settings = _settings(max_tasks_per_workflow=2)
        coordinator = Coordinator(session, _registry(LoopAgent()), settings)
        workflow = coordinator.create_workflow(
            goal="Loop forever", workflow_type="runtime_test"
        )

        failed = asyncio.run(coordinator.run_workflow(workflow.id))

        assert failed.status == "failed"
        assert failed.error_message == "Maximum task count reached"
        assert (
            session.scalar(
                select(func.count(Task.id)).where(Task.workflow_run_id == workflow.id)
            )
            == 2
        )


def test_running_task_is_not_executed_twice() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(CompleteAgent()), _settings())
        workflow = coordinator.create_workflow(
            goal="Duplicate", workflow_type="runtime_test"
        )
        task = workflow.tasks[0]
        workflow.status = "running"
        task.status = TaskStatus.RUNNING
        session.commit()

        unchanged = asyncio.run(coordinator.run_workflow(workflow.id))

        assert unchanged.status == "running"
        assert session.scalar(select(func.count(AgentRun.id))) == 0


def test_estimated_cost_limit_fails_workflow() -> None:
    with SessionLocal() as session:
        settings = _settings(max_estimated_cost_per_workflow=0.5)
        coordinator = Coordinator(session, _registry(CostlyAgent()), settings)
        workflow = coordinator.create_workflow(
            goal="Spend too much", workflow_type="runtime_test"
        )

        failed = asyncio.run(coordinator.run_workflow(workflow.id))

        assert failed.status == "failed"
        assert failed.estimated_cost == 1.0
        assert failed.error_message == "Maximum estimated workflow cost exceeded"


def test_runtime_limit_fails_before_agent_execution() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(CompleteAgent()), _settings())
        workflow = coordinator.create_workflow(
            goal="Too old", workflow_type="runtime_test"
        )
        workflow.status = "running"
        workflow.started_at = datetime.now(UTC) - timedelta(minutes=31)
        session.commit()

        failed = asyncio.run(coordinator.run_workflow(workflow.id))

        assert failed.status == "failed"
        assert failed.error_message == "Maximum workflow runtime exceeded"
        assert session.scalar(select(func.count(AgentRun.id))) == 0

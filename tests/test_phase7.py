import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agents.base import Agent
from app.agents.registry import AgentRegistry
from app.core.config import Settings, get_settings
from app.core.errors import ApplicationError
from app.db.session import SessionLocal
from app.models.runtime import AgentRun, Task, WorkflowRun
from app.schemas.agents import AgentContext, AgentResult
from app.schemas.products import ArtifactDescriptor
from app.services.coordinator import Coordinator
from app.services.worker import WorkflowWorker
from app.ui.client import ForgeAPIClient


class CostAndTokenAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="completed",
            summary="Usage recorded",
            completion_requested=True,
            estimated_cost=1.0,
            token_input=80,
            token_output=30,
        )


class OversizedArtifactAgent(Agent):
    name = "echo"

    def __init__(self, root: Path) -> None:
        self.root = root

    async def execute(self, context: AgentContext) -> AgentResult:
        relative_path = f"{context.workflow_id}/oversized.bin"
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"0123456789")
        descriptor = ArtifactDescriptor(
            artifact_type="test",
            filename="oversized.bin",
            relative_path=relative_path,
            mime_type="application/octet-stream",
            size_bytes=10,
            checksum="0" * 64,
            version=1,
        )
        return AgentResult(
            status="completed",
            summary="Generated",
            completion_requested=True,
            structured_output={"artifacts": [descriptor.model_dump(mode="json")]},
        )


def _registry(agent: Agent) -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(agent)
    return registry


def _settings(**updates: object) -> Settings:
    return Settings(_env_file=None).model_copy(update=updates)


def test_production_configuration_requires_safe_services(tmp_path: Path) -> None:
    unsafe = _settings(app_env="production")
    with pytest.raises(ValueError, match="PostgreSQL"):
        unsafe.validate_production()

    safe = _settings(
        app_env="production",
        database_url="postgresql://forge:secret@db/project_forge",
        forge_api_key="secret",
        artifacts_dir=tmp_path.resolve(),
        worker_enabled=True,
    )
    safe.validate_production()
    assert safe.sqlalchemy_database_url.startswith("postgresql+psycopg://")


def test_active_workflow_limit_rejects_excess_work() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            _registry(CostAndTokenAgent()),
            _settings(max_active_workflows=1),
        )
        coordinator.create_workflow(goal="First", workflow_type="runtime_test")

        with pytest.raises(ApplicationError, match="Maximum active") as error:
            coordinator.create_workflow(goal="Second", workflow_type="runtime_test")

        assert error.value.status_code == 429
        assert error.value.code == "active_workflow_limit_reached"


def test_daily_cost_and_workflow_token_limits_are_enforced() -> None:
    with SessionLocal() as session:
        token_coordinator = Coordinator(
            session,
            _registry(CostAndTokenAgent()),
            _settings(max_tokens_per_workflow=100, max_daily_estimated_cost=10),
        )
        token_workflow = token_coordinator.create_workflow(
            goal="Token ceiling",
            workflow_type="runtime_test",
        )
        token_result = asyncio.run(token_coordinator.run_workflow(token_workflow.id))
        assert token_result.status == "failed"
        assert token_result.error_message == "Maximum workflow token limit exceeded"

        daily_coordinator = Coordinator(
            session,
            _registry(CostAndTokenAgent()),
            _settings(max_daily_estimated_cost=0.5),
        )
        with pytest.raises(ApplicationError, match="Maximum daily") as error:
            daily_coordinator.create_workflow(
                goal="Daily ceiling",
                workflow_type="runtime_test",
            )
        assert error.value.code == "daily_cost_limit_reached"


def test_artifact_limit_removes_rejected_generated_file(tmp_path: Path) -> None:
    settings = _settings(
        artifacts_dir=tmp_path,
        max_artifact_storage_bytes_per_workflow=5,
    )
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            _registry(OversizedArtifactAgent(tmp_path)),
            settings,
        )
        workflow = coordinator.create_workflow(
            goal="Storage ceiling",
            workflow_type="runtime_test",
        )
        result = asyncio.run(coordinator.run_workflow(workflow.id))

        assert result.status == "failed"
        assert result.error_message == "Maximum artifact storage per workflow exceeded"
        assert not (tmp_path / workflow.id / "oversized.bin").exists()


def test_worker_recovers_stale_task_and_preserves_attempt_history() -> None:
    settings = _settings(stale_task_minutes=1, max_agent_attempts=2)
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            _registry(CostAndTokenAgent()),
            settings,
        )
        workflow = coordinator.create_workflow(
            goal="Recover after restart",
            workflow_type="runtime_test",
        )
        task = workflow.tasks[0]
        workflow.status = "running"
        workflow.started_at = datetime.now(UTC) - timedelta(minutes=5)
        task.status = "running"
        task.attempt_count = 1
        task.started_at = datetime.now(UTC) - timedelta(minutes=5)
        interrupted_run = AgentRun(
            workflow_run_id=workflow.id,
            task_id=task.id,
            agent_name="echo",
            status="running",
        )
        session.add(interrupted_run)
        session.commit()
        workflow_id = workflow.id

    recovered = WorkflowWorker(settings).recover_stale_tasks()
    assert recovered == 1
    with SessionLocal() as session:
        workflow = session.get(WorkflowRun, workflow_id)
        task = session.scalar(select(Task).where(Task.workflow_run_id == workflow_id))
        run = session.scalar(
            select(AgentRun).where(AgentRun.workflow_run_id == workflow_id)
        )
        assert workflow is not None and workflow.status == "running"
        assert task is not None and task.status == "pending"
        assert task.attempt_count == 1
        assert run is not None and run.status == "failed"
        assert run.error_message == "Interrupted by application restart"


def test_worker_processes_queued_workflow() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            _registry(CostAndTokenAgent()),
            _settings(),
        )
        workflow = coordinator.create_workflow(
            goal="Queued work",
            workflow_type="runtime_test",
        )
        workflow_id = workflow.id

    worker = WorkflowWorker(_settings(worker_batch_size=1))
    assert asyncio.run(worker.process_batch()) == 1
    with SessionLocal() as session:
        workflow = session.get(WorkflowRun, workflow_id)
        assert workflow is not None and workflow.status == "completed"


def test_api_key_protects_api_routes(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FORGE_API_KEY", "production-secret")
    get_settings.cache_clear()
    try:
        rejected = client.get("/api/v1/version")
        accepted = client.get(
            "/api/v1/version",
            headers={"X-Forge-API-Key": "production-secret"},
        )
        health = client.get("/health")
    finally:
        get_settings.cache_clear()

    assert rejected.status_code == 401
    assert accepted.status_code == 200
    assert health.status_code == 200


def test_ui_client_sends_api_key() -> None:
    observed_key = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal observed_key
        observed_key = request.headers.get("X-Forge-API-Key", "")
        return httpx.Response(200, json={"status": "ok"})

    api = ForgeAPIClient(
        "forge.internal:8000",
        api_key="shared-secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert api.health() == {"status": "ok"}
    assert api.base_url == "http://forge.internal:8000"
    assert observed_key == "shared-secret"


def test_daily_usage_is_persisted() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            _registry(CostAndTokenAgent()),
            _settings(max_daily_estimated_cost=10),
        )
        workflow = coordinator.create_workflow(
            goal="Usage persistence",
            workflow_type="runtime_test",
        )
        asyncio.run(coordinator.run_workflow(workflow.id))
        assert session.scalar(select(func.sum(AgentRun.estimated_cost))) == 1.0

import asyncio
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agents.base import Agent
from app.agents.registry import AgentRegistry
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.db.session import SessionLocal
from app.models.runtime import AgentRun, Task
from app.schemas.agents import AgentContext, AgentResult
from app.services.coordinator import Coordinator
from app.ui.client import BackendUnavailable, ForgeAPIClient, ForgeAPIError
from app.ui.render import render_app
from app.ui.view_models import (
    agent_rows,
    artifact_rows,
    current_task,
    progress_fraction,
    run_rows,
    timeline_rows,
)


class AlwaysFailAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        raise TimeoutError(f"failure {context.attempt}")


class CompleteAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="completed",
            summary="Recovered",
            completion_requested=True,
        )


class CostlyAgent(Agent):
    name = "echo"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="completed",
            summary="Cost recorded",
            completion_requested=True,
            estimated_cost=1.0,
        )


def _registry(agent: Agent) -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(agent)
    return registry


def _settings(**updates: object) -> Settings:
    return Settings(_env_file=None).model_copy(update=updates)


def test_retry_failed_workflow_preserves_history_and_completes() -> None:
    with SessionLocal() as session:
        failing = Coordinator(
            session,
            _registry(AlwaysFailAgent()),
            _settings(max_agent_attempts=1),
        )
        workflow = failing.create_workflow(
            goal="Recover this workflow",
            workflow_type="runtime_test",
        )
        failed = asyncio.run(failing.run_workflow(workflow.id))
        assert failed.status == "failed"

        recovering = Coordinator(
            session,
            _registry(CompleteAgent()),
            _settings(max_agent_attempts=1),
        )
        reset = recovering.retry_workflow(workflow.id)
        assert reset.status == "pending"
        completed = asyncio.run(recovering.run_workflow(workflow.id))

        task = session.scalar(select(Task).where(Task.workflow_run_id == workflow.id))
        assert completed.status == "completed"
        assert task is not None and task.attempt_count == 1
        assert session.scalar(select(func.count(AgentRun.id))) == 2


def test_retry_rejects_nonfailed_workflow() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(CompleteAgent()), _settings())
        workflow = coordinator.create_workflow(
            goal="Not failed",
            workflow_type="runtime_test",
        )
        with pytest.raises(ApplicationError, match="Cannot retry"):
            coordinator.retry_workflow(workflow.id)


def test_per_workflow_cost_limit_overrides_global_limit() -> None:
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            _registry(CostlyAgent()),
            _settings(max_estimated_cost_per_workflow=10),
        )
        workflow = coordinator.create_workflow(
            goal="Use the run budget",
            workflow_type="runtime_test",
            metadata={"max_estimated_cost": 0.5},
        )

        failed = asyncio.run(coordinator.run_workflow(workflow.id))

        assert failed.status == "failed"
        assert failed.estimated_cost == 1.0
        assert failed.error_message == "Maximum estimated workflow cost exceeded"


def test_create_inputs_and_run_summary_are_visible(client: TestClient) -> None:
    response = client.post(
        "/api/v1/workflows",
        json={
            "goal": "Research a focused market",
            "workflow_type": "runtime_test",
            "niche": "independent designers",
            "product_direction": "project templates",
            "max_workflow_cost": 2.5,
        },
    )
    assert response.status_code == 202
    workflow_id = response.json()["id"]

    detail = client.get(f"/api/v1/workflows/{workflow_id}").json()
    first_input = detail["tasks"][0]["input_json"]
    assert first_input["niche"] == "independent designers"
    assert first_input["product_direction"] == "project templates"
    assert detail["metadata_json"]["max_estimated_cost"] == 2.5

    summary = client.get("/api/v1/workflows").json()[0]
    assert summary["id"] == workflow_id
    assert summary["completed_tasks"] == summary["total_tasks"] == 3
    assert summary["progress"] == 1.0
    assert summary["current_agent"] is None


def test_api_client_supports_control_and_download_calls() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/download"):
            return httpx.Response(
                200,
                content=b"file contents",
                headers={
                    "content-type": "text/plain",
                    "content-disposition": 'attachment; filename="result.txt"',
                },
            )
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path.endswith("/artifacts"):
            return httpx.Response(200, json=[{"id": "artifact-1"}])
        return httpx.Response(200, json={"id": "workflow-1", "status": "pending"})

    api = ForgeAPIClient(
        "http://forge.test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    created = api.create_workflow(
        goal="Build",
        workflow_type="opportunity_discovery",
        niche="consultants",
        product_direction="templates",
        max_workflow_cost=3.0,
    )
    assert created["id"] == "workflow-1"
    assert api.health() == {"status": "ok"}
    assert api.cancel_workflow("workflow-1")["status"] == "pending"
    assert api.retry_workflow("workflow-1")["status"] == "pending"
    assert api.list_artifacts("workflow-1") == [{"id": "artifact-1"}]
    download = api.download_artifact("artifact-1")
    assert download.filename == "result.txt"
    assert download.data == b"file contents"
    assert {request.method for request in requests} == {"GET", "POST"}


def test_api_client_surfaces_errors_and_unavailable_backend() -> None:
    def api_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={"error": {"message": "Workflow is not retryable"}},
        )

    rejected = ForgeAPIClient(
        "http://forge.test",
        client=httpx.Client(transport=httpx.MockTransport(api_error)),
    )
    with pytest.raises(ForgeAPIError, match="not retryable"):
        rejected.retry_workflow("workflow-1")

    def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    offline = ForgeAPIClient(
        "http://forge.test",
        client=httpx.Client(transport=httpx.MockTransport(unavailable)),
    )
    with pytest.raises(BackendUnavailable, match="unavailable"):
        offline.health()


def test_view_models_cover_failed_runs_agents_and_artifacts() -> None:
    detail: dict[str, Any] = {
        "id": "workflow-1",
        "status": "failed",
        "current_task_id": "task-1",
        "tasks": [
            {
                "id": "task-1",
                "assigned_agent": "researcher",
                "task_type": "market_research",
                "status": "failed",
                "attempt_count": 2,
                "error_message": "provider timeout",
                "started_at": "2026-08-02T12:00:00Z",
                "completed_at": "2026-08-02T12:01:00Z",
            }
        ],
        "agent_runs": [
            {
                "task_id": "task-1",
                "agent_name": "researcher",
                "status": "failed",
                "output_json": {"summary": "Research interrupted"},
                "token_input": 100,
                "token_output": 20,
                "estimated_cost": 0.02,
                "duration_ms": 1200,
                "error_message": "provider timeout",
            }
        ],
    }
    assert progress_fraction(detail) == 1.0
    assert current_task(detail) is detail["tasks"][0]
    assert timeline_rows(detail)[0]["Attempts"] == 2
    assert timeline_rows(detail)[0]["Error"] == "provider timeout"
    assert agent_rows(detail)[0]["Summary"] == "Research interrupted"
    artifacts = artifact_rows(
        [
            {
                "filename": "manifest.json",
                "artifact_type": "manifest",
                "version": 2,
                "size_bytes": 2048,
                "metadata_json": {"approved": True},
                "checksum": "abcdef1234567890",
            }
        ]
    )
    assert artifacts[0]["Size"] == "2.0 KB"
    assert artifacts[0]["Approved"] is True

    rows = run_rows(
        [
            {
                "id": "workflow-1",
                "goal": "Research",
                "workflow_type": "opportunity_discovery",
                "status": "running",
                "current_agent": "researcher",
                "current_task_type": "market_research",
                "progress": 0.5,
                "estimated_cost": 0.02,
            }
        ]
    )
    assert rows[0]["Current agent"] == "researcher"
    assert rows[0]["Progress"] == "50%"


class BackendStatusUI:
    def __init__(self) -> None:
        self.session_state: dict[str, Any] = {}
        self.errors: list[str] = []
        self.infos: list[str] = []

    def title(self, value: str) -> None:
        pass

    def caption(self, value: str) -> None:
        pass

    def error(self, value: str) -> None:
        self.errors.append(value)

    def info(self, value: str) -> None:
        self.infos.append(value)


def test_ui_explains_backend_unavailability() -> None:
    def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    api = ForgeAPIClient(
        "http://forge.test",
        client=httpx.Client(transport=httpx.MockTransport(unavailable)),
    )
    ui = BackendStatusUI()

    render_app(ui, api)

    assert "unavailable" in ui.errors[0]
    assert "FastAPI backend" in ui.infos[0]

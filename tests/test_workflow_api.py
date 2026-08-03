from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.coordinator import Coordinator, default_registry


def test_runtime_workflow_completes_through_api(client: TestClient) -> None:
    response = client.post(
        "/api/v1/workflows",
        json={
            "goal": "Test a three-agent workflow",
            "workflow_type": "runtime_test",
        },
    )

    assert response.status_code == 202
    workflow_id = response.json()["id"]

    detail = client.get(f"/api/v1/workflows/{workflow_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "completed"
    assert [task["assigned_agent"] for task in body["tasks"]] == [
        "echo",
        "transform",
        "reviewer_test",
    ]
    assert len(body["agent_runs"]) == 3

    tasks = client.get(f"/api/v1/workflows/{workflow_id}/tasks")
    assert tasks.status_code == 200
    assert len(tasks.json()) == 3

    workflows = client.get("/api/v1/workflows")
    assert workflows.status_code == 200
    assert workflows.json()[0]["id"] == workflow_id


def test_create_rejects_unsupported_workflow_type(client: TestClient) -> None:
    response = client.post(
        "/api/v1/workflows",
        json={"goal": "Unsupported", "workflow_type": "unknown_type"},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "workflow_type_not_supported"


def test_cancel_pending_workflow(client: TestClient) -> None:
    with SessionLocal() as session:
        workflow = Coordinator(
            session, default_registry, get_settings()
        ).create_workflow(goal="Cancel me", workflow_type="runtime_test")
        workflow_id = workflow.id

    response = client.post(f"/api/v1/workflows/{workflow_id}/cancel")

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    tasks = client.get(f"/api/v1/workflows/{workflow_id}/tasks").json()
    assert tasks[0]["status"] == "cancelled"


def test_missing_workflow_returns_404(client: TestClient) -> None:
    response = client.get("/api/v1/workflows/not-found")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "workflow_not_found"

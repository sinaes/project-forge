from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.products import ArtifactRead


class WorkflowCreate(BaseModel):
    goal: str = Field(min_length=1, max_length=5000)
    workflow_type: str = Field(pattern=r"^[a-z][a-z0-9_]{1,99}$")
    input_data: dict[str, Any] = Field(default_factory=dict)
    niche: str | None = Field(default=None, min_length=1, max_length=500)
    product_direction: str | None = Field(
        default=None,
        min_length=1,
        max_length=1000,
    )
    max_workflow_cost: float | None = Field(default=None, ge=0, le=1000)


class AgentRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    agent_name: str
    model: str | None
    prompt_version: str | None
    output_json: dict[str, Any] | None
    status: str
    token_input: int
    token_output: int
    estimated_cost: float
    duration_ms: int | None
    error_message: str | None
    created_at: datetime
    completed_at: datetime | None


class TaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workflow_run_id: str
    parent_task_id: str | None
    assigned_agent: str
    task_type: str
    input_json: dict[str, Any]
    output_json: dict[str, Any] | None
    status: str
    attempt_count: int
    max_attempts: int
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class WorkflowRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    goal: str
    workflow_type: str
    status: str
    current_task_id: str | None
    started_at: datetime | None
    completed_at: datetime | None
    failed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    metadata_json: dict[str, Any]
    estimated_cost: float
    error_message: str | None


class WorkflowSummary(WorkflowRead):
    current_agent: str | None
    current_task_type: str | None
    completed_tasks: int
    total_tasks: int
    progress: float = Field(ge=0, le=1)


class WorkflowDetail(WorkflowRead):
    tasks: list[TaskRead]
    agent_runs: list[AgentRunRead]
    artifacts: list[ArtifactRead]

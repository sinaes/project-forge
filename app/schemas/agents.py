from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AgentContext(BaseModel):
    workflow_id: str
    task_id: str
    goal: str
    task_type: str
    input_data: dict[str, Any]
    attempt: int = Field(ge=1)
    workflow_created_at: datetime


class AgentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "failed"]
    summary: str = Field(min_length=1, max_length=2000)
    structured_output: dict[str, Any] = Field(default_factory=dict)
    next_agent: str | None = None
    next_task_type: str | None = None
    retry_requested: bool = False
    completion_requested: bool = False
    token_input: int = Field(default=0, ge=0)
    token_output: int = Field(default=0, ge=0)
    estimated_cost: float = Field(default=0.0, ge=0)

    @model_validator(mode="after")
    def validate_control_fields(self) -> "AgentResult":
        if self.completion_requested and (self.next_agent or self.next_task_type):
            raise ValueError("A completion result cannot request a handoff")
        if bool(self.next_agent) != bool(self.next_task_type):
            raise ValueError("Handoffs require both next_agent and next_task_type")
        if self.retry_requested and self.status != "failed":
            raise ValueError("Only failed results can request a retry")
        if self.status == "failed" and self.completion_requested:
            raise ValueError("A failed result cannot complete a workflow")
        if (
            self.status == "completed"
            and not self.completion_requested
            and not self.next_agent
        ):
            raise ValueError(
                "A completed result must complete or hand off the workflow"
            )
        return self

from typing import Any

from app.agents.base import Agent
from app.agents.registry import AgentRegistry
from app.schemas.agents import AgentContext, AgentResult


class EchoAgent(Agent):
    name = "echo"
    model = "deterministic"
    prompt_version = "runtime-test-v1"

    async def execute(self, context: AgentContext) -> AgentResult:
        return AgentResult(
            status="completed",
            summary="Echoed the workflow goal.",
            structured_output={"echo": context.goal},
            next_agent="transform",
            next_task_type="transform",
        )


class TransformAgent(Agent):
    name = "transform"
    model = "deterministic"
    prompt_version = "runtime-test-v1"

    async def execute(self, context: AgentContext) -> AgentResult:
        echo = str(context.input_data.get("echo", ""))
        return AgentResult(
            status="completed",
            summary="Transformed the echoed text.",
            structured_output={"transformed": echo.upper()},
            next_agent="reviewer_test",
            next_task_type="review",
        )


class ReviewerTestAgent(Agent):
    name = "reviewer_test"
    model = "deterministic"
    prompt_version = "runtime-test-v1"

    async def execute(self, context: AgentContext) -> AgentResult:
        output: dict[str, Any] = {
            "approved": bool(context.input_data.get("transformed")),
            "reviewed": context.input_data,
        }
        return AgentResult(
            status="completed",
            summary="Reviewed and approved the runtime test output.",
            structured_output=output,
            completion_requested=True,
        )


def build_default_registry() -> AgentRegistry:
    registry = AgentRegistry()
    registry.register(EchoAgent())
    registry.register(TransformAgent())
    registry.register(ReviewerTestAgent())
    return registry

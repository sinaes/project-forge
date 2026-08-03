import pytest

from app.agents.registry import AgentRegistry
from app.agents.test_agents import EchoAgent
from app.core.errors import ApplicationError
from app.schemas.agents import AgentResult


def test_agent_registry_lookup() -> None:
    registry = AgentRegistry()
    agent = EchoAgent()
    registry.register(agent)

    assert registry.get("echo") is agent
    assert registry.names == ("echo",)


def test_agent_registry_rejects_duplicates() -> None:
    registry = AgentRegistry()
    registry.register(EchoAgent())

    with pytest.raises(ValueError, match="already registered"):
        registry.register(EchoAgent())


def test_agent_registry_rejects_unknown_agent() -> None:
    with pytest.raises(ApplicationError, match="Unknown agent"):
        AgentRegistry().get("missing")


def test_agent_result_rejects_uncontrolled_handoff() -> None:
    with pytest.raises(ValueError, match="both next_agent and next_task_type"):
        AgentResult(
            status="completed",
            summary="Invalid handoff",
            next_agent="echo",
        )

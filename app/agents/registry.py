from app.agents.base import Agent
from app.core.errors import ApplicationError


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}

    def register(self, agent: Agent) -> None:
        if not agent.name:
            raise ValueError("Agent names cannot be empty")
        if agent.name in self._agents:
            raise ValueError(f"Agent already registered: {agent.name}")
        self._agents[agent.name] = agent

    def get(self, name: str) -> Agent:
        try:
            return self._agents[name]
        except KeyError as exc:
            raise ApplicationError(
                message=f"Unknown agent: {name}",
                status_code=422,
                code="agent_not_found",
            ) from exc

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._agents))

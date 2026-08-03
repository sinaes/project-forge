from abc import ABC, abstractmethod

from app.schemas.agents import AgentContext, AgentResult


class Agent(ABC):
    name: str
    model: str | None = None
    prompt_version: str | None = None

    @abstractmethod
    async def execute(self, context: AgentContext) -> AgentResult:
        """Execute one task and return a validated control result."""

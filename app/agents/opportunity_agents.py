import json
from pathlib import Path

from app.agents.base import Agent
from app.core.prompts import PromptLoader
from app.llm.base import LLMClient
from app.schemas.agents import AgentContext, AgentResult
from app.schemas.opportunity import (
    ConceptPackage,
    MarketResearchOutput,
    OpportunityDraftOutput,
    OpportunityOutput,
    ReviewOutput,
    WorkflowExecutionSummary,
)
from app.services.concept_artifacts import ConceptArtifactService
from app.services.scoring import select_opportunity

PROMPT_VERSION = "v1"


class MarketResearchAgent(Agent):
    name = "market_research"
    prompt_version = PROMPT_VERSION

    def __init__(self, llm: LLMClient, model: str, prompts: PromptLoader) -> None:
        self.llm = llm
        self.model = model
        self.model_name = model
        self.prompts = prompts

    async def execute(self, context: AgentContext) -> AgentResult:
        request = {
            "goal": context.goal,
            "niche": context.input_data.get("niche"),
            "product_direction": context.input_data.get("product_direction"),
        }
        research = await self.llm.generate_structured(
            model=self.model_name,
            system_prompt=self.prompts.load(self.name, PROMPT_VERSION),
            user_prompt=json.dumps(request, indent=2),
            response_model=MarketResearchOutput,
        )
        return AgentResult(
            status="completed",
            summary=f"Researched the {research.niche} niche.",
            structured_output={
                "research": research.model_dump(mode="json"),
                "revision_number": 0,
            },
            next_agent="opportunity",
            next_task_type="opportunity_selection",
        )


class OpportunityAgent(Agent):
    name = "opportunity"
    prompt_version = PROMPT_VERSION

    def __init__(self, llm: LLMClient, model: str, prompts: PromptLoader) -> None:
        self.llm = llm
        self.model = model
        self.model_name = model
        self.prompts = prompts

    async def execute(self, context: AgentContext) -> AgentResult:
        research = MarketResearchOutput.model_validate(
            context.input_data.get("research")
        )
        revision_number = _revision_number(context.input_data)
        request = {
            "goal": context.goal,
            "research": research.model_dump(mode="json"),
            "revision_number": revision_number,
            "previous_opportunity": context.input_data.get("previous_opportunity"),
            "required_changes": context.input_data.get("required_changes", []),
        }
        draft = await self.llm.generate_structured(
            model=self.model_name,
            system_prompt=self.prompts.load(self.name, PROMPT_VERSION),
            user_prompt=json.dumps(request, indent=2),
            response_model=OpportunityDraftOutput,
        )
        opportunity = select_opportunity(draft.opportunities)
        return AgentResult(
            status="completed",
            summary=(
                f"Selected {opportunity.selected_opportunity} from "
                f"{len(opportunity.opportunities)} scored opportunities."
            ),
            structured_output={
                "research": research.model_dump(mode="json"),
                "opportunity": opportunity.model_dump(mode="json"),
                "revision_number": revision_number,
            },
            next_agent="reviewer",
            next_task_type="quality_review",
        )


class ReviewAgent(Agent):
    name = "reviewer"
    prompt_version = PROMPT_VERSION

    def __init__(
        self,
        llm: LLMClient,
        model: str,
        prompts: PromptLoader,
        artifacts: ConceptArtifactService,
        max_revisions: int,
    ) -> None:
        self.llm = llm
        self.model = model
        self.model_name = model
        self.prompts = prompts
        self.artifacts = artifacts
        self.max_revisions = max_revisions

    async def execute(self, context: AgentContext) -> AgentResult:
        research = MarketResearchOutput.model_validate(
            context.input_data.get("research")
        )
        opportunity = OpportunityOutput.model_validate(
            context.input_data.get("opportunity")
        )
        revision_number = _revision_number(context.input_data)
        review = await self.llm.generate_structured(
            model=self.model_name,
            system_prompt=self.prompts.load(self.name, PROMPT_VERSION),
            user_prompt=json.dumps(
                {
                    "goal": context.goal,
                    "research": research.model_dump(mode="json"),
                    "opportunity": opportunity.model_dump(mode="json"),
                    "revision_number": revision_number,
                },
                indent=2,
            ),
            response_model=ReviewOutput,
        )

        common_output = {
            "research": research.model_dump(mode="json"),
            "opportunity": opportunity.model_dump(mode="json"),
            "review": review.model_dump(mode="json"),
            "revision_number": revision_number,
        }
        if review.decision == "reject":
            return AgentResult(
                status="failed",
                summary="Reviewer rejected the opportunity.",
                structured_output=common_output,
            )
        if review.decision == "revise":
            if revision_number >= self.max_revisions:
                return AgentResult(
                    status="failed",
                    summary=(
                        f"Maximum opportunity revisions ({self.max_revisions}) "
                        "exhausted."
                    ),
                    structured_output=common_output,
                )
            return AgentResult(
                status="completed",
                summary="Reviewer requested a bounded opportunity revision.",
                structured_output={
                    "research": research.model_dump(mode="json"),
                    "previous_opportunity": opportunity.model_dump(mode="json"),
                    "review": review.model_dump(mode="json"),
                    "reviewed_revision_number": revision_number,
                    "required_changes": review.required_changes,
                    "revision_number": revision_number + 1,
                },
                next_agent="opportunity",
                next_task_type="opportunity_revision",
            )

        package = ConceptPackage(
            market_research_summary=research,
            selected_opportunity=opportunity.selected_opportunity,
            product_concept=opportunity,
            target_customer=opportunity.target_customer,
            differentiation=opportunity.differentiation,
            recommended_product_format=opportunity.product_format,
            recommended_included_files=opportunity.included_assets,
            suggested_price=opportunity.suggested_price,
            risks=[*research.risks, *opportunity.risks],
            quality_review=review,
            workflow_execution_summary=WorkflowExecutionSummary(
                workflow_id=context.workflow_id,
                agents=["market_research", "opportunity", "reviewer"],
                opportunity_revisions=revision_number,
                prompt_versions={
                    "market_research": PROMPT_VERSION,
                    "opportunity": PROMPT_VERSION,
                    "reviewer": PROMPT_VERSION,
                },
            ),
        )
        paths = self.artifacts.write(context.workflow_id, package)
        return AgentResult(
            status="completed",
            summary="Reviewer approved the final concept package.",
            structured_output={
                "concept_package": package.model_dump(mode="json"),
                "artifacts": paths,
            },
            completion_requested=True,
        )


def _revision_number(data: dict[str, object]) -> int:
    value = data.get("revision_number", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("revision_number must be a non-negative integer")
    return value


def build_opportunity_agents(
    *,
    llm: LLMClient,
    model: str,
    prompts: PromptLoader,
    artifacts_root: Path,
    max_revisions: int,
) -> tuple[Agent, Agent, Agent]:
    return (
        MarketResearchAgent(llm, model, prompts),
        OpportunityAgent(llm, model, prompts),
        ReviewAgent(
            llm,
            model,
            prompts,
            ConceptArtifactService(artifacts_root),
            max_revisions,
        ),
    )

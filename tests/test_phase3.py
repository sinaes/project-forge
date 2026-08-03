import asyncio
from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from app.agents.opportunity_agents import build_opportunity_agents
from app.agents.registry import AgentRegistry
from app.core.config import Settings
from app.core.prompts import PromptLoader
from app.db.session import SessionLocal
from app.llm.base import LLMClient
from app.models.runtime import Task
from app.schemas.opportunity import (
    ConceptPackage,
    MarketResearchOutput,
    OpportunityCandidateDraft,
    OpportunityDraftOutput,
    ReviewOutput,
)
from app.services.concept_artifacts import ConceptArtifactService
from app.services.coordinator import Coordinator
from app.services.scoring import select_opportunity, weighted_opportunity_score

T = TypeVar("T", bound=BaseModel)


class QueueLLM(LLMClient):
    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    async def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        self.calls.append(response_model.__name__)
        if not self.responses:
            raise RuntimeError("No mocked LLM response remains")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response_model.model_validate(response)


def _research() -> dict[str, object]:
    return {
        "niche": "independent home renovation contractors",
        "target_customers": ["Owner-operator renovation contractors"],
        "customer_problems": ["Inconsistent job-cost tracking"],
        "existing_solutions": ["Generic spreadsheets", "Full construction ERPs"],
        "competitor_gaps": ["Small contractors need a simpler workflow"],
        "demand_signals": ["Recurring requests for estimate templates"],
        "risks": ["Contractors use different estimating conventions"],
        "source_notes": [
            {
                "statement": "Demand should be validated with customer interviews",
                "evidence_type": "assumption",
                "source": None,
                "confidence": 0.55,
            }
        ],
        "confidence_score": 0.65,
    }


def _candidate(name: str, score: float) -> dict[str, object]:
    return {
        "name": name,
        "target_customer": "Independent renovation contractor",
        "problem_solved": "Tracks estimated and actual job costs",
        "product_format": "Spreadsheet and checklist bundle",
        "included_assets": ["Job cost tracker", "Closeout checklist"],
        "value_proposition": f"A practical {name} for small contractors",
        "differentiation": "Designed around one active renovation job",
        "suggested_price": 29.0,
        "estimated_creation_complexity": "low",
        "risks": ["Requires customer-specific customization"],
        "scores": {
            "demand": score,
            "competition_gap": score,
            "ease_of_creation": score,
            "usefulness": score,
            "differentiation": score,
            "marketplace_suitability": score,
        },
        "selection_reasoning": "Strong fit across the stated criteria.",
    }


def _draft(best_name: str = "Renovation Job Cost Kit") -> dict[str, object]:
    return {
        "opportunities": [
            _candidate(best_name, 9),
            _candidate("Client Selection Organizer", 7),
            _candidate("Change Order Log", 8),
        ]
    }


def _review(decision: str = "pass") -> dict[str, object]:
    return {
        "decision": decision,
        "quality_score": 91 if decision == "pass" else 70,
        "issues": [] if decision == "pass" else ["Differentiation is too broad"],
        "required_changes": (
            ["Narrow the differentiation to active-job cost control"]
            if decision == "revise"
            else []
        ),
        "strengths": ["Clear customer and recurring problem"],
        "confidence": 0.9,
    }


def _settings(tmp_path: Path, **updates: object) -> Settings:
    values: dict[str, object] = {
        "artifacts_dir": tmp_path,
        "max_agent_attempts": 1,
    }
    values.update(updates)
    return Settings(_env_file=None).model_copy(update=values)


def _registry(llm: LLMClient, settings: Settings) -> AgentRegistry:
    registry = AgentRegistry()
    for agent in build_opportunity_agents(
        llm=llm,
        model=settings.openai_model,
        prompts=PromptLoader(),
        artifacts_root=settings.artifacts_dir,
        max_revisions=settings.max_opportunity_revisions,
    ):
        registry.register(agent)
    return registry


def _run(
    tmp_path: Path, responses: list[object], **settings_updates: object
) -> tuple[object, list[Task], QueueLLM]:
    llm = QueueLLM(responses)
    settings = _settings(tmp_path, **settings_updates)
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(llm, settings), settings)
        workflow = coordinator.create_workflow(
            goal="Find a product for independent home renovation contractors",
            workflow_type="opportunity_discovery",
        )
        completed = asyncio.run(coordinator.run_workflow(workflow.id))
        tasks = list(
            session.scalars(
                select(Task)
                .where(Task.workflow_run_id == workflow.id)
                .order_by(Task.created_at)
            )
        )
        session.expunge(completed)
        for task in tasks:
            session.expunge(task)
        return completed, tasks, llm


def test_successful_opportunity_workflow_creates_artifacts(tmp_path: Path) -> None:
    workflow, tasks, llm = _run(
        tmp_path,
        [_research(), _draft(), _review("pass")],
    )

    assert workflow.status == "completed"
    assert [task.assigned_agent for task in tasks] == [
        "market_research",
        "opportunity",
        "reviewer",
    ]
    assert llm.calls == [
        "MarketResearchOutput",
        "OpportunityDraftOutput",
        "ReviewOutput",
    ]
    paths = workflow.metadata_json["artifacts"]
    json_path = Path(paths["json"])
    markdown_path = Path(paths["markdown"])
    assert json_path.exists()
    assert markdown_path.exists()
    package = ConceptPackage.model_validate_json(json_path.read_text(encoding="utf-8"))
    assert package.selected_opportunity == "Renovation Job Cost Kit"
    assert "# Renovation Job Cost Kit" in markdown_path.read_text(encoding="utf-8")


def test_opportunity_workflow_can_be_triggered_by_api(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    llm = QueueLLM([_research(), _draft(), _review("pass")])
    settings = _settings(tmp_path)
    registry = _registry(llm, settings)
    monkeypatch.setattr("app.api.workflows.default_registry", registry)
    monkeypatch.setattr("app.services.coordinator.default_registry", registry)

    response = client.post(
        "/api/v1/workflows",
        json={
            "goal": "Find a product for renovation contractors",
            "workflow_type": "opportunity_discovery",
        },
    )

    assert response.status_code == 202
    workflow_id = response.json()["id"]
    detail = client.get(f"/api/v1/workflows/{workflow_id}").json()
    assert detail["status"] == "completed"
    assert detail["metadata_json"]["artifacts"]["markdown"].endswith(
        "concept-package.md"
    )


def test_reviewer_revision_returns_to_opportunity_agent(tmp_path: Path) -> None:
    workflow, tasks, _ = _run(
        tmp_path,
        [
            _research(),
            _draft("Initial Kit"),
            _review("revise"),
            _draft("Revised Job Control Kit"),
            _review("pass"),
        ],
    )

    assert workflow.status == "completed"
    assert [task.assigned_agent for task in tasks] == [
        "market_research",
        "opportunity",
        "reviewer",
        "opportunity",
        "reviewer",
    ]
    assert tasks[2].output_json is not None
    assert tasks[2].output_json["reviewed_revision_number"] == 0
    assert tasks[2].output_json["revision_number"] == 1
    assert tasks[2].output_json["review"]["decision"] == "revise"
    final_package = tasks[-1].output_json["concept_package"]
    assert final_package["selected_opportunity"] == "Revised Job Control Kit"
    assert final_package["workflow_execution_summary"]["opportunity_revisions"] == 1


def test_maximum_revisions_preserves_failed_review(tmp_path: Path) -> None:
    workflow, tasks, _ = _run(
        tmp_path,
        [
            _research(),
            _draft("Version Zero"),
            _review("revise"),
            _draft("Version One"),
            _review("revise"),
            _draft("Version Two"),
            _review("revise"),
        ],
        max_opportunity_revisions=2,
    )

    assert workflow.status == "failed"
    assert workflow.error_message == "Maximum opportunity revisions (2) exhausted."
    assert len(tasks) == 7
    assert tasks[-1].status == "failed"
    assert tasks[-1].output_json is not None
    assert tasks[-1].output_json["review"]["decision"] == "revise"


def test_reviewer_rejection_fails_workflow(tmp_path: Path) -> None:
    workflow, tasks, _ = _run(
        tmp_path,
        [_research(), _draft(), _review("reject")],
    )

    assert workflow.status == "failed"
    assert workflow.error_message == "Reviewer rejected the opportunity."
    assert tasks[-1].output_json["review"]["decision"] == "reject"


def test_malformed_opportunity_output_fails_without_live_api(tmp_path: Path) -> None:
    workflow, tasks, _ = _run(tmp_path, [_research(), {"opportunities": []}])

    assert workflow.status == "failed"
    assert tasks[-1].assigned_agent == "opportunity"
    assert "ValidationError" in (tasks[-1].error_message or "")


def test_missing_research_evidence_is_rejected(tmp_path: Path) -> None:
    research = _research()
    research["source_notes"] = []

    workflow, tasks, _ = _run(tmp_path, [research])

    assert workflow.status == "failed"
    assert tasks[0].assigned_agent == "market_research"
    assert "ValidationError" in (tasks[0].error_message or "")


def test_weighted_scoring_selects_highest_candidate() -> None:
    draft = OpportunityDraftOutput.model_validate(_draft("Best Kit"))

    result = select_opportunity(draft.opportunities)

    assert result.selected_opportunity == "Best Kit"
    assert result.opportunities[0].weighted_score == 9.0
    assert weighted_opportunity_score(draft.opportunities[2]) == 8.0


def test_market_research_schema_requires_source_notes() -> None:
    research = _research()
    research["source_notes"] = []

    with pytest.raises(ValidationError):
        MarketResearchOutput.model_validate(research)


def test_markdown_artifact_rejects_unsafe_workflow_id(tmp_path: Path) -> None:
    service = ConceptArtifactService(tmp_path)
    with pytest.raises(ValueError, match="Unsafe workflow ID"):
        service.write("../escape", _concept_package())


def _concept_package() -> ConceptPackage:
    research = MarketResearchOutput.model_validate(_research())
    draft_items = _draft()["opportunities"]
    assert isinstance(draft_items, list)
    opportunity = select_opportunity(
        [OpportunityCandidateDraft.model_validate(item) for item in draft_items]
    )
    return ConceptPackage.model_validate(
        {
            "market_research_summary": research,
            "selected_opportunity": opportunity.selected_opportunity,
            "product_concept": opportunity,
            "target_customer": opportunity.target_customer,
            "differentiation": opportunity.differentiation,
            "recommended_product_format": opportunity.product_format,
            "recommended_included_files": opportunity.included_assets,
            "suggested_price": opportunity.suggested_price,
            "risks": opportunity.risks,
            "quality_review": ReviewOutput.model_validate(_review("pass")),
            "workflow_execution_summary": {
                "workflow_id": "test-id",
                "agents": ["market_research", "opportunity", "reviewer"],
                "opportunity_revisions": 0,
                "prompt_versions": {
                    "market_research": "v1",
                    "opportunity": "v1",
                    "reviewer": "v1",
                },
            },
        }
    )

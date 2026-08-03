import asyncio
import csv
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from pypdf import PdfReader
from sqlalchemy import select

from app.agents.product_agents import build_product_agents
from app.agents.registry import AgentRegistry
from app.core.config import Settings
from app.core.prompts import PromptLoader
from app.db.session import SessionLocal
from app.llm.base import LLMClient
from app.models.runtime import Artifact, Task
from app.schemas.opportunity import ConceptPackage
from app.schemas.products import (
    ArtifactDescriptor,
    ProductContent,
    ProductSpecification,
)
from app.services.coordinator import Coordinator
from app.services.product_package import ProductPackageService, sha256_file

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


def test_product_specification_rejects_unsafe_filenames() -> None:
    for unsafe_name in ("../tracker.csv", "..\\tracker.csv", "nested/tracker.csv"):
        payload = _specification()
        files = payload["files"]
        assert isinstance(files, list)
        files[0]["filename"] = unsafe_name
        with pytest.raises(ValidationError, match="safe basename"):
            ProductSpecification.model_validate(payload)


def test_generator_writes_complete_valid_bundle(tmp_path: Path) -> None:
    output_dir, descriptors = _generate(tmp_path)

    assert {path.name for path in output_dir.iterdir()} == {
        "project-tracker.csv",
        "launch-checklist.pdf",
        "quick-start-guide.pdf",
        "marketplace-listing.md",
        "manifest.json",
        "product-package.zip",
    }
    assert len(descriptors) == 6

    with (output_dir / "project-tracker.csv").open(
        newline="", encoding="utf-8-sig"
    ) as stream:
        rows = list(csv.DictReader(stream))
    assert list(rows[0]) == ["Task", "Budget", "Actual", "Status"]
    assert rows[0]["Status"] == "Planned"

    for filename, expected_text in (
        ("launch-checklist.pdf", "Before You Begin"),
        ("quick-start-guide.pdf", "Set Up the Tracker"),
    ):
        reader = PdfReader(output_dir / filename)
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        assert reader.pages
        assert expected_text in extracted
        assert "Page 1" in extracted

    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["product_name"] == "Renovation Job Cost Kit"
    assert manifest["workflow_id"] == "workflow-qa"
    assert manifest["prompt_versions"] == {
        "content_builder": "v1",
        "product_planner": "v1",
    }
    for item in manifest["included_files"]:
        path = output_dir / item["filename"]
        assert item["checksum"] == sha256_file(path)
        assert item["size_bytes"] == path.stat().st_size

    with zipfile.ZipFile(output_dir / "product-package.zip") as archive:
        assert archive.testzip() is None
        assert archive.namelist() == sorted(
            [
                "launch-checklist.pdf",
                "manifest.json",
                "marketplace-listing.md",
                "project-tracker.csv",
                "quick-start-guide.pdf",
            ]
        )


def test_generator_is_reproducible_and_refuses_overwrite(tmp_path: Path) -> None:
    first_dir, first = _generate(tmp_path / "first")
    second_dir, second = _generate(tmp_path / "second")

    assert {item.filename: item.checksum for item in first} == {
        item.filename: item.checksum for item in second
    }
    original_manifest = sha256_file(first_dir / "manifest.json")
    with pytest.raises(FileExistsError):
        _generate(tmp_path / "first")
    assert sha256_file(first_dir / "manifest.json") == original_manifest
    assert second_dir.is_dir()


def test_generator_rejects_content_that_does_not_match_plan(tmp_path: Path) -> None:
    bad_content = _content()
    row = bad_content["tracker_sample_row"]
    assert isinstance(row, dict)
    row.pop("Status")
    service = ProductPackageService(tmp_path)

    with pytest.raises(ValueError, match="sample row"):
        service.generate(
            workflow_id="workflow-qa",
            task_id="task-qa",
            specification=ProductSpecification.model_validate(_specification()),
            content=ProductContent.model_validate(bad_content),
            generated_at=_generated_at(),
            prompt_versions={"product_planner": "v1", "content_builder": "v1"},
            model="gpt-5.6-sol",
        )
    assert not (tmp_path / "workflow-qa" / "product").exists()


def test_product_workflow_persists_and_downloads_artifacts(
    tmp_path: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.workflows as workflow_api
    import app.services.coordinator as coordinator_module

    llm = QueueLLM([_specification(), _content(), _quality_review("pass")])
    settings = _settings(tmp_path)
    registry = _registry(llm, settings)
    monkeypatch.setattr(workflow_api, "default_registry", registry)
    monkeypatch.setattr(workflow_api, "get_settings", lambda: settings)
    monkeypatch.setattr(coordinator_module, "default_registry", registry)
    monkeypatch.setattr(coordinator_module, "get_settings", lambda: settings)

    response = client.post(
        "/api/v1/workflows",
        json={
            "goal": "Build the approved renovation job cost kit",
            "workflow_type": "product_generation",
            "input_data": {"concept_package": _concept_package()},
        },
    )
    assert response.status_code == 202
    workflow_id = response.json()["id"]

    detail = client.get(f"/api/v1/workflows/{workflow_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "completed"
    assert len(detail.json()["artifacts"]) == 8
    assert llm.calls == [
        "ProductSpecification",
        "ProductContent",
        "ProductQualityReview",
    ]

    artifacts = client.get(f"/api/v1/workflows/{workflow_id}/artifacts")
    assert artifacts.status_code == 200
    archive = next(
        item for item in artifacts.json() if item["artifact_type"] == "approved_archive"
    )
    download = client.get(f"/api/v1/artifacts/{archive['id']}/download")
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/zip"
    assert zipfile.is_zipfile(io.BytesIO(download.content))

    with SessionLocal() as session:
        tasks = list(
            session.scalars(
                select(Task)
                .where(Task.workflow_run_id == workflow_id)
                .order_by(Task.created_at)
            )
        )
        stored = list(
            session.scalars(
                select(Artifact).where(Artifact.workflow_run_id == workflow_id)
            )
        )
    assert [task.assigned_agent for task in tasks] == [
        "product_planner",
        "content_builder",
        "package_generator",
        "product_validator",
        "quality_reviewer",
    ]
    assert len(stored) == 8


def test_malformed_planner_output_fails_closed(tmp_path: Path) -> None:
    llm = QueueLLM([{"product_name": "Incomplete"}])
    settings = _settings(tmp_path)
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(llm, settings), settings)
        workflow = coordinator.create_workflow(
            goal="Build product",
            workflow_type="product_generation",
            input_data={"concept_package": _concept_package()},
        )
        result = asyncio.run(coordinator.run_workflow(workflow.id))
        task = session.get(Task, result.current_task_id)

    assert result.status == "failed"
    assert task is not None
    assert "ValidationError" in (task.error_message or "")
    assert not settings.artifacts_dir.exists()


def test_missing_content_sections_fail_before_file_generation(tmp_path: Path) -> None:
    llm = QueueLLM([_specification(), {"guide_introduction": "Incomplete"}])
    settings = _settings(tmp_path)
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(llm, settings), settings)
        workflow = coordinator.create_workflow(
            goal="Build product",
            workflow_type="product_generation",
            input_data={"concept_package": _concept_package()},
        )
        result = asyncio.run(coordinator.run_workflow(workflow.id))
        tasks = list(
            session.scalars(
                select(Task)
                .where(Task.workflow_run_id == workflow.id)
                .order_by(Task.created_at)
            )
        )

    assert result.status == "failed"
    assert [task.assigned_agent for task in tasks] == [
        "product_planner",
        "content_builder",
    ]
    assert "ValidationError" in (tasks[-1].error_message or "")
    assert not settings.artifacts_dir.exists()


def _generate(root: Path) -> tuple[Path, list[ArtifactDescriptor]]:
    service = ProductPackageService(root)
    descriptors, _ = service.generate(
        workflow_id="workflow-qa",
        task_id="task-qa",
        specification=ProductSpecification.model_validate(_specification()),
        content=ProductContent.model_validate(_content()),
        generated_at=_generated_at(),
        prompt_versions={"product_planner": "v1", "content_builder": "v1"},
        model="gpt-5.6-sol",
    )
    return root / "workflow-qa" / "product" / "v1", descriptors


def _settings(root: Path) -> Settings:
    return Settings(
        _env_file=None,
        artifacts_dir=root / "artifacts",
        max_agent_attempts=1,
    )


def _registry(llm: LLMClient, settings: Settings) -> AgentRegistry:
    registry = AgentRegistry()
    for agent in build_product_agents(
        llm=llm,
        model=settings.openai_model,
        prompts=PromptLoader(),
        artifacts_root=settings.artifacts_dir,
        minimum_overall_score=settings.minimum_product_quality_score,
        max_revisions=settings.max_product_revisions,
        max_file_size_bytes=settings.max_product_file_size_bytes,
    ):
        registry.register(agent)
    return registry


def _generated_at() -> datetime:
    return datetime(2026, 8, 1, 12, 30, 10, tzinfo=UTC)


def _specification() -> dict[str, object]:
    return {
        "product_name": "Renovation Job Cost Kit",
        "target_customer": "Independent renovation contractor",
        "product_purpose": "Track planned and actual project costs.",
        "files": [
            {
                "artifact_type": "tracker",
                "filename": "project-tracker.csv",
                "purpose": "Track project costs.",
            },
            {
                "artifact_type": "checklist",
                "filename": "launch-checklist.pdf",
                "purpose": "Prepare a project.",
            },
            {
                "artifact_type": "guide",
                "filename": "quick-start-guide.pdf",
                "purpose": "Explain the workflow.",
            },
            {
                "artifact_type": "listing",
                "filename": "marketplace-listing.md",
                "purpose": "Publish the product.",
            },
        ],
        "spreadsheet_spec": {
            "title": "Project Tracker",
            "instructions": "Replace the sample row and update actual costs weekly.",
            "columns": [
                {
                    "name": "Task",
                    "description": "Work item",
                    "data_type": "text",
                    "required": True,
                },
                {
                    "name": "Budget",
                    "description": "Planned cost",
                    "data_type": "currency",
                    "required": True,
                },
                {
                    "name": "Actual",
                    "description": "Actual cost",
                    "data_type": "currency",
                    "required": True,
                },
                {
                    "name": "Status",
                    "description": "Current state",
                    "data_type": "category",
                    "required": True,
                    "allowed_values": ["Planned", "Active", "Done"],
                },
            ],
            "include_sample_row": True,
        },
        "checklist_spec": {
            "title": "Project Launch Checklist",
            "introduction": "Use this before work begins.",
            "sections": [
                {
                    "heading": "Before You Begin",
                    "item_topics": ["Confirm scope", "Set budget"],
                },
                {"heading": "Weekly Review", "item_topics": ["Update actuals"]},
            ],
        },
        "guide_spec": {
            "title": "Quick Start Guide",
            "audience": "Independent contractors",
            "sections": [
                {"heading": "Set Up the Tracker", "purpose": "Create a baseline."},
                {"heading": "Review Each Week", "purpose": "Keep costs current."},
            ],
        },
        "listing_spec": {
            "marketplace": "Digital products marketplace",
            "title_max_length": 120,
            "description_requirements": ["State the outcome", "List included files"],
            "tag_count": 5,
        },
        "quality_requirements": [
            "Useful without additional software",
            "Clear instructions",
        ],
    }


def _content() -> dict[str, object]:
    return {
        "tracker_sample_row": {
            "Task": "Cabinet installation",
            "Budget": 2400,
            "Actual": 0,
            "Status": "Planned",
        },
        "checklist_introduction": "Complete each item before starting the project.",
        "checklist_sections": [
            {
                "heading": "Before You Begin",
                "items": ["Confirm the signed scope", "Enter the approved budget"],
            },
            {"heading": "Weekly Review", "items": ["Record invoices and receipts"]},
        ],
        "guide_introduction": "This kit keeps one renovation project's costs visible.",
        "guide_sections": [
            {
                "heading": "Set Up the Tracker",
                "paragraphs": [
                    "Replace the sample task with your first work item. "
                    "Add planned costs before work begins."
                ],
            },
            {
                "heading": "Review Each Week",
                "paragraphs": [
                    "Update actual costs from paid invoices and receipts. "
                    "Investigate material variances early."
                ],
            },
        ],
        "listing": {
            "title": "Renovation Job Cost Tracker and Project Closeout Kit",
            "description": (
                "Plan a renovation budget, record actual costs, and run a consistent "
                "weekly review with a focused contractor toolkit."
            ),
            "feature_bullets": [
                "Ready-to-edit CSV tracker",
                "Printable launch checklist",
                "Concise quick-start guide",
            ],
            "tags": [
                "job cost",
                "renovation",
                "contractor",
                "budget",
                "project tracker",
            ],
            "suggested_price": 29.0,
        },
    }


def _quality_review(decision: str) -> dict[str, object]:
    files = [
        "project-tracker.csv",
        "launch-checklist.pdf",
        "quick-start-guide.pdf",
        "marketplace-listing.md",
    ]
    return {
        "decision": decision,
        "overall_score": 92,
        "completeness_score": 94,
        "usefulness_score": 92,
        "clarity_score": 90,
        "consistency_score": 93,
        "issues": [],
        "required_changes": [],
        "approved_files": files,
        "rejected_files": [],
    }


def _concept_package() -> dict[str, object]:
    scores = {
        "demand": 9,
        "competition_gap": 8,
        "ease_of_creation": 9,
        "usefulness": 9,
        "differentiation": 8,
        "marketplace_suitability": 9,
    }
    candidate = {
        "name": "Renovation Job Cost Kit",
        "target_customer": "Independent renovation contractor",
        "problem_solved": "Tracks estimated and actual job costs",
        "product_format": "CSV tracker and PDF bundle",
        "included_assets": ["Tracker", "Checklist", "Guide", "Listing"],
        "value_proposition": "A focused cost-control workflow for one project.",
        "differentiation": "Designed for an active renovation job.",
        "suggested_price": 29,
        "estimated_creation_complexity": "low",
        "risks": ["Contractors use different cost categories"],
        "scores": scores,
        "selection_reasoning": "Strong usefulness and marketplace fit.",
        "weighted_score": 8.7,
    }
    package = {
        "market_research_summary": {
            "niche": "independent home renovation contractors",
            "target_customers": ["Owner-operators"],
            "customer_problems": ["Inconsistent job-cost tracking"],
            "existing_solutions": ["Generic spreadsheets"],
            "competitor_gaps": ["Simpler active-job workflow"],
            "demand_signals": ["Requests for estimating templates"],
            "risks": ["Different estimating conventions"],
            "source_notes": [
                {
                    "statement": "Validate with interviews",
                    "evidence_type": "assumption",
                    "source": None,
                    "confidence": 0.55,
                }
            ],
            "confidence_score": 0.65,
        },
        "selected_opportunity": candidate["name"],
        "product_concept": {
            "opportunities": [candidate, candidate, candidate],
            "selected_opportunity": candidate["name"],
            "target_customer": candidate["target_customer"],
            "problem_solved": candidate["problem_solved"],
            "product_format": candidate["product_format"],
            "included_assets": candidate["included_assets"],
            "value_proposition": candidate["value_proposition"],
            "differentiation": candidate["differentiation"],
            "suggested_price": candidate["suggested_price"],
            "estimated_creation_complexity": candidate["estimated_creation_complexity"],
            "risks": candidate["risks"],
            "selection_reasoning": candidate["selection_reasoning"],
        },
        "target_customer": candidate["target_customer"],
        "differentiation": candidate["differentiation"],
        "recommended_product_format": candidate["product_format"],
        "recommended_included_files": candidate["included_assets"],
        "suggested_price": candidate["suggested_price"],
        "risks": candidate["risks"],
        "quality_review": {
            "decision": "pass",
            "quality_score": 91,
            "issues": [],
            "required_changes": [],
            "strengths": ["Clear customer"],
            "confidence": 0.9,
        },
        "workflow_execution_summary": {
            "workflow_id": "phase3-test",
            "agents": ["market_research", "opportunity", "reviewer"],
            "opportunity_revisions": 0,
            "prompt_versions": {
                "market_research": "v1",
                "opportunity": "v1",
                "reviewer": "v1",
            },
        },
    }
    return ConceptPackage.model_validate(package).model_dump(mode="json")

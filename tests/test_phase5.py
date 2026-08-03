import asyncio
import json
from pathlib import Path

from sqlalchemy import select
from test_phase4 import (
    QueueLLM,
    _concept_package,
    _content,
    _generated_at,
    _registry,
    _settings,
    _specification,
)

from app.db.session import SessionLocal
from app.models.runtime import Artifact, Task
from app.schemas.products import ProductContent, ProductSpecification
from app.schemas.quality import (
    ProductQualityReview,
    ProductValidationReport,
    ValidationCheck,
)
from app.services.coordinator import Coordinator
from app.services.product_package import ProductPackageService, sha256_file
from app.services.product_quality import (
    ProductPackageValidator,
    evaluate_quality_gate,
)


def test_deterministic_validation_passes_complete_bundle(tmp_path: Path) -> None:
    product_dir, specification = _generate(tmp_path)

    report = _validator(tmp_path).validate(
        workflow_id="quality-workflow",
        version=1,
        specification=specification,
    )

    assert report.passed is True
    assert report.critical_issues == []
    assert {check.name for check in report.checks} == {
        "required_files",
        "safe_filenames",
        "file_sizes",
        "pdf_files",
        "spreadsheet",
        "manifest",
        "archive",
    }
    assert product_dir.is_dir()


def test_validation_detects_missing_file(tmp_path: Path) -> None:
    product_dir, specification = _generate(tmp_path)
    (product_dir / "quick-start-guide.pdf").unlink()

    report = _validate(tmp_path, specification)

    assert report.passed is False
    assert _check(report, "required_files").passed is False
    assert "quick-start-guide.pdf" in " ".join(report.critical_issues)


def test_validation_detects_corrupted_zip(tmp_path: Path) -> None:
    product_dir, specification = _generate(tmp_path)
    (product_dir / "product-package.zip").write_bytes(b"not a zip archive")

    report = _validate(tmp_path, specification)

    assert report.passed is False
    assert _check(report, "archive").passed is False


def test_validation_detects_corrupted_pdf(tmp_path: Path) -> None:
    product_dir, specification = _generate(tmp_path)
    (product_dir / "launch-checklist.pdf").write_bytes(b"not a pdf")

    report = _validate(tmp_path, specification)

    assert report.passed is False
    assert _check(report, "pdf_files").passed is False
    assert _check(report, "manifest").passed is False


def test_validation_enforces_file_size_limit(tmp_path: Path) -> None:
    _, specification = _generate(tmp_path)

    report = ProductPackageValidator(tmp_path, 1).validate(
        workflow_id="quality-workflow",
        version=1,
        specification=specification,
    )

    assert report.passed is False
    assert _check(report, "file_sizes").passed is False


def test_validation_detects_malformed_spreadsheet(tmp_path: Path) -> None:
    product_dir, specification = _generate(tmp_path)
    (product_dir / "project-tracker.csv").write_text(
        "Wrong,Columns\nvalue,value\n",
        encoding="utf-8",
    )

    report = _validate(tmp_path, specification)

    assert report.passed is False
    assert _check(report, "spreadsheet").passed is False
    assert _check(report, "manifest").passed is False
    assert _check(report, "archive").passed is False


def test_validation_detects_manifest_mismatch(tmp_path: Path) -> None:
    product_dir, specification = _generate(tmp_path)
    manifest_path = product_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["workflow_id"] = "different-workflow"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    report = _validate(tmp_path, specification)

    assert report.passed is False
    assert "workflow ID mismatch" in _check(report, "manifest").details
    assert _check(report, "archive").passed is False


def test_quality_gate_enforces_application_threshold() -> None:
    specification = ProductSpecification.model_validate(_specification())
    validation = ProductValidationReport.model_validate(
        {
            "product_version": 1,
            "passed": True,
            "checks": [
                {
                    "name": "all",
                    "passed": True,
                    "critical": True,
                    "details": "All deterministic checks passed",
                }
            ],
            "critical_issues": [],
        }
    )
    expected = {file.filename for file in specification.files}

    low_score = evaluate_quality_gate(
        validation=validation,
        review=ProductQualityReview.model_validate(_review("pass", score=84)),
        expected_files=expected,
        minimum_overall_score=85,
    )
    critical = _review("pass")
    critical["issues"] = [
        {
            "severity": "critical",
            "description": "The listing makes an unsupported guarantee",
            "filename": "marketplace-listing.md",
        }
    ]
    critical_result = evaluate_quality_gate(
        validation=validation,
        review=ProductQualityReview.model_validate(critical),
        expected_files=expected,
        minimum_overall_score=85,
    )
    passing = evaluate_quality_gate(
        validation=validation,
        review=ProductQualityReview.model_validate(_review("pass")),
        expected_files=expected,
        minimum_overall_score=85,
    )

    assert low_score.decision == "revise"
    assert critical_result.decision == "revise"
    assert passing.decision == "pass"


def test_review_pass_freezes_approved_package(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    llm = QueueLLM([_specification(), _content(), _review("pass")])
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(llm, settings), settings)
        workflow = coordinator.create_workflow(
            goal="Build and approve the product",
            workflow_type="product_generation",
            input_data={"concept_package": _concept_package()},
        )
        result = asyncio.run(coordinator.run_workflow(workflow.id))
        artifacts = list(
            session.scalars(
                select(Artifact).where(Artifact.workflow_run_id == workflow.id)
            )
        )

    approved_dir = settings.artifacts_dir / workflow.id / "product" / "approved"
    version_dir = settings.artifacts_dir / workflow.id / "product" / "v1"
    assert result.status == "completed"
    assert result.metadata_json["approved_version"] == 1
    assert len(artifacts) == 8
    assert sha256_file(approved_dir / "manifest.json") == sha256_file(
        version_dir / "manifest.json"
    )
    assert sha256_file(approved_dir / "product-package.zip") == sha256_file(
        version_dir / "product-package.zip"
    )
    assert all(
        artifact.metadata_json.get("approved") is True
        for artifact in artifacts
        if artifact.version == 1
    )


def test_review_revision_preserves_versions_and_approves_second(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    revised_content = _content()
    listing = revised_content["listing"]
    assert isinstance(listing, dict)
    listing["description"] = (
        "Track renovation budgets and actual costs with a clear weekly process. "
        "Includes a CSV tracker, two printable PDFs, and listing copy."
    )
    llm = QueueLLM(
        [
            _specification(),
            _content(),
            _review("revise"),
            revised_content,
            _review("pass"),
        ]
    )
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(llm, settings), settings)
        workflow = coordinator.create_workflow(
            goal="Build and repair the product",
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
        artifacts = list(
            session.scalars(
                select(Artifact).where(Artifact.workflow_run_id == workflow.id)
            )
        )

    product_root = settings.artifacts_dir / workflow.id / "product"
    assert result.status == "completed"
    assert result.metadata_json["approved_version"] == 2
    assert (product_root / "v1").is_dir()
    assert (product_root / "v2").is_dir()
    assert (product_root / "approved").is_dir()
    assert len(tasks) == 9
    assert len(artifacts) == 14
    assert len(result.metadata_json["review_history"]) == 2
    assert any(task.task_type == "content_revision" for task in tasks)
    version_one = [artifact for artifact in artifacts if artifact.version == 1]
    version_two = [artifact for artifact in artifacts if artifact.version == 2]
    assert all(
        not artifact.metadata_json.get("approved", False) for artifact in version_one
    )
    assert all(
        artifact.metadata_json.get("approved") is True for artifact in version_two
    )


def test_reviewer_reject_fails_and_preserves_diagnostics(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    llm = QueueLLM([_specification(), _content(), _review("reject")])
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

    product_root = settings.artifacts_dir / workflow.id / "product"
    assert result.status == "failed"
    assert len(tasks) == 5
    assert tasks[-1].output_json is not None
    assert tasks[-1].output_json["quality_gate"]["decision"] == "reject"
    assert (product_root / "v1").is_dir()
    assert not (product_root / "approved").exists()


def test_maximum_revisions_preserves_three_versions_and_fails(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    llm = QueueLLM(
        [
            _specification(),
            _content(),
            _review("revise"),
            _content(),
            _review("revise"),
            _content(),
            _review("revise"),
        ]
    )
    with SessionLocal() as session:
        coordinator = Coordinator(session, _registry(llm, settings), settings)
        workflow = coordinator.create_workflow(
            goal="Build product",
            workflow_type="product_generation",
            input_data={"concept_package": _concept_package()},
        )
        result = asyncio.run(coordinator.run_workflow(workflow.id))
        artifacts = list(
            session.scalars(
                select(Artifact).where(Artifact.workflow_run_id == workflow.id)
            )
        )

    product_root = settings.artifacts_dir / workflow.id / "product"
    assert result.status == "failed"
    assert "Maximum product revisions exhausted" in (result.error_message or "")
    assert [path.name for path in product_root.iterdir()] == ["v1", "v2", "v3"]
    assert len(artifacts) == 18
    assert not (product_root / "approved").exists()


def _generate(root: Path) -> tuple[Path, ProductSpecification]:
    specification = ProductSpecification.model_validate(_specification())
    ProductPackageService(root).generate(
        workflow_id="quality-workflow",
        task_id="quality-task",
        specification=specification,
        content=ProductContent.model_validate(_content()),
        generated_at=_generated_at(),
        prompt_versions={"product_planner": "v1", "content_builder": "v1"},
        model="gpt-5.6-sol",
        version=1,
    )
    return root / "quality-workflow" / "product" / "v1", specification


def _validator(root: Path) -> ProductPackageValidator:
    return ProductPackageValidator(root, 25 * 1024 * 1024)


def _validate(
    root: Path, specification: ProductSpecification
) -> ProductValidationReport:
    return _validator(root).validate(
        workflow_id="quality-workflow",
        version=1,
        specification=specification,
    )


def _check(report: ProductValidationReport, name: str) -> ValidationCheck:
    return next(check for check in report.checks if check.name == name)


def _review(decision: str, *, score: float = 92) -> dict[str, object]:
    files = [
        "project-tracker.csv",
        "launch-checklist.pdf",
        "quick-start-guide.pdf",
        "marketplace-listing.md",
    ]
    issues: list[dict[str, object]] = []
    required_changes: list[str] = []
    approved_files = files
    rejected_files: list[str] = []
    if decision == "revise":
        issues = [
            {
                "severity": "major",
                "description": "The listing does not enumerate every included file",
                "filename": "marketplace-listing.md",
            }
        ]
        required_changes = ["List every included product file in the description"]
        approved_files = files[:-1]
        rejected_files = [files[-1]]
    elif decision == "reject":
        issues = [
            {
                "severity": "critical",
                "description": "The product does not address the approved concept",
                "filename": None,
            }
        ]
        approved_files = []
        rejected_files = files
    return {
        "decision": decision,
        "overall_score": score,
        "completeness_score": score,
        "usefulness_score": score,
        "clarity_score": score,
        "consistency_score": score,
        "issues": issues,
        "required_changes": required_changes,
        "approved_files": approved_files,
        "rejected_files": rejected_files,
    }

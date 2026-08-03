import json
from pathlib import Path

from app.schemas.opportunity import ConceptPackage

SAFE_COMPONENT_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
)


class ConceptArtifactService:
    def __init__(self, artifacts_root: Path) -> None:
        self.artifacts_root = artifacts_root

    def write(self, workflow_id: str, package: ConceptPackage) -> dict[str, str]:
        safe_workflow_id = self._safe_component(workflow_id)
        output_dir = self.artifacts_root / safe_workflow_id
        output_dir.mkdir(parents=True, exist_ok=True)
        json_path = output_dir / "concept-package.json"
        markdown_path = output_dir / "concept-package.md"
        json_path.write_text(package.model_dump_json(indent=2), encoding="utf-8")
        markdown_path.write_text(self.to_markdown(package), encoding="utf-8")
        return {
            "json": str(json_path),
            "markdown": str(markdown_path),
        }

    @staticmethod
    def _safe_component(value: str) -> str:
        if (
            not value
            or value in {".", ".."}
            or any(character not in SAFE_COMPONENT_CHARACTERS for character in value)
        ):
            raise ValueError("Unsafe workflow ID")
        return value

    @staticmethod
    def to_markdown(package: ConceptPackage) -> str:
        research = package.market_research_summary
        concept = package.product_concept
        review = package.quality_review
        lines = [
            f"# {package.selected_opportunity}",
            "",
            "## Product concept",
            "",
            concept.value_proposition,
            "",
            f"- Target customer: {package.target_customer}",
            f"- Problem solved: {concept.problem_solved}",
            f"- Product format: {package.recommended_product_format}",
            f"- Suggested price: ${package.suggested_price:.2f}",
            f"- Differentiation: {package.differentiation}",
            "",
            "## Included files",
            "",
            *[f"- {item}" for item in package.recommended_included_files],
            "",
            "## Market research summary",
            "",
            f"Niche: {research.niche}",
            "",
            "### Customer problems",
            "",
            *[f"- {item}" for item in research.customer_problems],
            "",
            "### Demand signals",
            "",
            *[f"- {item}" for item in research.demand_signals],
            "",
            "## Risks",
            "",
            *[f"- {item}" for item in package.risks],
            "",
            "## Quality review",
            "",
            f"- Decision: {review.decision}",
            f"- Quality score: {review.quality_score:.1f}/100",
            f"- Confidence: {review.confidence:.2f}",
            "",
            "## Workflow execution",
            "",
            "```json",
            json.dumps(package.workflow_execution_summary.model_dump(), indent=2),
            "```",
            "",
        ]
        return "\n".join(lines)

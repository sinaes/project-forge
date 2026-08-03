import argparse
import asyncio
import json
from pathlib import Path

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.schemas.opportunity import ConceptPackage
from app.services.coordinator import Coordinator, build_application_registry


async def run(concept_path: Path, goal: str | None) -> int:
    settings = get_settings()
    if not settings.openai_api_key:
        raise RuntimeError("Set OPENAI_API_KEY before running a live workflow")
    concept = ConceptPackage.model_validate_json(
        concept_path.read_text(encoding="utf-8")
    )
    workflow_goal = (
        goal or f"Build the approved product: {concept.selected_opportunity}"
    )
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            build_application_registry(settings),
            settings,
        )
        workflow = coordinator.create_workflow(
            goal=workflow_goal,
            workflow_type="product_generation",
            input_data={"concept_package": concept.model_dump(mode="json")},
        )
        completed = await coordinator.run_workflow(workflow.id)
        print(
            json.dumps(
                {
                    "workflow_id": completed.id,
                    "status": completed.status,
                    "error": completed.error_message,
                    "artifacts": completed.metadata_json.get("artifacts", []),
                },
                indent=2,
            )
        )
        return 0 if completed.status == "completed" else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build a product package from an approved Phase 3 concept."
    )
    parser.add_argument("concept_path", type=Path, help="Concept-package JSON path")
    parser.add_argument("--goal", help="Optional workflow goal override")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.concept_path, args.goal)))


if __name__ == "__main__":
    main()

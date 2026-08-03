import argparse
import asyncio
import json

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.coordinator import Coordinator, build_application_registry


async def run(goal: str) -> int:
    settings = get_settings()
    if not settings.openai_api_key:
        raise RuntimeError("Set OPENAI_API_KEY before running a live workflow")
    with SessionLocal() as session:
        coordinator = Coordinator(
            session,
            build_application_registry(settings),
            settings,
        )
        workflow = coordinator.create_workflow(
            goal=goal,
            workflow_type="opportunity_discovery",
        )
        completed = await coordinator.run_workflow(workflow.id)
        print(
            json.dumps(
                {
                    "workflow_id": completed.id,
                    "status": completed.status,
                    "error": completed.error_message,
                    "artifacts": completed.metadata_json.get("artifacts", {}),
                },
                indent=2,
            )
        )
        return 0 if completed.status == "completed" else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a real opportunity-discovery workflow."
    )
    parser.add_argument("goal", help="Digital-product opportunity goal")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.goal)))


if __name__ == "__main__":
    main()

from pathlib import Path

from app.core.config import Settings


def test_configuration_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.app_name == "Project Forge"
    assert settings.app_env == "development"
    assert settings.app_version == "0.7.0"
    assert settings.database_url == "sqlite:///./data/project_forge.db"
    assert settings.artifacts_dir == Path("./artifacts")


def test_configuration_loads_environment(monkeypatch: object) -> None:
    monkeypatch.setenv("APP_ENV", "test")  # type: ignore[attr-defined]
    settings = Settings(_env_file=None)

    assert settings.app_env == "test"


def test_runtime_limit_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.max_tasks_per_workflow == 25
    assert settings.max_agent_attempts == 3
    assert settings.max_workflow_runtime_minutes == 30
    assert settings.max_estimated_cost_per_workflow == 5.0
    assert settings.max_daily_estimated_cost == 25.0
    assert settings.max_tokens_per_workflow == 250000
    assert settings.max_active_workflows == 3
    assert settings.max_artifact_storage_bytes_per_workflow == 104857600
    assert settings.worker_enabled is False
    assert settings.max_opportunity_revisions == 2
    assert settings.max_product_revisions == 2
    assert settings.minimum_product_quality_score == 85
    assert settings.max_product_file_size_bytes == 26214400
    assert settings.openai_model == "gpt-5.6-sol"

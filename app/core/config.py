from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Project Forge"
    app_env: str = "development"
    app_version: str = "0.7.0"
    database_url: str = "sqlite:///./data/project_forge.db"
    openai_api_key: str = Field(default="", repr=False)
    forge_api_key: str = Field(default="", repr=False)
    artifacts_dir: Path = Path("./artifacts")
    log_level: str = "INFO"
    max_tasks_per_workflow: int = Field(default=25, ge=1)
    max_agent_attempts: int = Field(default=3, ge=1)
    max_workflow_runtime_minutes: int = Field(default=30, ge=1)
    max_estimated_cost_per_workflow: float = Field(default=5.0, ge=0)
    max_daily_estimated_cost: float = Field(default=25.0, ge=0)
    max_tokens_per_workflow: int = Field(default=250_000, ge=1)
    max_active_workflows: int = Field(default=3, ge=1)
    max_artifact_storage_bytes_per_workflow: int = Field(
        default=100 * 1024 * 1024,
        ge=1,
    )
    worker_enabled: bool = False
    worker_poll_seconds: float = Field(default=2.0, ge=0.1, le=60)
    worker_batch_size: int = Field(default=1, ge=1, le=20)
    stale_task_minutes: int = Field(default=35, ge=1)
    graceful_shutdown_seconds: int = Field(default=25, ge=1, le=300)
    database_pool_size: int = Field(default=5, ge=1, le=20)
    database_max_overflow: int = Field(default=2, ge=0, le=20)
    max_opportunity_revisions: int = Field(default=2, ge=0, le=10)
    max_product_revisions: int = Field(default=2, ge=0, le=10)
    minimum_product_quality_score: float = Field(default=85, ge=0, le=100)
    max_product_file_size_bytes: int = Field(
        default=25 * 1024 * 1024,
        ge=1,
    )
    openai_model: str = "gpt-5.6-sol"
    openai_reasoning_effort: str = "medium"

    @property
    def data_dir(self) -> Path:
        if self.database_url.startswith("sqlite:///./"):
            return Path(self.database_url.removeprefix("sqlite:///./")).parent
        return Path("./data")

    def ensure_directories(self) -> None:
        if self.database_url.startswith("sqlite"):
            self.data_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

    def validate_production(self) -> None:
        if self.app_env != "production":
            return
        issues: list[str] = []
        if not self.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
            issues.append("DATABASE_URL must use PostgreSQL")
        if not self.forge_api_key:
            issues.append("FORGE_API_KEY must be configured")
        if not self.artifacts_dir.is_absolute():
            issues.append("ARTIFACTS_DIR must be an absolute persistent path")
        if not self.worker_enabled:
            issues.append("WORKER_ENABLED must be true")
        if issues:
            raise ValueError("Invalid production configuration: " + "; ".join(issues))

    @property
    def sqlalchemy_database_url(self) -> str:
        if self.database_url.startswith("postgresql://"):
            return self.database_url.replace(
                "postgresql://",
                "postgresql+psycopg://",
                1,
            )
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()

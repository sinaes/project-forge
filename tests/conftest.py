import os
from collections.abc import Generator
from tempfile import TemporaryDirectory

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

_test_database_directory = TemporaryDirectory(prefix="project-forge-tests-")
_test_database_path = os.path.join(_test_database_directory.name, "runtime.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_test_database_path}"

from app.db.base import Base  # noqa: E402
from app.db.session import SessionLocal, dispose_engine, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models.runtime import (  # noqa: E402
    AgentRun,
    Artifact,
    Task,
    WorkflowRun,
)

os.environ.pop("DATABASE_URL")


@pytest.fixture(autouse=True)
def clean_runtime_tables() -> Generator[None, None, None]:
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        session.execute(delete(Artifact))
        session.execute(delete(AgentRun))
        session.execute(delete(Task))
        session.execute(delete(WorkflowRun))
        session.commit()
    yield


def pytest_sessionfinish() -> None:
    dispose_engine()
    _test_database_directory.cleanup()


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as test_client:
        yield test_client

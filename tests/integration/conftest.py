"""Integration tests against a real PostgreSQL.

Run with ``RUN_DB_TESTS=1`` and ``FALLINBRAIN_DATABASE_URL`` pointing at a disposable
``*_test`` database (``docker compose up -d`` creates ``fallinbrain_test``). The schema is
built with the real migrations; each test runs in a transaction that is rolled back.
"""

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, make_url
from sqlalchemy.orm import Session, sessionmaker

from fallinbrain.admin_cli import alembic_config
from fallinbrain.api.deps import Repositories, sqlalchemy_repositories
from fallinbrain.core.config import Settings, get_settings
from fallinbrain.core.database import get_engine
from fallinbrain.main import create_app


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if os.getenv("RUN_DB_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="set RUN_DB_TESTS=1 with a running PostgreSQL")
    for item in items:
        if "integration" in item.nodeid:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def migrated() -> None:
    database = make_url(get_settings().database_url).database or ""
    if not database.endswith("_test"):
        pytest.exit(f"Refusing to reset '{database}': integration tests need a *_test database.")
    command.downgrade(alembic_config(), "base")
    command.upgrade(alembic_config(), "head")


@pytest.fixture
def connection(migrated: None) -> Iterator[Connection]:
    with get_engine().connect() as conn:
        outer = conn.begin()
        yield conn
        outer.rollback()


@pytest.fixture
def session_factory(connection: Connection) -> Callable[[], Session]:
    """Sessions that commit to savepoints inside the test's outer transaction."""
    return sessionmaker(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
        autoflush=False,
    )


@pytest.fixture
def db(session_factory: Callable[[], Session]) -> Iterator[Session]:
    with session_factory() as session:
        yield session


@pytest.fixture
def repos(db: Session) -> Repositories:
    return sqlalchemy_repositories(db)


@pytest.fixture
def db_client(session_factory: Callable[[], Session]) -> Iterator[TestClient]:
    @contextmanager
    def repositories() -> Iterator[Repositories]:
        with session_factory() as session:
            yield sqlalchemy_repositories(session)

    app: FastAPI = create_app(
        Settings(environment="test", public_url="https://testserver"), repositories
    )
    with TestClient(app, base_url="https://testserver") as client:
        yield client

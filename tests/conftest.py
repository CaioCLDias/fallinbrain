from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fallinbrain.api.deps import Repositories, access_service
from fallinbrain.core.config import Settings
from fallinbrain.domain.memory import CapturePolicy
from fallinbrain.main import create_app
from tests.fakes import FakeStore

TokenFactory = Callable[..., dict[str, str]]


@pytest.fixture
def store() -> FakeStore:
    store = FakeStore()
    store.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    store.vaults.add("work", "Work", CapturePolicy.REVIEW, ("acme",))
    return store


TEST_SETTINGS = Settings(environment="test", public_url="https://testserver")


@pytest.fixture
def app(store: FakeStore) -> FastAPI:
    @contextmanager
    def repositories() -> Iterator[Repositories]:
        yield store.repositories()

    return create_app(TEST_SETTINGS, repositories)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url="https://testserver") as test_client:
        yield test_client


@pytest.fixture
def auth(store: FakeStore) -> TokenFactory:
    """Issue a token with the given scopes and return the Authorization header for it."""

    def make(*scopes: str) -> dict[str, str]:
        issued = access_service(store.repositories()).issue("test", list(scopes), issued_by=None)
        return {"Authorization": f"Bearer {issued.token}"}

    return make

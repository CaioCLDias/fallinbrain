"""Service rules not reachable through the API schemas (which validate first)."""

import pytest

from fallinbrain.api.deps import access_service, vault_service
from fallinbrain.core.errors import InvalidInputError
from fallinbrain.domain.memory import CapturePolicy
from tests.fakes import FakeStore


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.mark.parametrize("name", ["", "   ", "x" * 101])
def test_credential_name_limits(store: FakeStore, name: str) -> None:
    with pytest.raises(InvalidInputError):
        access_service(store.repositories()).issue(name, ["admin"], issued_by=None)


def test_credential_needs_scopes(store: FakeStore) -> None:
    with pytest.raises(InvalidInputError):
        access_service(store.repositories()).issue("x", [], issued_by=None)


def test_denylist_size_limit(store: FakeStore) -> None:
    terms = [f"term-{i}" for i in range(201)]

    with pytest.raises(InvalidInputError):
        vault_service(store.repositories()).create_vault(
            None, "big", "Big", CapturePolicy.REVIEW, terms
        )


def test_bootstrap_writes_are_audited_without_a_credential(store: FakeStore) -> None:
    vault_service(store.repositories()).create_vault(None, "personal", "P", CapturePolicy.AUTO)

    assert store.audit.events[-1].credential_id is None
    assert store.tx.commits == 1

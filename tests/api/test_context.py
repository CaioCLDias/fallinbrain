from fastapi.testclient import TestClient

from tests.api.test_memories import save
from tests.conftest import TokenFactory
from tests.fakes import FakeStore


def _project(store: FakeStore) -> None:
    vault = store.vaults.get_by_key("personal")
    assert vault is not None
    store.projects.add(vault.id, "brain", "Brain", ("github.com/owner/brain",))


def test_context_needs_a_token(client: TestClient) -> None:
    assert client.get("/v1/context").status_code == 401


def test_context_renders_the_project_briefing(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    _project(store)
    headers = auth("vault:personal:read", "vault:personal:write")
    save(client, headers, project="brain", title="Brain decision")
    save(client, headers, title="Unrelated note")

    response = client.get(
        "/v1/context",
        params={"git_remote": "https://github.com/Owner/Brain.git", "vault": "personal"},
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["memories"] == 1
    assert "<fallinbrain-memories" in body["text"]
    assert 'project="brain"' in body["text"]
    assert "Unrelated note" not in body["text"]


def test_context_without_memories_and_out_of_scope(client: TestClient, auth: TokenFactory) -> None:
    headers = auth("vault:personal:read")
    empty = client.get("/v1/context", headers=headers).json()
    assert empty == {"text": "No memories found.", "memories": 0}
    assert client.get("/v1/context", params={"vault": "work"}, headers=headers).status_code == 404
    assert client.get("/v1/context", params={"max_chars": 10}, headers=headers).status_code == 422


def test_save_finds_the_project_by_git_remote(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    _project(store)
    headers = auth("vault:personal:read", "vault:personal:write")

    known = save(client, headers, git_remote="git@github.com:owner/brain.git")
    unknown = save(client, headers, git_remote="git@github.com:owner/other.git")
    explicit = save(client, headers, project="brain", git_remote="git@github.com:x/y.git")

    assert known["project"] == "brain"
    assert unknown["project"] is None
    assert explicit["project"] == "brain"

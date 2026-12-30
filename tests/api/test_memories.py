from typing import Any

from fastapi.testclient import TestClient

from fallinbrain.domain.access import AuditAction
from fallinbrain.services.memories import DedupePolicy
from tests import fake_secrets
from tests.conftest import TokenFactory
from tests.fakes import FakeEmbedder, FakeStore

READ_WRITE = ("vault:personal:read", "vault:personal:write")


def memory_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "kind": "decision",
        "title": "Use Postgres full-text search first",
        "body": "pgvector comes in phase 4; FTS covers phase 1.",
        "tags": ["search"],
        "source": {"client": "claude-code", "session_hash": "abc123"},
    }
    return body | overrides


def save(
    client: TestClient, headers: dict[str, str], vault: str = "personal", **overrides: Any
) -> dict[str, Any]:
    response = client.post(
        f"/v1/vaults/{vault}/memories", json=memory_body(**overrides), headers=headers
    )
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def test_save_and_get_in_auto_vault(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)

    saved = save(client, headers)
    fetched = client.get(f"/v1/vaults/personal/memories/{saved['id']}", headers=headers)

    assert saved["status"] == "active"
    assert saved["vault"] == "personal"
    assert saved["source"]["client"] == "claude-code"
    assert "session_hash" not in saved["source"]
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "Use Postgres full-text search first"


def test_review_vault_holds_memories_until_accepted(client: TestClient, auth: TokenFactory) -> None:
    writer = auth("vault:work:write", "vault:work:read")
    reviewer = auth("vault:work:review", "vault:work:read")

    saved = save(client, writer, vault="work")
    active_before = client.get("/v1/vaults/work/memories", headers=writer).json()
    pending = client.get("/v1/vaults/work/memories?status=pending_review", headers=writer).json()
    denied = client.post(f"/v1/vaults/work/memories/{saved['id']}/accept", headers=writer)
    accepted = client.post(f"/v1/vaults/work/memories/{saved['id']}/accept", headers=reviewer)
    again = client.post(f"/v1/vaults/work/memories/{saved['id']}/accept", headers=reviewer)

    assert saved["status"] == "pending_review"
    assert active_before == []
    assert [m["id"] for m in pending] == [saved["id"]]
    assert denied.status_code == 404
    assert accepted.json()["status"] == "active"
    assert again.json()["error"]["code"] == "memory_not_pending"


def test_editing_an_accepted_memory_sends_it_back_to_review(
    client: TestClient, auth: TokenFactory
) -> None:
    writer = auth("vault:work:write")
    reviewer = auth("vault:work:review")
    saved = save(client, writer, vault="work")
    client.post(f"/v1/vaults/work/memories/{saved['id']}/accept", headers=reviewer)

    edited = client.patch(
        f"/v1/vaults/work/memories/{saved['id']}", json={"body": "Changed."}, headers=writer
    )

    assert edited.json()["status"] == "pending_review"


def test_secret_is_rejected_and_audited(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    headers = auth(*READ_WRITE)

    response = client.post(
        "/v1/vaults/personal/memories",
        json=memory_body(body=f"Token is {fake_secrets.GITHUB_TOKEN}"),
        headers=headers,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "secret_detected"
    assert fake_secrets.GITHUB_TOKEN not in response.text
    assert store.memories.rows == {}
    assert store.audit.events[-1].action is AuditAction.REJECTED_WRITE


def test_secret_in_tags_or_title_is_rejected(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)

    in_title = client.post(
        "/v1/vaults/personal/memories",
        json=memory_body(title=fake_secrets.AWS_ACCESS_KEY),
        headers=headers,
    )

    assert in_title.json()["error"]["code"] == "secret_detected"


def test_denylisted_term_is_rejected_without_echoing_it(
    client: TestClient, auth: TokenFactory
) -> None:
    response = client.post(
        "/v1/vaults/work/memories",
        json=memory_body(body="The ACME billing service uses Kafka."),
        headers=auth("vault:work:write"),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "denylisted_term"
    assert "acme" not in response.text.lower()


def test_update_rescans_content(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    saved = save(client, headers)

    response = client.patch(
        f"/v1/vaults/personal/memories/{saved['id']}",
        json={"body": fake_secrets.PASSWORD_ASSIGNMENT},
        headers=headers,
    )

    assert response.json()["error"]["code"] == "secret_detected"


def test_search_filters_by_text_project_and_kind(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    client.post(
        "/v1/vaults/personal/projects",
        json={"key": "portfolio", "name": "Portfolio"},
        headers=headers,
    )
    in_project = save(client, headers, project="portfolio", kind="solution", title="Fix Caddy TLS")
    save(client, headers, title="Unrelated preference", kind="preference", body="Dark theme.")

    by_text = client.get("/v1/vaults/personal/memories?q=caddy", headers=headers).json()
    by_project = client.get(
        "/v1/vaults/personal/memories?project=portfolio", headers=headers
    ).json()
    by_kind = client.get("/v1/vaults/personal/memories?kind=preference", headers=headers).json()
    paged = client.get("/v1/vaults/personal/memories?limit=1&offset=1", headers=headers).json()

    assert [m["id"] for m in by_text] == [in_project["id"]]
    assert by_project[0]["project"] == "portfolio"
    assert [m["kind"] for m in by_kind] == ["preference"]
    assert len(paged) == 1


def test_move_and_detach_project(client: TestClient, auth: TokenFactory) -> None:
    headers = auth(*READ_WRITE)
    client.post(
        "/v1/vaults/personal/projects", json={"key": "brain", "name": "Brain"}, headers=headers
    )
    saved = save(client, headers)
    url = f"/v1/vaults/personal/memories/{saved['id']}"

    moved = client.patch(url, json={"project": "brain", "tags": ["moved"]}, headers=headers).json()
    detached = client.patch(url, json={"project": ""}, headers=headers).json()
    unknown = client.patch(url, json={"project": "nope"}, headers=headers)

    assert moved["project"] == "brain" and moved["tags"] == ["moved"]
    assert detached["project"] is None
    assert unknown.json()["error"]["code"] == "not_found"


def test_forget_wipes_content_and_blocks_changes(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    headers = auth(*READ_WRITE, "vault:personal:review")
    saved = save(client, headers)
    url = f"/v1/vaults/personal/memories/{saved['id']}"

    forgotten = client.delete(url, headers=headers)
    twice = client.delete(url, headers=headers)
    fetched = client.get(url, headers=headers).json()
    edit = client.patch(url, json={"title": "again"}, headers=headers)
    accept = client.post(f"{url}/accept", headers=headers)

    assert forgotten.status_code == twice.status_code == 204
    assert fetched["status"] == "forgotten"
    assert fetched["title"] is None and fetched["body"] is None and fetched["tags"] == []
    assert edit.json()["error"]["code"] == "memory_forgotten"
    assert accept.json()["error"]["code"] == "memory_forgotten"
    forget_events = [e for e in store.audit.events if e.action is AuditAction.FORGET]
    assert len(forget_events) == 1


def test_write_only_token_cannot_read_back(client: TestClient, auth: TokenFactory) -> None:
    writer = auth("vault:personal:write")
    saved = save(client, writer)

    assert (
        client.get(f"/v1/vaults/personal/memories/{saved['id']}", headers=writer).status_code == 404
    )
    assert client.get("/v1/vaults/personal/memories", headers=writer).status_code == 404


def test_other_vaults_look_absent(client: TestClient, auth: TokenFactory) -> None:
    personal = auth(*READ_WRITE)
    work_writer = auth("vault:work:write")
    saved = save(client, work_writer, vault="work")

    cross = client.get(f"/v1/vaults/work/memories/{saved['id']}", headers=personal)
    wrong_vault = client.get(f"/v1/vaults/personal/memories/{saved['id']}", headers=personal)
    missing = client.get("/v1/vaults/nope/memories", headers=personal)

    assert cross.status_code == wrong_vault.status_code == missing.status_code == 404


def test_reads_and_searches_are_audited_without_content(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    headers = auth(*READ_WRITE)
    saved = save(client, headers)
    client.get(f"/v1/vaults/personal/memories/{saved['id']}", headers=headers)
    client.get("/v1/vaults/personal/memories?q=postgres", headers=headers)

    actions = [event.action for event in store.audit.events]

    assert AuditAction.READ in actions and AuditAction.SEARCH in actions
    assert all("postgres" not in repr(event).lower() for event in store.audit.events)


def test_invalid_body_is_rejected_without_echoing_values(
    client: TestClient, auth: TokenFactory
) -> None:
    response = client.post(
        "/v1/vaults/personal/memories",
        json=memory_body(kind="rumour", title=fake_secrets.GITHUB_TOKEN),
        headers=auth(*READ_WRITE),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert fake_secrets.GITHUB_TOKEN not in response.text


def test_domain_limits_surface_as_invalid_input(client: TestClient, auth: TokenFactory) -> None:
    response = client.post(
        "/v1/vaults/personal/memories",
        json=memory_body(tags=["x" * 51]),
        headers=auth(*READ_WRITE),
    )

    assert response.json()["error"]["code"] == "invalid_input"


def test_save_reports_duplicates_and_supersedes(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    store.embedder = FakeEmbedder()
    store.dedupe = DedupePolicy(duplicate=0.97, supersede=0.6)
    headers = auth(*READ_WRITE)
    first = save(client, headers)

    again = client.post("/v1/vaults/personal/memories", json=memory_body(), headers=headers)
    newer = client.post(
        "/v1/vaults/personal/memories",
        json=memory_body(body="pgvector arrived in phase 4; FTS still covers exact words."),
        headers=headers,
    )
    listed = client.get("/v1/vaults/personal/memories", headers=headers).json()

    assert first["outcome"] == "created" and first["related"] is None
    assert again.status_code == 200
    assert again.json()["outcome"] == "duplicate"
    assert again.json()["id"] == first["id"]
    assert newer.status_code == 201
    assert newer.json()["outcome"] == "superseded"
    assert newer.json()["related"] == first["id"]
    assert newer.json()["supersedes"] == first["id"]
    assert [m["id"] for m in listed] == [newer.json()["id"]]

from fastapi.testclient import TestClient

from tests.conftest import TokenFactory
from tests.fakes import FakeStore


def test_requests_without_valid_token_are_unauthenticated(client: TestClient) -> None:
    missing = client.get("/v1/vaults")
    wrong = client.get("/v1/vaults", headers={"Authorization": "Bearer fb_nope"})

    assert missing.status_code == wrong.status_code == 401
    assert missing.json()["error"]["code"] == "unauthenticated"
    assert missing.headers["WWW-Authenticate"] == "Bearer"


def test_vault_list_shows_only_scoped_vaults(client: TestClient, auth: TokenFactory) -> None:
    personal = client.get("/v1/vaults", headers=auth("vault:personal:read")).json()
    admin = client.get("/v1/vaults", headers=auth("admin")).json()

    assert [v["key"] for v in personal] == ["personal"]
    assert [v["key"] for v in admin] == ["personal", "work"]


def test_vault_details_hide_denylist_terms(client: TestClient, auth: TokenFactory) -> None:
    vault = client.get("/v1/vaults/work", headers=auth("vault:work:write")).json()
    hidden = client.get("/v1/vaults/work", headers=auth("vault:personal:read"))
    admin_missing = client.get("/v1/vaults/nope", headers=auth("admin"))

    assert vault == {"key": "work", "name": "Work", "policy": "review", "denylist_size": 1}
    assert hidden.status_code == admin_missing.status_code == 404


def test_admin_creates_and_updates_vaults(client: TestClient, auth: TokenFactory) -> None:
    admin = auth("admin")

    created = client.post(
        "/v1/vaults",
        json={"key": "client-a", "name": "Client A", "denylist": ["x", "x", " "]},
        headers=admin,
    )
    duplicate = client.post(
        "/v1/vaults", json={"key": "client-a", "name": "Client A"}, headers=admin
    )
    updated = client.patch(
        "/v1/vaults/client-a",
        json={"name": "Client A work", "policy": "auto", "denylist": []},
        headers=admin,
    )
    missing = client.patch("/v1/vaults/nope", json={"name": "x"}, headers=admin)

    assert created.status_code == 201
    assert created.json() == {
        "key": "client-a",
        "name": "Client A",
        "policy": "review",
        "denylist_size": 1,
    }
    assert duplicate.json()["error"]["code"] == "vault_exists"
    assert updated.json() == {
        "key": "client-a",
        "name": "Client A work",
        "policy": "auto",
        "denylist_size": 0,
    }
    assert missing.status_code == 404


def test_vault_management_needs_admin(client: TestClient, auth: TokenFactory) -> None:
    headers = auth("vault:personal:write")

    create = client.post("/v1/vaults", json={"key": "x", "name": "X"}, headers=headers)
    update = client.patch("/v1/vaults/personal", json={"name": "X"}, headers=headers)

    assert create.status_code == update.status_code == 403
    assert create.json()["error"]["code"] == "forbidden"


def test_invalid_vault_key_and_name(client: TestClient, auth: TokenFactory) -> None:
    admin = auth("admin")

    bad_key = client.post("/v1/vaults", json={"key": "Bad Key", "name": "X"}, headers=admin)
    blank_name = client.post("/v1/vaults", json={"key": "ok", "name": "   "}, headers=admin)

    assert bad_key.json()["error"]["code"] == blank_name.json()["error"]["code"] == "invalid_input"


def test_projects(client: TestClient, auth: TokenFactory) -> None:
    writer = auth("vault:personal:write")
    reader = auth("vault:personal:read")

    created = client.post(
        "/v1/vaults/personal/projects",
        json={
            "key": "fallinbrain",
            "name": "fallinbrain",
            "git_remotes": ["git@github.com:CaioCLDias/fallinbrain.git", " "],
        },
        headers=writer,
    )
    duplicate = client.post(
        "/v1/vaults/personal/projects", json={"key": "fallinbrain", "name": "x"}, headers=writer
    )
    read_only = client.post(
        "/v1/vaults/personal/projects", json={"key": "other", "name": "x"}, headers=reader
    )
    listed = client.get("/v1/vaults/personal/projects", headers=reader).json()

    assert created.status_code == 201
    assert created.json()["git_remotes"] == ["github.com/caiocldias/fallinbrain"]
    assert duplicate.json()["error"]["code"] == "project_exists"
    assert read_only.status_code == 404
    assert [p["key"] for p in listed] == ["fallinbrain"]


def test_credentials_lifecycle(client: TestClient, auth: TokenFactory, store: FakeStore) -> None:
    admin = auth("admin")

    issued = client.post(
        "/v1/credentials",
        json={"name": "laptop", "scopes": ["vault:personal:read"]},
        headers=admin,
    ).json()
    new_headers = {"Authorization": f"Bearer {issued['token']}"}
    works = client.get("/v1/vaults", headers=new_headers)
    listed = client.get("/v1/credentials", headers=admin).json()
    revoked = client.delete(f"/v1/credentials/{issued['id']}", headers=admin).json()
    revoked_again = client.delete(f"/v1/credentials/{issued['id']}", headers=admin)
    after = client.get("/v1/vaults", headers=new_headers)

    assert issued["token"].startswith(issued["token_prefix"])
    assert works.status_code == 200
    assert all("token" not in credential for credential in listed)
    assert any(c["last_used_at"] for c in listed if c["id"] == issued["id"])
    assert revoked["revoked_at"] is not None
    assert revoked_again.status_code == 200
    assert after.status_code == 401
    assert issued["token"] not in repr(store.credentials.rows)


def test_credential_errors(client: TestClient, auth: TokenFactory) -> None:
    admin = auth("admin")
    reader = auth("vault:personal:read")

    unknown_scope = client.post(
        "/v1/credentials", json={"name": "x", "scopes": ["root"]}, headers=admin
    )
    no_scopes = client.post("/v1/credentials", json={"name": "x", "scopes": []}, headers=admin)
    not_admin = client.get("/v1/credentials", headers=reader)
    missing = client.delete("/v1/credentials/00000000-0000-0000-0000-000000000000", headers=admin)

    assert unknown_scope.json()["error"]["code"] == "invalid_input"
    assert no_scopes.json()["error"]["code"] == "validation_error"
    assert not_admin.status_code == 403
    assert missing.status_code == 404

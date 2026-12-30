"""End-to-end flows over real PostgreSQL: CLI bootstrap, REST, full-text search, audit."""

from collections.abc import Callable

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from fallinbrain import admin_cli
from fallinbrain.admin_cli import alembic_config
from fallinbrain.api.deps import Repositories
from fallinbrain.domain.access import AuditAction
from fallinbrain.domain.memory import CapturePolicy
from fallinbrain.models import AuditEventRow, CredentialRow, MemoryRow
from tests import fake_secrets


@pytest.fixture
def cli(
    session_factory: Callable[[], Session], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[int, str]]:
    monkeypatch.setattr(admin_cli, "get_session_factory", lambda: session_factory)

    def run(*argv: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
        code = admin_cli.main(list(argv))
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return run


def bootstrap_token(
    cli: Callable[..., tuple[int, str]], capsys: pytest.CaptureFixture[str], *scopes: str
) -> dict[str, str]:
    args = [arg for scope in scopes for arg in ("--scope", scope)]
    code, output = cli("issue-token", "test", *args, capsys=capsys)
    assert code == 0, output
    token = next(line for line in output.splitlines() if line.startswith("fb_"))
    return {"Authorization": f"Bearer {token}"}


def test_cli_bootstrap_then_rest_flow(
    cli: Callable[..., tuple[int, str]],
    capsys: pytest.CaptureFixture[str],
    db_client: TestClient,
    db: Session,
) -> None:
    code, output = cli("create-vault", "personal", "Personal", "--policy", "auto", capsys=capsys)
    assert code == 0 and "personal" in output
    duplicate, error = cli("create-vault", "personal", "Again", capsys=capsys)
    assert duplicate == 1 and "vault_exists" in error

    headers = bootstrap_token(
        cli, capsys, "vault:personal:read", "vault:personal:write", "vault:personal:review"
    )
    project = db_client.post(
        "/v1/vaults/personal/projects",
        json={"key": "portfolio", "name": "Portfolio", "git_remotes": ["git@github.com:a/b.git"]},
        headers=headers,
    )
    assert project.status_code == 201

    saved = db_client.post(
        "/v1/vaults/personal/memories",
        json={
            "kind": "solution",
            "title": "Caddy certificates behind Cloudflare",
            "body": "Use the DNS challenge; the HTTP challenge fails behind the proxy.",
            "tags": ["caddy", "tls"],
            "project": "portfolio",
            "source": {"client": "claude-code", "session_hash": "h1"},
        },
        headers=headers,
    )
    assert saved.status_code == 201, saved.text
    memory_id = saved.json()["id"]

    stemmed = db_client.get("/v1/vaults/personal/memories?q=challenges", headers=headers).json()
    by_tag = db_client.get("/v1/vaults/personal/memories?q=tls", headers=headers).json()
    no_hit = db_client.get("/v1/vaults/personal/memories?q=kubernetes", headers=headers).json()
    filtered = db_client.get(
        "/v1/vaults/personal/memories?project=portfolio&kind=solution", headers=headers
    ).json()
    assert [m["id"] for m in stemmed] == [m["id"] for m in by_tag] == [memory_id]
    assert no_hit == []
    assert filtered[0]["project"] == "portfolio"

    edited = db_client.patch(
        f"/v1/vaults/personal/memories/{memory_id}",
        json={"title": "Caddy TLS behind Cloudflare", "project": ""},
        headers=headers,
    ).json()
    assert edited["title"] == "Caddy TLS behind Cloudflare" and edited["project"] is None

    rejected = db_client.post(
        "/v1/vaults/personal/memories",
        json={
            "kind": "fact",
            "title": "Database",
            "body": f"Connect with {fake_secrets.URL_WITH_PASSWORD}",
            "source": {"client": "claude-code"},
        },
        headers=headers,
    )
    assert rejected.json()["error"]["code"] == "secret_detected"

    assert (
        db_client.delete(f"/v1/vaults/personal/memories/{memory_id}", headers=headers).status_code
        == 204
    )
    row = db.get_one(MemoryRow, memory_id)
    db.refresh(row)
    assert (row.title, row.body, row.tags, row.search_text) == (None, None, [], "")
    after_forget = db_client.get("/v1/vaults/personal/memories?q=caddy", headers=headers).json()
    assert after_forget == []

    actions = set(db.scalars(select(AuditEventRow.action)))
    assert {
        AuditAction.CREATE_VAULT,
        AuditAction.CREATE_CREDENTIAL,
        AuditAction.CREATE_PROJECT,
        AuditAction.WRITE,
        AuditAction.SEARCH,
        AuditAction.UPDATE,
        AuditAction.REJECTED_WRITE,
        AuditAction.FORGET,
    } <= actions


def test_review_vault_and_credential_admin_over_postgres(
    cli: Callable[..., tuple[int, str]],
    capsys: pytest.CaptureFixture[str],
    db_client: TestClient,
    db: Session,
) -> None:
    cli("create-vault", "work", "Work", "--deny", "acme", capsys=capsys)
    admin = bootstrap_token(cli, capsys, "admin")

    issued = db_client.post(
        "/v1/credentials",
        json={"name": "hook", "scopes": ["vault:work:write", "vault:work:review"]},
        headers=admin,
    ).json()
    hook = {"Authorization": f"Bearer {issued['token']}"}
    vaults = db_client.get("/v1/vaults", headers=admin).json()
    updated = db_client.patch(
        "/v1/vaults/work", json={"denylist": ["acme", "globex"]}, headers=admin
    ).json()

    pending = db_client.post(
        "/v1/vaults/work/memories",
        json={
            "kind": "fact",
            "title": "Queue",
            "body": "Jobs use Kafka.",
            "source": {"client": "x"},
        },
        headers=hook,
    ).json()
    denied = db_client.post(
        "/v1/vaults/work/memories",
        json={
            "kind": "fact",
            "title": "Client",
            "body": "Globex runs it.",
            "source": {"client": "x"},
        },
        headers=hook,
    ).json()
    accepted = db_client.post(
        f"/v1/vaults/work/memories/{pending['id']}/accept", headers=hook
    ).json()
    listed = db_client.get("/v1/credentials", headers=admin).json()
    revoked = db_client.delete(f"/v1/credentials/{issued['id']}", headers=admin).json()

    assert [v["key"] for v in vaults] == ["work"]
    assert updated["denylist_size"] == 2
    assert pending["status"] == "pending_review"
    assert denied["error"]["code"] == "denylisted_term"
    assert accepted["status"] == "active"
    assert {c["name"] for c in listed} == {"test", "hook"}
    assert revoked["revoked_at"] is not None
    assert db_client.get("/v1/vaults", headers=hook).status_code == 401
    assert db.scalar(select(func.count()).select_from(CredentialRow)) == 2
    stored_hashes = set(db.scalars(select(CredentialRow.token_hash)))
    assert issued["token"] not in stored_hashes


def test_migrate_command_is_idempotent(
    cli: Callable[..., tuple[int, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = cli("migrate", capsys=capsys)

    assert code == 0 and "latest migration" in output


def test_models_match_migrations(migrated: None) -> None:
    """Fails when a model changes without an Alembic migration."""
    command.check(alembic_config())


def test_find_projects_by_remote(repos: Repositories) -> None:
    personal = repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
    work = repos.vaults.add("work", "Work", CapturePolicy.REVIEW, ())
    repos.projects.add(personal.id, "brain", "Brain", ("github.com/owner/brain",))
    repos.projects.add(work.id, "brain", "Brain", ("github.com/owner/brain", "gitlab.com/x/y"))

    both = repos.projects.find_by_remote([personal.id, work.id], "github.com/owner/brain")
    only_personal = repos.projects.find_by_remote([personal.id], "github.com/owner/brain")

    assert [p.vault_id for p in both] == [personal.id, work.id]
    assert len(only_personal) == 1
    assert repos.projects.find_by_remote([personal.id], "gitlab.com/x/y") == []
    assert repos.projects.find_by_remote([], "github.com/owner/brain") == []

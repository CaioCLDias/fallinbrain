"""OAuth over real PostgreSQL: registration, consent, tokens, rotation, replay and pruning."""

from collections.abc import Callable
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from fallinbrain import admin_cli
from fallinbrain.api.deps import access_service, oauth_service, sqlalchemy_repositories
from fallinbrain.domain.memory import CapturePolicy
from tests.api.test_oauth import code_from, consent, exchange, refresh, start
from tests.conftest import TEST_SETTINGS


def test_oauth_flow_over_postgres(
    db_client: TestClient, session_factory: Callable[[], Session]
) -> None:
    with session_factory() as session:
        repos = sqlalchemy_repositories(session)
        repos.vaults.add("personal", "Personal", CapturePolicy.AUTO, ())
        owner = access_service(repos).issue(
            "owner", ["vault:personal:read", "vault:personal:write"], issued_by=None
        )

    flow = start(db_client)
    code = code_from(consent(db_client, flow, owner.token))["code"]
    tokens = exchange(db_client, flow, code).json()
    replay = exchange(db_client, flow, code)
    ready = db_client.get("/readyz")

    assert replay.status_code == 400  # and the grant is revoked
    assert refresh(db_client, flow, tokens["refresh_token"]).status_code == 400

    second = start(db_client, state="s-2")
    params = code_from(consent(db_client, second, owner.token, ("vault:personal:write",)))
    pair = exchange(db_client, second, params["code"]).json()
    rotated = refresh(db_client, second, pair["refresh_token"])

    with session_factory() as session:
        service = oauth_service(sqlalchemy_repositories(session), TEST_SETTINGS)
        granted = service.verify(rotated.json()["access_token"])
        old = service.verify(pair["access_token"])
        removed = service._oauth.delete_expired(
            session.execute(text("select now()")).scalar_one() + timedelta(days=60)
        )

    assert ready.status_code == 200 and ready.json()["status"] == "ok"
    assert params["state"] == "s-2"
    assert rotated.status_code == 200
    assert granted is not None and granted.scopes == frozenset({"vault:personal:write"})
    assert old is not None  # rotation retires the refresh token, not the live access token
    assert removed >= 4


def test_prune_command(
    session_factory: Callable[[], Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(admin_cli, "get_session_factory", lambda: session_factory)

    code = admin_cli.main(["prune"])
    output = capsys.readouterr().out

    assert code == 0
    assert output.startswith("Removed ")

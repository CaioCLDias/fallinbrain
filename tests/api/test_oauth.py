"""OAuth 2.1 for remote MCP clients, end to end through the app (fake repositories)."""

import base64
import hashlib
import json
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import TextContent

from fallinbrain.api.deps import oauth_policy
from fallinbrain.core.errors import InvalidGrantError
from fallinbrain.core.security import Sha256TokenIssuer
from fallinbrain.domain.access import AuditAction
from fallinbrain.domain.oauth import GRANT_TOKEN_PREFIX
from fallinbrain.services.oauth import OAuthDependencies, OAuthService
from tests.conftest import TEST_SETTINGS, TokenFactory
from tests.fakes import FakeStore

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
RESOURCE = "https://testserver/mcp"
OWNER_SCOPES = ("admin", "vault:personal:read", "vault:personal:write", "vault:work:read")


@dataclass
class Flow:
    client_id: str
    verifier: str
    location: str = ""

    @property
    def challenge(self) -> str:
        digest = hashlib.sha256(self.verifier.encode()).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def register(client: TestClient, redirect: str = REDIRECT, **extra: Any) -> dict[str, Any]:
    body = {
        "client_name": "Claude",
        "redirect_uris": [redirect],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    } | extra
    response = client.post("/register", json=body)
    result: dict[str, Any] = {"status": response.status_code, **response.json()}
    return result


def start(client: TestClient, resource: str = RESOURCE, state: str = "s-1") -> Flow:
    flow = Flow(register(client)["client_id"], secrets.token_urlsafe(48))
    response = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": flow.client_id,
            "redirect_uri": REDIRECT,
            "code_challenge": flow.challenge,
            "code_challenge_method": "S256",
            "state": state,
            "resource": resource,
            "scope": "memory",
        },
        follow_redirects=False,
    )
    flow.location = response.headers.get("location", "")
    return flow


def request_id(flow: Flow) -> str:
    return parse_qs(urlsplit(flow.location).query)["request"][0]


def owner_token(auth: TokenFactory, *scopes: str) -> str:
    return auth(*(scopes or OWNER_SCOPES))["Authorization"].removeprefix("Bearer ")


def consent(
    client: TestClient, flow: Flow, token: str, scopes: tuple[str, ...] = ("vault:personal:read",)
) -> httpx2.Response:
    rid = request_id(flow)
    login = client.post(
        "/oauth/consent/login", data={"request": rid, "token": token}, follow_redirects=False
    )
    assert login.status_code == 200, login.text
    return client.post(
        "/oauth/consent/approve",
        data={"request": rid, "scope": list(scopes)},
        follow_redirects=False,
    )


def code_from(response: httpx2.Response) -> dict[str, str]:
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith(REDIRECT)
    return {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}


def exchange(client: TestClient, flow: Flow, code: str) -> httpx2.Response:
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": flow.client_id,
            "code_verifier": flow.verifier,
            "resource": RESOURCE,
        },
    )


def refresh(client: TestClient, flow: Flow, token: str) -> httpx2.Response:
    return client.post(
        "/token",
        data={"grant_type": "refresh_token", "refresh_token": token, "client_id": flow.client_id},
    )


def authorized(client: TestClient, auth: TokenFactory, *scopes: str) -> tuple[Flow, dict[str, Any]]:
    flow = start(client)
    params = code_from(consent(client, flow, owner_token(auth), scopes or ("vault:personal:read",)))
    tokens = exchange(client, flow, params["code"])
    assert tokens.status_code == 200, tokens.text
    result: dict[str, Any] = tokens.json()
    return flow, result


def test_metadata_advertises_the_server_without_vault_names(client: TestClient) -> None:
    server = client.get("/.well-known/oauth-authorization-server").json()
    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()

    assert server["issuer"].rstrip("/") == "https://testserver"
    assert server["registration_endpoint"] == "https://testserver/register"
    assert "S256" in server["code_challenge_methods_supported"]
    assert server["revocation_endpoint"] == "https://testserver/revoke"
    assert resource["resource"] == RESOURCE
    assert resource["scopes_supported"] == ["memory"]
    assert "personal" not in json.dumps([server, resource])


def test_full_flow_issues_scoped_tokens(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    flow = start(client)
    page = client.get(flow.location.removeprefix("https://testserver"))
    rid = request_id(flow)
    login = client.post("/oauth/consent/login", data={"request": rid, "token": owner_token(auth)})
    approved = client.post(
        "/oauth/consent/approve",
        data={"request": rid, "scope": ["vault:personal:read", "vault:personal:write", "admin"]},
        follow_redirects=False,
    )
    params = code_from(approved)
    tokens = exchange(client, flow, params["code"]).json()

    assert page.status_code == 200
    assert "Connect Claude" in page.text and "claude.ai" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "https://claude.ai" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert "vault:personal:write" in login.text and "admin" not in login.text
    assert "fb_consent" in login.headers["set-cookie"]
    assert "httponly" in login.headers["set-cookie"].lower()
    assert "samesite=strict" in login.headers["set-cookie"].lower()
    assert params["state"] == "s-1"
    assert params["code"].startswith("fbc_")
    assert tokens["token_type"].lower() == "bearer"
    assert tokens["expires_in"] == 3600
    assert set(tokens["scope"].split()) == {"vault:personal:read", "vault:personal:write"}
    grant = next(c for c in store.credentials.list() if c.name == "OAuth: Claude")
    assert grant.token_prefix == GRANT_TOKEN_PREFIX
    assert grant.scopes == frozenset({"vault:personal:read", "vault:personal:write"})
    assert AuditAction.CREATE_CREDENTIAL in [event.action for event in store.audit.events]


def test_code_is_single_use_and_replay_revokes_the_grant(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    flow = start(client)
    code = code_from(consent(client, flow, owner_token(auth)))["code"]

    first = exchange(client, flow, code)
    second = exchange(client, flow, code)

    assert first.status_code == 200
    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"
    grant = next(c for c in store.credentials.list() if c.name == "OAuth: Claude")
    assert grant.is_revoked


def test_pkce_and_redirect_are_checked(client: TestClient, auth: TokenFactory) -> None:
    flow = start(client)
    code = code_from(consent(client, flow, owner_token(auth)))["code"]

    wrong = exchange(client, replace(flow, verifier="x" * 50), code)

    assert wrong.status_code == 400
    assert wrong.json()["error"] == "invalid_grant"


def test_refresh_rotates_and_reuse_revokes(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    flow, tokens = authorized(client, auth)

    rotated = refresh(client, flow, tokens["refresh_token"])
    reused = refresh(client, flow, tokens["refresh_token"])
    after = refresh(client, flow, rotated.json()["refresh_token"])

    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"] != tokens["refresh_token"]
    assert reused.status_code == 400 and reused.json()["error"] == "invalid_grant"
    assert after.status_code == 400  # the whole grant is gone
    assert next(c for c in store.credentials.list() if c.name == "OAuth: Claude").is_revoked


def test_registration_only_allows_known_redirect_hosts(client: TestClient) -> None:
    evil = register(client, redirect="https://evil.example/callback")
    plain = register(client, redirect="http://claude.ai/callback")
    loopback = register(client, redirect="http://localhost:33418/callback")

    assert evil["status"] == plain["status"] == 400
    assert evil["error"] == "invalid_redirect_uri"
    assert loopback["status"] == 201


def test_tokens_for_another_resource_are_refused(client: TestClient) -> None:
    flow = start(client, resource="https://elsewhere.example/mcp")

    params = parse_qs(urlsplit(flow.location).query)
    assert flow.location.startswith(REDIRECT)
    assert params["error"] == ["invalid_target"]


def test_consent_needs_a_valid_owner_token_and_the_same_browser(
    client: TestClient, auth: TokenFactory
) -> None:
    flow = start(client)
    rid = request_id(flow)

    bad = client.post("/oauth/consent/login", data={"request": rid, "token": "fb_wrong"})
    only_admin = client.post(
        "/oauth/consent/login", data={"request": rid, "token": owner_token(auth, "admin")}
    )
    client.post("/oauth/consent/login", data={"request": rid, "token": owner_token(auth)})
    cookie = client.cookies.get("fb_consent")
    client.cookies.clear()  # another browser: it never received the consent cookie
    foreign = client.post(
        "/oauth/consent/approve",
        data={"request": rid, "scope": ["vault:personal:read"]},
        follow_redirects=False,
    )
    client.cookies.set("fb_consent", cookie or "", domain="testserver", path="/oauth/consent")
    nothing = client.post("/oauth/consent/approve", data={"request": rid}, follow_redirects=False)
    unknown = client.get("/oauth/consent", params={"request": "nope"})

    assert bad.status_code == only_admin.status_code == 403
    assert "Unknown or revoked token" in bad.text
    assert foreign.status_code == 403
    assert nothing.status_code == 403
    assert unknown.status_code == 400 and "unknown or expired" in unknown.text


def test_grant_credentials_cannot_approve(client: TestClient, auth: TokenFactory) -> None:
    _, tokens = authorized(client, auth)
    second = start(client)

    login = client.post(
        "/oauth/consent/login",
        data={"request": request_id(second), "token": tokens["access_token"]},
    )

    assert login.status_code == 403


def test_deny_sends_the_owner_back_with_an_error(client: TestClient) -> None:
    flow = start(client)

    denied = client.post(
        "/oauth/consent/deny", data={"request": request_id(flow)}, follow_redirects=False
    )
    again = client.get("/oauth/consent", params={"request": request_id(flow)})

    params = code_from(denied)
    assert params["error"] == "access_denied" and params["state"] == "s-1"
    assert again.status_code == 400


def test_expired_requests_and_tokens(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    """Expiry is checked by the service; here its clock is the store's fake clock."""
    pending = start(client)
    flow, tokens = authorized(client, auth)
    service = OAuthService(
        OAuthDependencies(
            oauth=store.oauth,
            credentials=store.credentials,
            tokens=Sha256TokenIssuer(),
            audit=store.audit,
            clock=store.clock,
            tx=store.tx,
            policy=oauth_policy(TEST_SETTINGS),
        )
    )
    store.clock.current = datetime.now(UTC) + timedelta(minutes=11)

    with pytest.raises(InvalidGrantError):
        service.screen(request_id(pending))  # consent requests live ten minutes
    assert service.verify(tokens["access_token"]) is not None
    assert service.verify(tokens["refresh_token"]) is None  # never usable as a bearer
    store.clock.current += timedelta(hours=2)
    assert service.verify(tokens["access_token"]) is None  # access tokens live one hour
    assert service.load_refresh(flow.client_id, tokens["refresh_token"]) is not None
    store.clock.current += timedelta(days=40)
    assert service.load_refresh(flow.client_id, tokens["refresh_token"]) is None
    assert service.prune() >= 3


def test_revoke_endpoint_ends_the_grant(
    client: TestClient, auth: TokenFactory, store: FakeStore
) -> None:
    flow, tokens = authorized(client, auth)

    revoked = client.post(
        "/revoke", data={"token": tokens["refresh_token"], "client_id": flow.client_id}
    )

    assert revoked.status_code == 200
    assert next(c for c in store.credentials.list() if c.name == "OAuth: Claude").is_revoked


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def running_app(app: FastAPI) -> AsyncIterator[FastAPI]:
    async with app.router.lifespan_context(app):
        yield app


async def list_vaults(app: FastAPI, bearer: str) -> tuple[str, bool]:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="https://testserver",
        headers={"Authorization": f"Bearer {bearer}"},
    ) as http:
        transport = streamable_http_client("https://testserver/mcp", http_client=http)
        async with Client(transport) as mcp:
            result = await mcp.call_tool("list_vaults", {})
    text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
    return text, bool(result.is_error)


@pytest.mark.anyio
async def test_oauth_and_personal_tokens_both_open_mcp(
    running_app: FastAPI, auth: TokenFactory, store: FakeStore
) -> None:
    # No `with`: the lifespan is already running and may start only once.
    client = TestClient(running_app, base_url="https://testserver")
    _, tokens = authorized(client, auth, "vault:personal:read")

    oauth_text, oauth_error = await list_vaults(running_app, tokens["access_token"])
    pat_text, pat_error = await list_vaults(running_app, owner_token(auth, "vault:work:read"))

    assert not oauth_error and "personal" in oauth_text and "work" not in oauth_text
    assert not pat_error and "work" in pat_text
    with pytest.raises(Exception):  # noqa: B017 - the transport refuses a refresh token
        await list_vaults(running_app, tokens["refresh_token"])

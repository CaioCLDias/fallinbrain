"""OAuth 2.1 for remote MCP clients (claude.ai connectors and others).

An approved authorization is a *grant*, stored as a credential named after the client: it
carries the scopes the owner chose, shows up in the credentials list, and revoking it ends
every token issued under it. Tokens, codes and authorization requests are random strings of
which only the SHA-256 hash is stored.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

GRANT_TOKEN_PREFIX = "oauth"  # noqa: S105 - the display prefix of grant credentials
"""Grant credentials show this instead of a token prefix; no bearer token matches them."""
OAUTH_CLIENT_SCOPE = "memory"
"""The only scope advertised publicly. Real (vault) scopes are chosen on the consent page."""


class TokenKind(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"


@dataclass(frozen=True)
class AuthorizationRequest:
    """What the client asked for at ``/authorize``, already checked by the SDK."""

    client_id: str
    client_name: str
    redirect_uri: str
    redirect_uri_explicit: bool
    code_challenge: str
    state: str | None
    resource: str


@dataclass(frozen=True)
class PendingAuthorization:
    """An authorization request on its way through the consent page."""

    request_hash: str
    request: AuthorizationRequest
    expires_at: datetime
    approver_id: UUID | None = None
    offered_scopes: frozenset[str] = frozenset()
    nonce_hash: str | None = None
    grant_id: UUID | None = None
    code_hash: str | None = None
    code_expires_at: datetime | None = None
    used_at: datetime | None = None


@dataclass(frozen=True)
class StoredToken:
    token_hash: str
    kind: TokenKind
    grant_id: UUID
    client_id: str
    scopes: frozenset[str]
    resource: str
    expires_at: datetime
    rotated_at: datetime | None = None


@dataclass(frozen=True)
class CodeGrant:
    """An approved, unused authorization code, as the token endpoint needs to check it."""

    client_id: str
    grant_id: UUID
    scopes: frozenset[str]
    code_challenge: str
    redirect_uri: str
    redirect_uri_explicit: bool
    resource: str
    expires_at: datetime


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int
    scopes: frozenset[str]


@dataclass(frozen=True)
class AccessGrant:
    """A valid bearer token (personal access token or OAuth access token)."""

    credential_id: UUID
    scopes: frozenset[str]
    resource: str | None
    expires_at: datetime | None


@dataclass(frozen=True)
class ConsentScreen:
    client_name: str
    redirect_host: str
    offered_scopes: tuple[str, ...] = ()

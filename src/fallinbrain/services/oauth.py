"""OAuth 2.1 authorization server for remote MCP clients.

Flow: the client registers (RFC 7591) and sends the owner to ``/authorize``; the SDK checks
the client, redirect URI and PKCE parameters and hands the request to :meth:`begin`, which
stores it and sends the browser to the consent page. There the owner proves who they are with
a personal access token (:meth:`log_in`), picks which of that token's scopes the client gets
(:meth:`approve`), and the browser goes back to the client with a single-use code. The code
becomes a short-lived access token and a rotating refresh token.

The grant (the owner's approval) is a credential, so the existing credentials API lists and
revokes it. A code used twice, or a refresh token used after rotation, revokes the grant:
both mean someone else holds a copy.
"""

import hashlib
import secrets
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import UUID

from fallinbrain.core.errors import (
    AccessDeniedError,
    InvalidGrantError,
    InvalidRedirectUriError,
    InvalidTargetError,
    OAuthError,
)
from fallinbrain.domain.access import ADMIN_SCOPE, AuditAction, AuditEvent, Credential
from fallinbrain.domain.oauth import (
    GRANT_TOKEN_PREFIX,
    AccessGrant,
    AuthorizationRequest,
    CodeGrant,
    ConsentScreen,
    PendingAuthorization,
    StoredToken,
    TokenKind,
    TokenPair,
)
from fallinbrain.services.ports import (
    AuditTrail,
    Clock,
    CredentialRepository,
    OAuthRepository,
    TokenIssuer,
    Transaction,
)

REQUEST_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(minutes=5)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
MAX_CLIENTS = 1000
"""Dynamic registration is open by design (claude.ai registers itself); this caps abuse."""
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})
MAX_CLIENT_NAME = 80


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _random(prefix: str = "") -> str:
    return prefix + secrets.token_urlsafe(32)


def redirect_with(uri: str, **params: str | None) -> str:
    """``uri`` with ``params`` added to its query string (``None`` values are left out)."""
    parts = urlsplit(uri)
    extra = urlencode({key: value for key, value in params.items() if value is not None})
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit(parts._replace(query=query))


@dataclass(frozen=True)
class OAuthPolicy:
    """Where tokens may be used and where clients may send the owner back to."""

    resource_url: str
    consent_url: str
    redirect_hosts: frozenset[str]


@dataclass(frozen=True)
class OAuthDependencies:
    oauth: OAuthRepository
    credentials: CredentialRepository
    tokens: TokenIssuer
    audit: AuditTrail
    clock: Clock
    tx: Transaction
    policy: OAuthPolicy


class OAuthService:
    def __init__(self, deps: OAuthDependencies) -> None:
        self._deps = deps
        self._oauth = deps.oauth

    # -- clients -------------------------------------------------------------------------

    def check_redirect_uris(self, uris: Iterable[str]) -> None:
        """Only allowed hosts, over HTTPS; plain HTTP only for loopback (desktop clients)."""
        for uri in uris:
            parts = urlsplit(uri)
            host = (parts.hostname or "").lower()
            if parts.fragment or host not in self._deps.policy.redirect_hosts:
                raise InvalidRedirectUriError(f"Redirect URI not allowed: {uri}")
            if parts.scheme != "https" and not (parts.scheme == "http" and host in LOOPBACK_HOSTS):
                raise InvalidRedirectUriError(f"Redirect URI must use HTTPS: {uri}")

    def register_client(
        self, client_id: str, info: dict[str, object], redirect_uris: Sequence[str]
    ) -> None:
        self.check_redirect_uris(redirect_uris)
        if self._oauth.count_clients() >= MAX_CLIENTS:
            raise OAuthError("Too many registered clients.")
        self._oauth.add_client(client_id, info)
        self._deps.tx.commit()

    def get_client(self, client_id: str) -> dict[str, object] | None:
        return self._oauth.get_client(client_id)

    # -- consent -------------------------------------------------------------------------

    def begin(self, request: AuthorizationRequest) -> str:
        """Store the request; return the consent page URL that carries its one-time id."""
        if request.resource.rstrip("/") != self._deps.policy.resource_url.rstrip("/"):
            raise InvalidTargetError("Tokens can only be issued for this server's MCP endpoint.")
        request_id = _random()
        name = " ".join(request.client_name.split())[:MAX_CLIENT_NAME] or request.client_id
        pending = PendingAuthorization(
            request_hash=_hash(request_id),
            # Tokens are bound to the canonical MCP URL, whatever spelling the client sent.
            request=replace(request, client_name=name, resource=self._deps.policy.resource_url),
            expires_at=self._deps.clock.now() + REQUEST_TTL,
        )
        self._oauth.add_pending(pending)
        self._deps.tx.commit()
        return redirect_with(self._deps.policy.consent_url, request=request_id)

    def screen(self, request_id: str) -> ConsentScreen:
        pending = self._open(request_id)
        return ConsentScreen(pending.request.client_name, _host(pending.request.redirect_uri))

    def log_in(self, request_id: str, owner_token: str) -> tuple[str, ConsentScreen]:
        """Check the owner's personal access token; return a browser nonce and the choices."""
        pending = self._open(request_id)
        owner = self._owner(owner_token)
        offered = frozenset(scope for scope in owner.scopes if scope != ADMIN_SCOPE)
        if not offered:
            raise AccessDeniedError("This token has no vault scopes to share.")
        nonce = _random()
        self._oauth.save_pending(
            replace(pending, approver_id=owner.id, offered_scopes=offered, nonce_hash=_hash(nonce))
        )
        self._deps.tx.commit()
        screen = ConsentScreen(
            pending.request.client_name,
            _host(pending.request.redirect_uri),
            tuple(sorted(offered)),
        )
        return nonce, screen

    def approve(self, request_id: str, nonce: str | None, scopes: Iterable[str]) -> str:
        """Create the grant and a code; return where to send the browser."""
        pending = self._logged_in(request_id, nonce)
        chosen = frozenset(scopes) & pending.offered_scopes
        if not chosen:
            raise AccessDeniedError("Choose at least one permission.")
        grant = self._create_grant(pending, chosen)
        code = _random("fbc_")
        self._oauth.save_pending(
            replace(
                pending,
                grant_id=grant.id,
                code_hash=_hash(code),
                code_expires_at=self._deps.clock.now() + CODE_TTL,
                nonce_hash=None,
            )
        )
        self._deps.tx.commit()
        return redirect_with(pending.request.redirect_uri, code=code, state=pending.request.state)

    def deny(self, request_id: str) -> str:
        pending = self._open(request_id)
        now = self._deps.clock.now()
        self._oauth.save_pending(replace(pending, expires_at=now, used_at=now))
        self._deps.tx.commit()
        return redirect_with(
            pending.request.redirect_uri,
            error="access_denied",
            error_description="The owner declined.",
            state=pending.request.state,
        )

    def consent_origin(self, request_id: str) -> str | None:
        """The redirect URI's origin, which the consent form must be allowed to post to."""
        pending = self._oauth.get_pending(_hash(request_id))
        if pending is None:
            return None
        parts = urlsplit(pending.request.redirect_uri)
        return f"{parts.scheme}://{parts.netloc}"

    # -- token endpoint ------------------------------------------------------------------

    def load_code(self, client_id: str, code: str) -> CodeGrant | None:
        pending = self._oauth.get_pending_by_code(_hash(code))
        if (
            pending is None
            or pending.request.client_id != client_id
            or pending.grant_id is None
            or pending.code_expires_at is None
        ):
            return None
        if pending.used_at is not None:
            self._revoke_grant(pending.grant_id)  # replayed code: someone else has a copy
            self._deps.tx.commit()
            return None
        return CodeGrant(
            client_id=client_id,
            grant_id=pending.grant_id,
            scopes=self._grant_scopes(pending.grant_id),
            code_challenge=pending.request.code_challenge,
            redirect_uri=pending.request.redirect_uri,
            redirect_uri_explicit=pending.request.redirect_uri_explicit,
            resource=pending.request.resource,
            expires_at=pending.code_expires_at,
        )

    def exchange_code(self, code: str, grant: CodeGrant) -> TokenPair:
        if not self._oauth.mark_code_used(_hash(code), self._deps.clock.now()):
            self._revoke_grant(grant.grant_id)
            self._deps.tx.commit()
            raise InvalidGrantError("Authorization code already used.")
        self._active_grant(grant.grant_id)
        pair = self._issue(grant.grant_id, grant.client_id, grant.scopes, grant.resource)
        self._deps.tx.commit()
        return pair

    def load_refresh(self, client_id: str, refresh_token: str) -> StoredToken | None:
        stored = self._oauth.get_token(self._deps.tokens.hash(refresh_token))
        if stored is None or stored.kind is not TokenKind.REFRESH or stored.client_id != client_id:
            return None
        if stored.rotated_at is not None:
            self._revoke_grant(stored.grant_id)  # an old refresh token came back
            self._deps.tx.commit()
            return None
        grant = self._deps.credentials.get(stored.grant_id)
        if grant is None or grant.is_revoked or stored.expires_at <= self._deps.clock.now():
            return None
        return stored

    def refresh(self, client_id: str, refresh_token: str, scopes: Sequence[str]) -> TokenPair:
        """Rotate: the old refresh token stops working, a new pair is issued."""
        stored = self.load_refresh(client_id, refresh_token)
        if stored is None:
            raise InvalidGrantError("Unknown, expired or revoked refresh token.")
        if not self._oauth.mark_rotated(stored.token_hash, self._deps.clock.now()):
            self._revoke_grant(stored.grant_id)
            self._deps.tx.commit()
            raise InvalidGrantError("Refresh token already used.")
        narrowed = frozenset(scopes) & stored.scopes if scopes else stored.scopes
        self._active_grant(stored.grant_id)
        pair = self._issue(
            stored.grant_id, stored.client_id, narrowed or stored.scopes, stored.resource
        )
        self._deps.tx.commit()
        return pair

    # -- resource server -----------------------------------------------------------------

    def verify(self, bearer: str) -> AccessGrant | None:
        """A personal access token or an unexpired OAuth access token, never a refresh token."""
        digest = self._deps.tokens.hash(bearer)
        now = self._deps.clock.now()
        credential = self._deps.credentials.get_by_token_hash(digest)
        if credential is not None:
            if credential.is_revoked:
                return None
            self._deps.credentials.touch(credential.id, now)
            self._deps.tx.commit()
            return AccessGrant(credential.id, credential.scopes, None, None)
        stored = self._oauth.get_token(digest)
        if stored is None or stored.kind is not TokenKind.ACCESS or stored.expires_at <= now:
            return None
        grant = self._deps.credentials.get(stored.grant_id)
        if grant is None or grant.is_revoked:
            return None
        self._deps.credentials.touch(grant.id, now)
        self._deps.tx.commit()
        return AccessGrant(grant.id, stored.scopes, stored.resource, stored.expires_at)

    def revoke(self, token: str) -> None:
        """RFC 7009: revoking either token ends the whole grant. Unknown tokens are ignored."""
        stored = self._oauth.get_token(self._deps.tokens.hash(token))
        if stored is not None:
            self._revoke_grant(stored.grant_id)
            self._deps.tx.commit()

    def prune(self) -> int:
        removed = self._oauth.delete_expired(self._deps.clock.now() - timedelta(days=1))
        self._deps.tx.commit()
        return removed

    # -- helpers -------------------------------------------------------------------------

    def _open(self, request_id: str) -> PendingAuthorization:
        pending = self._oauth.get_pending(_hash(request_id)) if request_id else None
        if (
            pending is None
            or pending.used_at is not None
            or pending.grant_id is not None
            or pending.expires_at <= self._deps.clock.now()
        ):
            raise InvalidGrantError("This sign-in request is unknown or expired. Start again.")
        return pending

    def _logged_in(self, request_id: str, nonce: str | None) -> PendingAuthorization:
        pending = self._open(request_id)
        if (
            not nonce
            or pending.nonce_hash is None
            or not secrets.compare_digest(pending.nonce_hash, _hash(nonce))
        ):
            raise AccessDeniedError("Sign in again on this page.")
        return pending

    def _owner(self, token: str) -> Credential:
        credential = self._deps.credentials.get_by_token_hash(self._deps.tokens.hash(token))
        if (
            credential is None
            or credential.is_revoked
            or credential.token_prefix == GRANT_TOKEN_PREFIX
        ):
            raise AccessDeniedError("Unknown or revoked token.")
        return credential

    def _create_grant(self, pending: PendingAuthorization, scopes: frozenset[str]) -> Credential:
        name = f"OAuth: {pending.request.client_name}"[:100]
        # A grant is never presented as a bearer token: its hash is of a discarded secret.
        grant = self._deps.credentials.add(
            name, GRANT_TOKEN_PREFIX, self._deps.tokens.hash(_random()), scopes
        )
        self._deps.audit.record(
            AuditEvent(
                credential_id=pending.approver_id,
                action=AuditAction.CREATE_CREDENTIAL,
                at=self._deps.clock.now(),
                target_id=str(grant.id),
            )
        )
        return grant

    def _grant_scopes(self, grant_id: UUID) -> frozenset[str]:
        grant = self._deps.credentials.get(grant_id)
        return grant.scopes if grant else frozenset()

    def _active_grant(self, grant_id: UUID) -> Credential:
        grant = self._deps.credentials.get(grant_id)
        if grant is None or grant.is_revoked:
            raise InvalidGrantError("This authorization was revoked.")
        return grant

    def _revoke_grant(self, grant_id: UUID) -> None:
        grant = self._deps.credentials.get(grant_id)
        if grant is None or grant.is_revoked:
            return
        now = self._deps.clock.now()
        self._deps.credentials.revoke(grant_id, now)
        self._deps.audit.record(
            AuditEvent(
                credential_id=None,
                action=AuditAction.REVOKE_CREDENTIAL,
                at=now,
                target_id=str(grant_id),
            )
        )

    def _issue(
        self, grant_id: UUID, client_id: str, scopes: frozenset[str], resource: str
    ) -> TokenPair:
        now = self._deps.clock.now()
        access, refresh = _random("fba_"), _random("fbr_")
        for value, kind, ttl in (
            (access, TokenKind.ACCESS, ACCESS_TTL),
            (refresh, TokenKind.REFRESH, REFRESH_TTL),
        ):
            self._oauth.add_token(
                StoredToken(
                    token_hash=self._deps.tokens.hash(value),
                    kind=kind,
                    grant_id=grant_id,
                    client_id=client_id,
                    scopes=scopes,
                    resource=resource,
                    expires_at=now + ttl,
                )
            )
        return TokenPair(access, refresh, int(ACCESS_TTL.total_seconds()), scopes)


def _host(uri: str) -> str:
    return urlsplit(uri).netloc

"""Adapter from the MCP SDK's OAuth authorization server to :class:`OAuthService`.

The SDK serves ``/authorize``, ``/token``, ``/register``, ``/revoke`` and the metadata
documents, and checks client authentication, redirect URIs, PKCE and expiry. Each callback
here opens one unit of work in a worker thread and translates between SDK and domain types.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import TypeVar
from uuid import UUID

import anyio.to_thread
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    IdentityAssertionParams,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from fallinbrain.api.deps import RepositoriesFactory, oauth_service
from fallinbrain.core.config import Settings
from fallinbrain.core.errors import (
    InvalidGrantError,
    InvalidRedirectUriError,
    InvalidTargetError,
    OAuthError,
)
from fallinbrain.domain.oauth import OAUTH_CLIENT_SCOPE, AuthorizationRequest, CodeGrant, TokenPair
from fallinbrain.services.oauth import OAuthService

T = TypeVar("T")


def _timestamp(moment: datetime) -> int:
    return int(moment.timestamp())


def _token(pair: TokenPair) -> OAuthToken:
    return OAuthToken(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        expires_in=pair.expires_in,
        scope=" ".join(sorted(pair.scopes)),
    )


class FallinbrainOAuthProvider:
    """``OAuthAuthorizationServerProvider`` backed by the database."""

    def __init__(self, repositories: RepositoriesFactory, settings: Settings) -> None:
        self._repositories = repositories
        self._settings = settings
        self._resource = f"{settings.public_url.rstrip('/')}/mcp"

    async def _call(self, action: Callable[[OAuthService], T]) -> T:
        return await anyio.to_thread.run_sync(partial(self._run, action))

    def _run(self, action: Callable[[OAuthService], T]) -> T:
        with self._repositories() as repos:
            return action(oauth_service(repos, self._settings))

    # -- clients -------------------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = await self._call(lambda service: service.get_client(client_id))
        return OAuthClientInformationFull.model_validate(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Requested scopes are kept but grant nothing: the owner picks real scopes on the
        # consent page. "memory" is always allowed so a client asking for it is not refused.
        scopes = [*(client_info.scope or "").split(), OAUTH_CLIENT_SCOPE]
        client_info.scope = " ".join(dict.fromkeys(scopes))
        client_id = client_info.client_id or ""
        info = client_info.model_dump(mode="json", exclude_none=True)
        uris = [str(uri) for uri in client_info.redirect_uris or []]
        try:
            await self._call(lambda service: service.register_client(client_id, info, uris))
        except InvalidRedirectUriError as error:
            raise RegistrationError("invalid_redirect_uri", error.message) from error
        except OAuthError as error:
            raise RegistrationError("invalid_client_metadata", error.message) from error

    # -- authorization -------------------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        request = AuthorizationRequest(
            client_id=client.client_id or "",
            client_name=client.client_name or client.client_id or "client",
            redirect_uri=str(params.redirect_uri),
            redirect_uri_explicit=params.redirect_uri_provided_explicitly,
            code_challenge=params.code_challenge,
            state=params.state,
            resource=params.resource or self._resource,
        )
        try:
            return await self._call(lambda service: service.begin(request))
        except InvalidTargetError as error:
            raise AuthorizeError("invalid_target", error.message) from error

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        client_id = client.client_id or ""
        grant = await self._call(lambda service: service.load_code(client_id, authorization_code))
        if grant is None:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=sorted(grant.scopes),
            expires_at=grant.expires_at.timestamp(),
            client_id=grant.client_id,
            code_challenge=grant.code_challenge,
            redirect_uri=AnyUrl(grant.redirect_uri),
            redirect_uri_provided_explicitly=grant.redirect_uri_explicit,
            resource=grant.resource,
            subject=str(grant.grant_id),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        grant = CodeGrant(
            client_id=authorization_code.client_id,
            grant_id=UUID(authorization_code.subject),
            scopes=frozenset(authorization_code.scopes),
            code_challenge=authorization_code.code_challenge,
            redirect_uri=str(authorization_code.redirect_uri),
            redirect_uri_explicit=authorization_code.redirect_uri_provided_explicitly,
            resource=authorization_code.resource or self._resource,
            expires_at=datetime.fromtimestamp(authorization_code.expires_at, UTC),
        )
        try:
            pair = await self._call(
                lambda service: service.exchange_code(authorization_code.code, grant)
            )
        except InvalidGrantError as error:
            raise TokenError("invalid_grant", error.message) from error
        return _token(pair)

    # -- refresh -------------------------------------------------------------------------

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        client_id = client.client_id or ""
        stored = await self._call(lambda service: service.load_refresh(client_id, refresh_token))
        if stored is None:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=stored.client_id,
            scopes=sorted(stored.scopes),
            expires_at=_timestamp(stored.expires_at),
            resource=stored.resource,
            subject=str(stored.grant_id),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        client_id = client.client_id or ""
        try:
            pair = await self._call(
                lambda service: service.refresh(client_id, refresh_token.token, scopes)
            )
        except InvalidGrantError as error:
            raise TokenError("invalid_grant", error.message) from error
        return _token(pair)

    # -- resource server -----------------------------------------------------------------

    async def load_access_token(self, token: str) -> AccessToken | None:
        grant = await self._call(lambda service: service.verify(token))
        if grant is None:
            return None
        return AccessToken(
            token=token,
            # The credential (personal token or grant) is the principal for every tool call.
            client_id=str(grant.credential_id),
            scopes=sorted(grant.scopes),
            expires_at=_timestamp(grant.expires_at) if grant.expires_at else None,
            # Personal access tokens work only here; OAuth tokens carry the resource they were
            # issued for, which the SDK compares with this server's MCP URL.
            resource=grant.resource or self._resource,
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await self._call(lambda service: service.revoke(token.token))

    async def exchange_identity_assertion(
        self, client: OAuthClientInformationFull, params: IdentityAssertionParams
    ) -> OAuthToken:
        """Enterprise identity assertions (SEP-990) are not offered."""
        raise TokenError("unsupported_grant_type", "Identity assertions are not supported.")

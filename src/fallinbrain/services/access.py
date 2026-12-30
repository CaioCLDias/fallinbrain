"""Authentication and credential management."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fallinbrain.core.errors import (
    ForbiddenError,
    InvalidInputError,
    NotFoundError,
    UnauthenticatedError,
)
from fallinbrain.domain.access import AuditAction, AuditEvent, Credential, Principal, parse_scope
from fallinbrain.services.ports import (
    AuditTrail,
    Clock,
    CredentialRepository,
    TokenIssuer,
    Transaction,
)

MAX_CREDENTIAL_NAME_LENGTH = 100


def require_admin(principal: Principal) -> None:
    if not principal.is_admin:
        raise ForbiddenError("This action needs the 'admin' scope.")


@dataclass(frozen=True)
class IssuedCredential:
    credential: Credential
    token: str


class AccessService:
    def __init__(
        self,
        credentials: CredentialRepository,
        tokens: TokenIssuer,
        audit: AuditTrail,
        clock: Clock,
        tx: Transaction,
    ) -> None:
        self._credentials = credentials
        self._tokens = tokens
        self._audit = audit
        self._clock = clock
        self._tx = tx

    def authenticate(self, token: str | None) -> Principal:
        if not token:
            raise UnauthenticatedError("Missing bearer token.")
        credential = self._credentials.get_by_token_hash(self._tokens.hash(token))
        if credential is None or credential.is_revoked:
            raise UnauthenticatedError("Unknown or revoked token.")
        self._credentials.touch(credential.id, self._clock.now())
        self._tx.commit()
        return Principal(credential_id=credential.id, scopes=credential.scopes)

    def issue(
        self, name: str, scopes: Sequence[str], issued_by: Principal | None
    ) -> IssuedCredential:
        """Create a credential. ``issued_by`` is ``None`` only for the local bootstrap CLI."""
        if issued_by is not None:
            require_admin(issued_by)
        if not name.strip() or len(name) > MAX_CREDENTIAL_NAME_LENGTH:
            raise InvalidInputError(
                f"Credential name must have 1-{MAX_CREDENTIAL_NAME_LENGTH} characters."
            )
        if not scopes:
            raise InvalidInputError("A credential needs at least one scope.")
        canonical = frozenset(parse_scope(scope) for scope in scopes)
        token, prefix = self._tokens.new_token()
        credential = self._credentials.add(name, prefix, self._tokens.hash(token), canonical)
        self._audit.record(
            AuditEvent(
                credential_id=issued_by.credential_id if issued_by else None,
                action=AuditAction.CREATE_CREDENTIAL,
                at=self._clock.now(),
                target_id=str(credential.id),
            )
        )
        self._tx.commit()
        return IssuedCredential(credential=credential, token=token)

    def list(self, principal: Principal) -> Sequence[Credential]:
        require_admin(principal)
        return self._credentials.list()

    def revoke(self, principal: Principal, credential_id: UUID) -> Credential:
        require_admin(principal)
        existing = self._credentials.get(credential_id)
        if existing is None:
            raise NotFoundError("Credential not found.")
        if existing.is_revoked:
            return existing
        revoked = self._credentials.revoke(credential_id, self._clock.now())
        self._audit.record(
            AuditEvent(
                credential_id=principal.credential_id,
                action=AuditAction.REVOKE_CREDENTIAL,
                at=self._clock.now(),
                target_id=str(credential_id),
            )
        )
        self._tx.commit()
        return revoked

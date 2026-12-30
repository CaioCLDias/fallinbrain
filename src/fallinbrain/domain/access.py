"""Credentials, scopes and the authenticated principal."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from fallinbrain.core.errors import InvalidInputError
from fallinbrain.domain.memory import validate_key

ADMIN_SCOPE = "admin"


class VaultAction(StrEnum):
    """What a scope allows inside one vault. Actions do not imply each other.

    A capture-only token (``write``) cannot read the vault back, so a stolen hook token
    cannot exfiltrate memory; ``review`` is what accepts memories waiting for review.
    """

    READ = "read"
    WRITE = "write"
    REVIEW = "review"


@dataclass(frozen=True, order=True)
class VaultScope:
    vault_key: str
    action: VaultAction

    def __str__(self) -> str:
        return f"vault:{self.vault_key}:{self.action}"


def parse_scope(raw: str) -> str:
    """Validate a scope string and return it in canonical form."""
    if raw == ADMIN_SCOPE:
        return raw
    parts = raw.split(":")
    if len(parts) != 3 or parts[0] != "vault":  # noqa: PLR2004 - vault:<key>:<action>
        raise InvalidInputError(f"Unknown scope '{raw}': use 'admin' or 'vault:<key>:<action>'.")
    try:
        action = VaultAction(parts[2])
    except ValueError as exc:
        raise InvalidInputError(f"Unknown vault action in scope '{raw}'.") from exc
    return str(VaultScope(validate_key(parts[1], "vault"), action))


@dataclass(frozen=True)
class Credential:
    id: UUID
    name: str
    token_prefix: str
    scopes: frozenset[str]
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None


@dataclass(frozen=True)
class Principal:
    """The caller of a request: a credential and what it may do."""

    credential_id: UUID
    scopes: frozenset[str]

    @property
    def is_admin(self) -> bool:
        return ADMIN_SCOPE in self.scopes

    def can(self, vault_key: str, action: VaultAction) -> bool:
        return str(VaultScope(vault_key, action)) in self.scopes

    def vault_keys(self) -> frozenset[str]:
        """Every vault this principal has at least one scope on."""
        return frozenset(scope.split(":")[1] for scope in self.scopes if scope.startswith("vault:"))


class AuditAction(StrEnum):
    READ = "read"
    SEARCH = "search"
    WRITE = "write"
    UPDATE = "update"
    FORGET = "forget"
    ACCEPT = "accept"
    REJECTED_WRITE = "rejected_write"
    CREATE_VAULT = "create_vault"
    UPDATE_VAULT = "update_vault"
    CREATE_PROJECT = "create_project"
    CREATE_CREDENTIAL = "create_credential"
    REVOKE_CREDENTIAL = "revoke_credential"


@dataclass(frozen=True)
class AuditEvent:
    """Who did what, where and when. Holds ids only, never memory content."""

    credential_id: UUID | None
    action: AuditAction
    at: datetime
    vault_id: int | None = None
    memory_id: UUID | None = None
    target_id: str | None = None

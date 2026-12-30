"""Vaults and projects, and the scope checks every other service relies on."""

from collections.abc import Sequence
from dataclasses import dataclass

from fallinbrain.core.errors import (
    InvalidInputError,
    NotFoundError,
    ProjectExistsError,
    VaultExistsError,
)
from fallinbrain.domain.access import AuditAction, AuditEvent, Principal, VaultAction
from fallinbrain.domain.memory import (
    CapturePolicy,
    Project,
    Vault,
    normalise_git_remote,
    validate_key,
)
from fallinbrain.services.access import require_admin
from fallinbrain.services.ports import (
    AuditTrail,
    Clock,
    ProjectRepository,
    Transaction,
    VaultRepository,
)

MAX_NAME_LENGTH = 100
MAX_DENYLIST_TERMS = 200


def _validate_name(name: str, what: str) -> str:
    if not name.strip() or len(name) > MAX_NAME_LENGTH:
        raise InvalidInputError(f"{what} name must have 1-{MAX_NAME_LENGTH} characters.")
    return name.strip()


def _clean_denylist(terms: Sequence[str]) -> tuple[str, ...]:
    cleaned = tuple(dict.fromkeys(term.strip() for term in terms if term.strip()))
    if len(cleaned) > MAX_DENYLIST_TERMS:
        raise InvalidInputError(f"A vault can hold at most {MAX_DENYLIST_TERMS} denylist terms.")
    return cleaned


class VaultAccess:
    """Resolves a vault for a principal. Vaults outside the principal's scopes look absent."""

    def __init__(self, vaults: VaultRepository) -> None:
        self._vaults = vaults

    def resolve(self, principal: Principal, vault_key: str, action: VaultAction) -> Vault:
        vault = self._vaults.get_by_key(vault_key)
        if vault is None or not principal.can(vault_key, action):
            raise NotFoundError(f"Vault '{vault_key}' not found.")
        return vault

    def resolve_any(self, principal: Principal, vault_key: str) -> Vault:
        """Resolve a vault the principal holds any scope on (for metadata only)."""
        vault = self._vaults.get_by_key(vault_key)
        if vault is None or vault_key not in principal.vault_keys():
            raise NotFoundError(f"Vault '{vault_key}' not found.")
        return vault


@dataclass(frozen=True)
class VaultChanges:
    name: str | None = None
    policy: CapturePolicy | None = None
    denylist: Sequence[str] | None = None


class VaultService:
    def __init__(
        self,
        vaults: VaultRepository,
        projects: ProjectRepository,
        audit: AuditTrail,
        clock: Clock,
        tx: Transaction,
    ) -> None:
        self._vaults = vaults
        self._projects = projects
        self._access = VaultAccess(vaults)
        self._audit = audit
        self._clock = clock
        self._tx = tx

    def list_vaults(self, principal: Principal) -> Sequence[Vault]:
        return self._vaults.list(None if principal.is_admin else principal.vault_keys())

    def get_vault(self, principal: Principal, vault_key: str) -> Vault:
        if principal.is_admin:
            vault = self._vaults.get_by_key(vault_key)
            if vault is None:
                raise NotFoundError(f"Vault '{vault_key}' not found.")
            return vault
        return self._access.resolve_any(principal, vault_key)

    def create_vault(
        self,
        principal: Principal | None,
        key: str,
        name: str,
        policy: CapturePolicy,
        denylist: Sequence[str] = (),
    ) -> Vault:
        """Create a vault. ``principal`` is ``None`` only for the local bootstrap CLI."""
        if principal is not None:
            require_admin(principal)
        validate_key(key, "vault")
        if self._vaults.get_by_key(key) is not None:
            raise VaultExistsError(f"Vault '{key}' already exists.")
        vault = self._vaults.add(
            key, _validate_name(name, "Vault"), policy, _clean_denylist(denylist)
        )
        self._record(principal, AuditAction.CREATE_VAULT, vault.id)
        self._tx.commit()
        return vault

    def update_vault(self, principal: Principal, vault_key: str, changes: VaultChanges) -> Vault:
        require_admin(principal)
        vault = self._vaults.get_by_key(vault_key)
        if vault is None:
            raise NotFoundError(f"Vault '{vault_key}' not found.")
        updated = self._vaults.update(
            vault.id,
            _validate_name(changes.name, "Vault") if changes.name is not None else vault.name,
            changes.policy or vault.policy,
            _clean_denylist(changes.denylist) if changes.denylist is not None else vault.denylist,
        )
        self._record(principal, AuditAction.UPDATE_VAULT, vault.id)
        self._tx.commit()
        return updated

    def list_projects(self, principal: Principal, vault_key: str) -> Sequence[Project]:
        vault = self._access.resolve_any(principal, vault_key)
        return self._projects.list(vault.id)

    def create_project(
        self,
        principal: Principal,
        vault_key: str,
        key: str,
        name: str,
        git_remotes: Sequence[str] = (),
    ) -> Project:
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        validate_key(key, "project")
        if self._projects.get_by_key(vault.id, key) is not None:
            raise ProjectExistsError(f"Project '{key}' already exists in vault '{vault_key}'.")
        remotes = tuple(
            dict.fromkeys(normalise_git_remote(remote) for remote in git_remotes if remote.strip())
        )
        project = self._projects.add(vault.id, key, _validate_name(name, "Project"), remotes)
        self._record(principal, AuditAction.CREATE_PROJECT, vault.id, target_id=str(project.id))
        self._tx.commit()
        return project

    def _record(
        self,
        principal: Principal | None,
        action: AuditAction,
        vault_id: int,
        target_id: str | None = None,
    ) -> None:
        self._audit.record(
            AuditEvent(
                credential_id=principal.credential_id if principal else None,
                action=action,
                at=self._clock.now(),
                vault_id=vault_id,
                target_id=target_id,
            )
        )

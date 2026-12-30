"""Saving, reading, searching, correcting, reviewing and forgetting memories."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fallinbrain.core.errors import (
    DenylistedTermError,
    MemoryForgottenError,
    MemoryNotPendingError,
    NotFoundError,
    SecretDetectedError,
)
from fallinbrain.domain.access import AuditAction, AuditEvent, Principal, VaultAction
from fallinbrain.domain.memory import (
    CapturePolicy,
    Memory,
    MemoryContent,
    MemoryKind,
    MemoryQuery,
    MemorySource,
    MemoryStatus,
    Vault,
    normalise_git_remote,
)
from fallinbrain.services.ports import (
    AuditTrail,
    Clock,
    MemoryRepository,
    NewMemory,
    ProjectRepository,
    SecretScanner,
    Transaction,
    VaultRepository,
)
from fallinbrain.services.secret_scanner import find_denylisted
from fallinbrain.services.vaults import VaultAccess

MAX_PAGE_SIZE = 100


@dataclass(frozen=True)
class MemoryChanges:
    """A partial update. ``clear_project`` detaches the memory from its project."""

    kind: MemoryKind | None = None
    title: str | None = None
    body: str | None = None
    tags: Sequence[str] | None = None
    project_key: str | None = None
    clear_project: bool = False


@dataclass(frozen=True)
class SearchRequest:
    text: str | None = None
    project_key: str | None = None
    kind: MemoryKind | None = None
    statuses: tuple[MemoryStatus, ...] = (MemoryStatus.ACTIVE,)
    limit: int = 20
    offset: int = 0


@dataclass(frozen=True)
class MemoryDependencies:
    vaults: VaultRepository
    projects: ProjectRepository
    memories: MemoryRepository
    scanner: SecretScanner
    audit: AuditTrail
    clock: Clock
    tx: Transaction


class MemoryService:
    def __init__(self, deps: MemoryDependencies) -> None:
        self._deps = deps
        self._access = VaultAccess(deps.vaults)

    def save(
        self,
        principal: Principal,
        vault_key: str,
        content: MemoryContent,
        source: MemorySource,
        project_key: str | None = None,
        git_remote: str | None = None,
    ) -> Memory:
        """Save a memory. Without ``project_key`` the project is looked up by ``git_remote``;
        an unknown remote saves the memory at vault level instead of failing."""
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        if project_key is None and git_remote:
            project_id = self._project_id_by_remote(vault, git_remote)
        else:
            project_id = self._project_id(vault, project_key)
        self._gate(principal, vault, content)
        status = (
            MemoryStatus.PENDING_REVIEW
            if vault.policy is CapturePolicy.REVIEW
            else MemoryStatus.ACTIVE
        )
        memory = self._deps.memories.add(NewMemory(vault.id, project_id, content, status, source))
        self._record(principal, AuditAction.WRITE, vault, memory.id)
        self._deps.tx.commit()
        return memory

    def get(self, principal: Principal, vault_key: str, memory_id: UUID) -> Memory:
        vault = self._access.resolve(principal, vault_key, VaultAction.READ)
        memory = self._find(vault, memory_id)
        self._record(principal, AuditAction.READ, vault, memory.id)
        self._deps.tx.commit()
        return memory

    def search(
        self, principal: Principal, vault_key: str, request: SearchRequest
    ) -> Sequence[Memory]:
        vault = self._access.resolve(principal, vault_key, VaultAction.READ)
        query = MemoryQuery(
            text=request.text.strip() if request.text and request.text.strip() else None,
            project_id=self._project_id(vault, request.project_key),
            kind=request.kind,
            statuses=request.statuses or (MemoryStatus.ACTIVE,),
            limit=max(1, min(request.limit, MAX_PAGE_SIZE)),
            offset=max(0, request.offset),
        )
        results = self._deps.memories.search(vault.id, query)
        self._record(principal, AuditAction.SEARCH, vault)
        self._deps.tx.commit()
        return results

    def update(
        self, principal: Principal, vault_key: str, memory_id: UUID, changes: MemoryChanges
    ) -> Memory:
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        memory = self._find(vault, memory_id)
        if memory.content is None or memory.status is MemoryStatus.FORGOTTEN:
            raise MemoryForgottenError("A forgotten memory cannot be changed.")
        current = memory.content
        content = MemoryContent(
            kind=changes.kind or current.kind,
            title=changes.title if changes.title is not None else current.title,
            body=changes.body if changes.body is not None else current.body,
            tags=tuple(changes.tags) if changes.tags is not None else current.tags,
        )
        project_id = memory.project_id
        if changes.clear_project:
            project_id = None
        elif changes.project_key is not None:
            project_id = self._project_id(vault, changes.project_key)
        self._gate(principal, vault, content)
        status = memory.status
        if vault.policy is CapturePolicy.REVIEW and status is MemoryStatus.ACTIVE:
            status = MemoryStatus.PENDING_REVIEW  # an edit must not bypass review
        updated = self._deps.memories.update(
            memory, content=content, project_id=project_id, status=status
        )
        self._record(principal, AuditAction.UPDATE, vault, memory.id)
        self._deps.tx.commit()
        return updated

    def accept(self, principal: Principal, vault_key: str, memory_id: UUID) -> Memory:
        vault = self._access.resolve(principal, vault_key, VaultAction.REVIEW)
        memory = self._find(vault, memory_id)
        if memory.status is MemoryStatus.FORGOTTEN:
            raise MemoryForgottenError("A forgotten memory cannot be accepted.")
        if memory.status is not MemoryStatus.PENDING_REVIEW:
            raise MemoryNotPendingError("Only memories waiting for review can be accepted.")
        accepted = self._deps.memories.update(
            memory,
            content=memory.content,
            project_id=memory.project_id,
            status=MemoryStatus.ACTIVE,
        )
        self._record(principal, AuditAction.ACCEPT, vault, memory.id)
        self._deps.tx.commit()
        return accepted

    def forget(self, principal: Principal, vault_key: str, memory_id: UUID) -> Memory:
        """Wipe the content for good. The audit trail keeps only the id."""
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        memory = self._find(vault, memory_id)
        if memory.status is MemoryStatus.FORGOTTEN:
            return memory
        forgotten = self._deps.memories.update(
            memory, content=None, project_id=memory.project_id, status=MemoryStatus.FORGOTTEN
        )
        self._record(principal, AuditAction.FORGET, vault, memory.id)
        self._deps.tx.commit()
        return forgotten

    def _find(self, vault: Vault, memory_id: UUID) -> Memory:
        memory = self._deps.memories.get(vault.id, memory_id)
        if memory is None:
            raise NotFoundError("Memory not found.")
        return memory

    def _project_id(self, vault: Vault, project_key: str | None) -> int | None:
        if project_key is None:
            return None
        project = self._deps.projects.get_by_key(vault.id, project_key)
        if project is None:
            raise NotFoundError(f"Project '{project_key}' not found in vault '{vault.key}'.")
        return project.id

    def _project_id_by_remote(self, vault: Vault, git_remote: str) -> int | None:
        projects = self._deps.projects.find_by_remote([vault.id], normalise_git_remote(git_remote))
        return projects[0].id if projects else None

    def _gate(self, principal: Principal, vault: Vault, content: MemoryContent) -> None:
        """Reject (never mask) content with secrets or denylisted terms."""
        text = content.searchable_text()
        findings = self._deps.scanner.scan(text)
        denylisted = find_denylisted(text, vault.denylist)
        if not findings and not denylisted:
            return
        self._record(principal, AuditAction.REJECTED_WRITE, vault)
        self._deps.tx.commit()
        if findings:
            rules = ", ".join(sorted({finding.rule for finding in findings}))
            raise SecretDetectedError(
                f"Rejected: the content looks like it holds a secret ({rules})."
            )
        raise DenylistedTermError("Rejected: the content mentions a term this vault forbids.")

    def _record(
        self,
        principal: Principal,
        action: AuditAction,
        vault: Vault,
        memory_id: UUID | None = None,
    ) -> None:
        self._deps.audit.record(
            AuditEvent(
                credential_id=principal.credential_id,
                action=action,
                at=self._deps.clock.now(),
                vault_id=vault.id,
                memory_id=memory_id,
            )
        )

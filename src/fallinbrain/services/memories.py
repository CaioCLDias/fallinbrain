"""Saving, reading, searching, correcting, reviewing and forgetting memories."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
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
    Location,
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
    Embedder,
    LinkRepository,
    MemoryRepository,
    NewMemory,
    ProjectRepository,
    SecretScanner,
    Similar,
    SimilarQuery,
    Transaction,
    VaultRepository,
    Vector,
)
from fallinbrain.services.secret_scanner import find_denylisted
from fallinbrain.services.vaults import VaultAccess

MAX_PAGE_SIZE = 100
RRF_K = 60
VECTOR_MIN_SIMILARITY = 0.6
"""Query hits below this are noise for bge-small (unrelated notes score ~0.45)."""


@dataclass(frozen=True)
class DedupePolicy:
    """Cosine-similarity thresholds, calibrated on BAAI/bge-small-en-v1.5.

    Similarity alone cannot tell a copy from an update: "targets Python 3.11" and "targets
    Python 3.12" score 0.975. So a duplicate must also add no new word to the memory it
    matches; anything else that is close enough (and of the same kind) supersedes it, which
    keeps the old version as history instead of losing the new fact.
    """

    duplicate: float = 0.95
    supersede: float = 0.82


class SaveOutcome(StrEnum):
    CREATED = "created"
    DUPLICATE = "duplicate"
    SUPERSEDED = "superseded"


@dataclass(frozen=True)
class SaveResult:
    """``memory`` is the stored memory: the new one, or the existing one for a duplicate.
    ``related`` is the memory it duplicates or replaces."""

    memory: Memory
    outcome: SaveOutcome
    related: Memory | None = None


def embedding_text(content: MemoryContent) -> str:
    location = f"\n{content.location.system} {content.location.locator}" if content.location else ""
    return f"{content.title}\n{content.body}{location}"


def _words(content: MemoryContent) -> set[str]:
    location = content.location.text() if content.location else ""
    return set(re.findall(r"\w+", f"{content.title} {content.body} {location}".casefold()))


def adds_nothing(new: MemoryContent, old: MemoryContent | None) -> bool:
    """True when every word of ``new`` already appears in ``old``."""
    return old is not None and _words(new) <= _words(old)


def fuse(rankings: Sequence[Sequence[Memory]]) -> list[Memory]:
    """Reciprocal-rank fusion: each list adds 1 / (k + rank) to a memory's score."""
    scores: dict[UUID, float] = {}
    by_id: dict[UUID, Memory] = {}
    for ranking in rankings:
        for rank, memory in enumerate(ranking, start=1):
            scores[memory.id] = scores.get(memory.id, 0.0) + 1 / (RRF_K + rank)
            by_id.setdefault(memory.id, memory)
    return [by_id[key] for key in sorted(scores, key=lambda key: -scores[key])]


@dataclass(frozen=True)
class MemoryChanges:
    """A partial update. ``clear_project`` detaches the memory from its project."""

    kind: MemoryKind | None = None
    title: str | None = None
    body: str | None = None
    tags: Sequence[str] | None = None
    location: Location | None = None
    """Replaces the location. A memory whose kind changes away from source loses it."""
    project_key: str | None = None
    clear_project: bool = False


@dataclass(frozen=True)
class SearchRequest:
    text: str | None = None
    project_key: str | None = None
    kind: MemoryKind | None = None
    system: str | None = None
    tag: str | None = None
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
    links: LinkRepository
    embedder: Embedder | None = None
    dedupe: DedupePolicy = field(default_factory=DedupePolicy)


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
    ) -> SaveResult:
        """Save a memory, unless the vault already holds the same one.

        Without ``project_key`` the project is looked up by ``git_remote``; an unknown remote
        saves at vault level. With embeddings on, the closest memory of the same project
        decides: a near-identical one that already holds every word is returned instead of a
        copy, and a very similar one of the same kind is superseded by the new memory (in
        review vaults, once accepted). See :class:`DedupePolicy`. A source memory is matched
        by its location instead: the same system and locator in the vault is the same source.
        """
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        if project_key is None and git_remote:
            project_id = self._project_id_by_remote(vault, git_remote)
        else:
            project_id = self._project_id(vault, project_key)
        self._gate(principal, vault, content)
        vector = self._embed(content)
        closest = (
            self._same_location(vault, content.location)
            if content.location
            else self._closest(vault, project_id, vector)
        )
        if (
            closest
            and closest.similarity >= self._deps.dedupe.duplicate
            and adds_nothing(content, closest.memory.content)
        ):
            return SaveResult(closest.memory, SaveOutcome.DUPLICATE, closest.memory)
        replaced = self._replaceable(closest, content)
        status = (
            MemoryStatus.PENDING_REVIEW
            if vault.policy is CapturePolicy.REVIEW
            else MemoryStatus.ACTIVE
        )
        memory = self._deps.memories.add(
            NewMemory(
                vault.id,
                project_id,
                content,
                status,
                source,
                embedding=vector,
                supersedes_id=replaced.id if replaced else None,
            )
        )
        self._record(principal, AuditAction.WRITE, vault, memory.id)
        if replaced and status is MemoryStatus.ACTIVE:
            self._supersede(principal, vault, replaced.id, memory.id)
        self._deps.tx.commit()
        if replaced:
            return SaveResult(memory, SaveOutcome.SUPERSEDED, replaced)
        return SaveResult(memory, SaveOutcome.CREATED)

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
            system=request.system,
            tag=request.tag,
            statuses=request.statuses or (MemoryStatus.ACTIVE,),
            limit=max(1, min(request.limit, MAX_PAGE_SIZE)),
            offset=max(0, request.offset),
        )
        results = self._hybrid_search(vault, query)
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
        kind = changes.kind or current.kind
        content = MemoryContent(
            kind=kind,
            title=changes.title if changes.title is not None else current.title,
            body=changes.body if changes.body is not None else current.body,
            tags=tuple(changes.tags) if changes.tags is not None else current.tags,
            location=(changes.location or current.location) if kind is MemoryKind.SOURCE else None,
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
            memory,
            content=content,
            project_id=project_id,
            status=status,
            embedding=self._embed(content),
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
        accepted = self._deps.memories.set_status(memory.id, MemoryStatus.ACTIVE)
        self._record(principal, AuditAction.ACCEPT, vault, memory.id)
        if memory.supersedes_id:
            older = self._deps.memories.get(vault.id, memory.supersedes_id)
            if older and older.status is MemoryStatus.ACTIVE:
                self._supersede(principal, vault, older.id, memory.id)
        self._deps.tx.commit()
        return accepted

    def forget(self, principal: Principal, vault_key: str, memory_id: UUID) -> Memory:
        """Wipe the content for good. The audit trail keeps only the id."""
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        memory = self._find(vault, memory_id)
        if memory.status is MemoryStatus.FORGOTTEN:
            return memory
        forgotten = self._deps.memories.update(
            memory,
            content=None,
            project_id=memory.project_id,
            status=MemoryStatus.FORGOTTEN,
            embedding=None,
        )
        self._deps.links.delete_for(memory.id)
        self._record(principal, AuditAction.FORGET, vault, memory.id)
        self._deps.tx.commit()
        return forgotten

    def _embed(self, content: MemoryContent) -> Vector | None:
        if self._deps.embedder is None:
            return None
        [vector] = self._deps.embedder.embed([embedding_text(content)])
        return vector

    def _closest(
        self, vault: Vault, project_id: int | None, vector: Vector | None
    ) -> Similar | None:
        if vector is None:
            return None
        query = SimilarQuery(
            vector=vector,
            statuses=(MemoryStatus.ACTIVE, MemoryStatus.PENDING_REVIEW),
            project_id=project_id,
            min_similarity=self._deps.dedupe.supersede,
            limit=1,
        )
        found = self._deps.memories.similar(vault.id, query)
        return found[0] if found else None

    def _same_location(self, vault: Vault, location: Location) -> Similar | None:
        """The source already pointing there, as if it were a perfect vector match."""
        statuses = (MemoryStatus.ACTIVE, MemoryStatus.PENDING_REVIEW)
        found = self._deps.memories.find_by_location(vault.id, location, statuses)
        return Similar(found[0], 1.0) if found else None

    def _replaceable(self, closest: Similar | None, content: MemoryContent) -> Memory | None:
        """An active memory of the same kind close enough to be an older version."""
        if closest is None or closest.similarity < self._deps.dedupe.supersede:
            return None
        older = closest.memory
        if older.status is not MemoryStatus.ACTIVE or older.content is None:
            return None
        return older if older.content.kind is content.kind else None

    def _supersede(
        self, principal: Principal, vault: Vault, memory_id: UUID, replacement_id: UUID
    ) -> None:
        """Retire ``memory_id``; its links now belong to the memory that replaces it."""
        self._deps.memories.set_status(memory_id, MemoryStatus.SUPERSEDED)
        self._deps.links.move(memory_id, replacement_id)
        self._record(principal, AuditAction.UPDATE, vault, memory_id)

    def _hybrid_search(self, vault: Vault, query: MemoryQuery) -> Sequence[Memory]:
        """Full-text search, fused with vector similarity when there is text and a model."""
        if not query.text or self._deps.embedder is None:
            return self._deps.memories.search(vault.id, query)
        window = min(2 * MAX_PAGE_SIZE, 2 * (query.offset + query.limit))
        lexical = self._deps.memories.search(vault.id, replace(query, limit=window, offset=0))
        semantic = self._deps.memories.similar(
            vault.id,
            SimilarQuery(
                vector=self._deps.embedder.embed_query(query.text),
                statuses=query.statuses,
                project_id=query.project_id,
                any_project=True,
                kind=query.kind,
                system=query.system,
                tag=query.tag,
                min_similarity=VECTOR_MIN_SIMILARITY,
                limit=window,
            ),
        )
        fused = fuse([lexical, [hit.memory for hit in semantic]])
        return fused[query.offset : query.offset + query.limit]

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

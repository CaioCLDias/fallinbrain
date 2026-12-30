"""The source map: typed links between memories, and where to look for something.

Source memories say where things live in other systems (a table, a thread, a board, a log
query). Links tie them to the tasks, decisions and solutions they belong to, so an agent that
asks "where do I look for X?" gets the place, the tool to open, and what surrounds it.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fallinbrain.core.errors import InvalidInputError, MemoryForgottenError, NotFoundError
from fallinbrain.domain.access import AuditAction, AuditEvent, Principal, VaultAction
from fallinbrain.domain.memory import (
    LinkRelation,
    Memory,
    MemoryKind,
    MemoryLink,
    MemoryStatus,
    Vault,
)
from fallinbrain.services.memories import MAX_PAGE_SIZE, MemoryService, SearchRequest
from fallinbrain.services.ports import (
    AuditTrail,
    Clock,
    LinkRepository,
    MemoryRepository,
    Transaction,
    VaultRepository,
)
from fallinbrain.services.vaults import VaultAccess

MAX_WHERE_RESULTS = 25


@dataclass(frozen=True)
class LinkedMemory:
    """The other end of a link, seen from one memory."""

    link: MemoryLink
    memory: Memory
    outgoing: bool
    """True when the memory being viewed is the link's ``from`` side."""


@dataclass(frozen=True)
class SourceHit:
    vault: Vault
    source: Memory
    linked: Sequence[LinkedMemory]
    via: Memory | None = None
    """The memory that matched the topic and links to this source, when the source itself
    did not match."""


@dataclass(frozen=True)
class WhereRequest:
    topic: str
    vault_key: str | None = None
    system: str | None = None
    limit: int = 10


@dataclass(frozen=True)
class SourceMapDependencies:
    vaults: VaultRepository
    memories: MemoryRepository
    links: LinkRepository
    audit: AuditTrail
    clock: Clock
    tx: Transaction
    memory_service: MemoryService


class SourceMapService:
    def __init__(self, deps: SourceMapDependencies) -> None:
        self._deps = deps
        self._access = VaultAccess(deps.vaults)

    def link(
        self,
        principal: Principal,
        vault_key: str,
        from_id: UUID,
        to_id: UUID,
        relation: LinkRelation,
    ) -> MemoryLink:
        """Link two memories of one vault. Linking the same pair twice returns the first."""
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        if from_id == to_id:
            raise InvalidInputError("A memory cannot be linked to itself.")
        self._linkable(vault, from_id)
        self._linkable(vault, to_id)
        existing = self._deps.links.find(from_id, to_id, relation)
        if existing:
            return existing
        link = self._deps.links.add(vault.id, from_id, to_id, relation)
        self._record(principal, AuditAction.UPDATE, vault, from_id)
        self._deps.tx.commit()
        return link

    def unlink(self, principal: Principal, vault_key: str, link_id: UUID) -> None:
        vault = self._access.resolve(principal, vault_key, VaultAction.WRITE)
        link = self._deps.links.get(vault.id, link_id)
        if link is None:
            raise NotFoundError("Link not found.")
        self._deps.links.delete(link.id)
        self._record(principal, AuditAction.UPDATE, vault, link.from_id)
        self._deps.tx.commit()

    def links_of(
        self, principal: Principal, vault_key: str, memory_id: UUID
    ) -> Sequence[LinkedMemory]:
        """Active memories linked to ``memory_id``, in either direction."""
        vault = self._access.resolve(principal, vault_key, VaultAction.READ)
        if self._deps.memories.get(vault.id, memory_id) is None:
            raise NotFoundError("Memory not found.")
        linked = self._linked(vault, memory_id)
        self._record(principal, AuditAction.READ, vault, memory_id)
        self._deps.tx.commit()
        return linked

    def where_is(self, principal: Principal, request: WhereRequest) -> Sequence[SourceHit]:
        """Sources for a topic: those that match it, then those linked to memories that do."""
        limit = max(1, min(request.limit, MAX_WHERE_RESULTS))
        hits: list[SourceHit] = []
        for vault in self._vaults(principal, request.vault_key):
            hits.extend(self._where_in(principal, vault, request, limit))
        return hits[:limit]

    def _where_in(
        self, principal: Principal, vault: Vault, request: WhereRequest, limit: int
    ) -> list[SourceHit]:
        service = self._deps.memory_service
        sources = service.search(
            principal,
            vault.key,
            SearchRequest(
                text=request.topic, kind=MemoryKind.SOURCE, system=request.system, limit=limit
            ),
        )
        hits = [SourceHit(vault, source, self._linked(vault, source.id)) for source in sources]
        seen = {source.id for source in sources}
        related = service.search(
            principal, vault.key, SearchRequest(text=request.topic, limit=MAX_PAGE_SIZE // 4)
        )
        for memory in related:
            if memory.content is None or memory.content.kind is MemoryKind.SOURCE:
                continue
            for item in self._linked(vault, memory.id):
                source = item.memory
                if source.id in seen or not self._is_source(source, request.system):
                    continue
                seen.add(source.id)
                hits.append(SourceHit(vault, source, self._linked(vault, source.id), memory))
        return hits

    @staticmethod
    def _is_source(memory: Memory, system: str | None) -> bool:
        location = memory.content.location if memory.content else None
        return location is not None and (system is None or location.system == system)

    def _linked(self, vault: Vault, memory_id: UUID) -> list[LinkedMemory]:
        linked: list[LinkedMemory] = []
        for link in self._deps.links.of([memory_id]):
            outgoing = link.from_id == memory_id
            other = self._deps.memories.get(vault.id, link.to_id if outgoing else link.from_id)
            if other is not None and other.status is MemoryStatus.ACTIVE:
                linked.append(LinkedMemory(link, other, outgoing))
        return linked

    def _vaults(self, principal: Principal, vault_key: str | None) -> Sequence[Vault]:
        if vault_key is not None:
            return [self._access.resolve(principal, vault_key, VaultAction.READ)]
        return [
            vault
            for vault in self._deps.vaults.list(principal.vault_keys())
            if principal.can(vault.key, VaultAction.READ)
        ]

    def _linkable(self, vault: Vault, memory_id: UUID) -> Memory:
        memory = self._deps.memories.get(vault.id, memory_id)
        if memory is None:
            raise NotFoundError(f"Memory {memory_id} not found.")
        if memory.status is MemoryStatus.FORGOTTEN:
            raise MemoryForgottenError("A forgotten memory cannot be linked.")
        return memory

    def _record(
        self, principal: Principal, action: AuditAction, vault: Vault, memory_id: UUID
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

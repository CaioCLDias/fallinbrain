"""In-memory implementations of the service ports, for unit and API tests."""

import math
import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import count
from uuid import UUID, uuid4

from fallinbrain.api.deps import Repositories
from fallinbrain.domain.access import AuditEvent, Credential
from fallinbrain.domain.memory import (
    EMBEDDING_DIMENSION,
    CapturePolicy,
    LinkRelation,
    Location,
    Memory,
    MemoryContent,
    MemoryKind,
    MemoryLink,
    MemoryQuery,
    MemoryStatus,
    Project,
    Vault,
)
from fallinbrain.domain.oauth import PendingAuthorization, StoredToken
from fallinbrain.services.memories import DedupePolicy
from fallinbrain.services.ports import NewMemory, Similar, SimilarQuery, Vector


@dataclass
class FakeClock:
    current: datetime = field(default_factory=lambda: datetime(2026, 12, 30, 12, tzinfo=UTC))

    def now(self) -> datetime:
        self.current += timedelta(seconds=1)
        return self.current


@dataclass
class FakeTransaction:
    commits: int = 0

    def commit(self) -> None:
        self.commits += 1


class FakeVaultRepository:
    def __init__(self) -> None:
        self.rows: dict[int, Vault] = {}
        self._ids = count(1)

    def list(self, keys: frozenset[str] | None = None) -> Sequence[Vault]:
        vaults = sorted(self.rows.values(), key=lambda vault: vault.key)
        return [vault for vault in vaults if keys is None or vault.key in keys]

    def get_by_key(self, key: str) -> Vault | None:
        return next((vault for vault in self.rows.values() if vault.key == key), None)

    def add(self, key: str, name: str, policy: CapturePolicy, denylist: tuple[str, ...]) -> Vault:
        vault = Vault(next(self._ids), key, name, policy, denylist)
        self.rows[vault.id] = vault
        return vault

    def update(
        self, vault_id: int, name: str, policy: CapturePolicy, denylist: tuple[str, ...]
    ) -> Vault:
        vault = replace(self.rows[vault_id], name=name, policy=policy, denylist=denylist)
        self.rows[vault_id] = vault
        return vault


class FakeProjectRepository:
    def __init__(self) -> None:
        self.rows: dict[int, Project] = {}
        self._ids = count(1)

    def list(self, vault_id: int) -> Sequence[Project]:
        return sorted(
            (project for project in self.rows.values() if project.vault_id == vault_id),
            key=lambda project: project.key,
        )

    def get_by_key(self, vault_id: int, key: str) -> Project | None:
        return next(
            (p for p in self.rows.values() if p.vault_id == vault_id and p.key == key), None
        )

    def add(self, vault_id: int, key: str, name: str, git_remotes: tuple[str, ...]) -> Project:
        project = Project(next(self._ids), vault_id, key, name, git_remotes)
        self.rows[project.id] = project
        return project

    def find_by_remote(self, vault_ids: Sequence[int], remote: str) -> Sequence[Project]:
        return sorted(
            (p for p in self.rows.values() if p.vault_id in vault_ids and remote in p.git_remotes),
            key=lambda project: (project.vault_id, project.key),
        )


def _similar_candidate(memory: Memory, vault_id: int, query: SimilarQuery) -> bool:
    if memory.vault_id != vault_id or memory.status not in query.statuses:
        return False
    if query.any_project:
        project_ok = query.project_id is None or memory.project_id == query.project_id
    else:
        project_ok = memory.project_id == query.project_id
    return project_ok and _filters_match(memory, query.kind, query.system, query.tag)


def _filters_match(
    memory: Memory, kind: MemoryKind | None, system: str | None, tag: str | None
) -> bool:
    content = memory.content
    if kind is not None and (content is None or content.kind != kind):
        return False
    location = content.location if content else None
    if system is not None and (location is None or location.system != system):
        return False
    return tag is None or (content is not None and tag in content.tags)


class FakeMemoryRepository:
    def __init__(self, clock: FakeClock) -> None:
        self.rows: dict[UUID, Memory] = {}
        self.embeddings: dict[UUID, Vector] = {}
        self._clock = clock

    def add(self, memory: NewMemory) -> Memory:
        now = self._clock.now()
        stored = Memory(
            id=uuid4(),
            vault_id=memory.vault_id,
            project_id=memory.project_id,
            content=memory.content,
            status=memory.status,
            source=memory.source,
            created_at=now,
            updated_at=now,
            supersedes_id=memory.supersedes_id,
        )
        self.rows[stored.id] = stored
        if memory.embedding:
            self.embeddings[stored.id] = memory.embedding
        return stored

    def get(self, vault_id: int, memory_id: UUID) -> Memory | None:
        memory = self.rows.get(memory_id)
        return memory if memory and memory.vault_id == vault_id else None

    def search(self, vault_id: int, query: MemoryQuery) -> Sequence[Memory]:
        def matches(memory: Memory) -> bool:
            if memory.vault_id != vault_id or memory.status not in query.statuses:
                return False
            if query.project_id is not None and memory.project_id != query.project_id:
                return False
            content = memory.content
            if not _filters_match(memory, query.kind, query.system, query.tag):
                return False
            if query.text:
                text = content.searchable_text().lower() if content else ""
                return all(word in text for word in query.text.lower().split())
            return True

        found = sorted(
            filter(matches, self.rows.values()), key=lambda m: m.updated_at, reverse=True
        )
        return found[query.offset : query.offset + query.limit]

    def update(
        self,
        memory: Memory,
        *,
        content: MemoryContent | None,
        project_id: int | None,
        status: MemoryStatus,
        embedding: Vector | None,
    ) -> Memory:
        updated = replace(
            self.rows[memory.id],
            content=content,
            project_id=project_id,
            status=status,
            updated_at=self._clock.now(),
        )
        self.rows[memory.id] = updated
        if embedding:
            self.embeddings[memory.id] = embedding
        else:
            self.embeddings.pop(memory.id, None)
        return updated

    def find_by_location(
        self, vault_id: int, location: Location, statuses: tuple[MemoryStatus, ...]
    ) -> Sequence[Memory]:
        def same(memory: Memory) -> bool:
            found = memory.content.location if memory.content else None
            return (
                memory.vault_id == vault_id
                and memory.status in statuses
                and found is not None
                and (found.system, found.locator) == (location.system, location.locator)
            )

        return sorted(filter(same, self.rows.values()), key=lambda m: m.updated_at, reverse=True)

    def similar(self, vault_id: int, query: SimilarQuery) -> Sequence[Similar]:
        hits = [
            Similar(memory, sum(a * b for a, b in zip(vector, query.vector, strict=True)))
            for memory_id, vector in self.embeddings.items()
            if _similar_candidate(memory := self.rows[memory_id], vault_id, query)
        ]
        found = sorted(
            (hit for hit in hits if hit.similarity >= query.min_similarity),
            key=lambda hit: -hit.similarity,
        )
        return found[: query.limit]

    def set_status(self, memory_id: UUID, status: MemoryStatus) -> Memory:
        updated = replace(self.rows[memory_id], status=status, updated_at=self._clock.now())
        self.rows[memory_id] = updated
        return updated

    def without_embedding(self, limit: int) -> Sequence[Memory]:
        missing = [
            memory
            for memory in self.rows.values()
            if memory.content is not None and memory.id not in self.embeddings
        ]
        return missing[:limit]

    def set_embedding(self, memory_id: UUID, embedding: Vector) -> None:
        self.embeddings[memory_id] = embedding


class FakeEmbedder:
    """Hashed bag of words: texts sharing most words are close, unrelated ones are not.

    Deterministic and dependency-free; the real model's thresholds do not apply to it, so
    tests pass their own :class:`DedupePolicy` when they probe the boundaries.
    """

    def __init__(self) -> None:
        self.calls = 0

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        self.calls += 1
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> Vector:
        return self._vector(text)

    @staticmethod
    def _vector(text: str) -> Vector:
        counts = [0.0] * EMBEDDING_DIMENSION
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            counts[zlib.crc32(word.encode()) % EMBEDDING_DIMENSION] += 1.0
        norm = math.sqrt(sum(value * value for value in counts)) or 1.0
        return tuple(value / norm for value in counts)


class FakeOAuthRepository:
    def __init__(self) -> None:
        self.clients: dict[str, dict[str, object]] = {}
        self.pending: dict[str, PendingAuthorization] = {}
        self.tokens: dict[str, StoredToken] = {}

    def get_client(self, client_id: str) -> dict[str, object] | None:
        return self.clients.get(client_id)

    def add_client(self, client_id: str, info: dict[str, object]) -> None:
        self.clients[client_id] = info

    def count_clients(self) -> int:
        return len(self.clients)

    def add_pending(self, pending: PendingAuthorization) -> None:
        self.pending[pending.request_hash] = pending

    def get_pending(self, request_hash: str) -> PendingAuthorization | None:
        return self.pending.get(request_hash)

    def get_pending_by_code(self, code_hash: str) -> PendingAuthorization | None:
        return next((p for p in self.pending.values() if p.code_hash == code_hash), None)

    def save_pending(self, pending: PendingAuthorization) -> None:
        self.pending[pending.request_hash] = pending

    def mark_code_used(self, code_hash: str, at: datetime) -> bool:
        pending = self.get_pending_by_code(code_hash)
        if pending is None or pending.used_at is not None:
            return False
        self.pending[pending.request_hash] = replace(pending, used_at=at)
        return True

    def add_token(self, token: StoredToken) -> None:
        self.tokens[token.token_hash] = token

    def get_token(self, token_hash: str) -> StoredToken | None:
        return self.tokens.get(token_hash)

    def mark_rotated(self, token_hash: str, at: datetime) -> bool:
        token = self.tokens.get(token_hash)
        if token is None or token.rotated_at is not None:
            return False
        self.tokens[token_hash] = replace(token, rotated_at=at)
        return True

    def delete_expired(self, before: datetime) -> int:
        tokens = [key for key, token in self.tokens.items() if token.expires_at < before]
        requests = [key for key, item in self.pending.items() if item.expires_at < before]
        for key in tokens:
            del self.tokens[key]
        for key in requests:
            del self.pending[key]
        return len(tokens) + len(requests)


class FakeCredentialRepository:
    def __init__(self, clock: FakeClock) -> None:
        self.rows: dict[UUID, Credential] = {}
        self.hashes: dict[str, UUID] = {}
        self._clock = clock

    def list(self) -> Sequence[Credential]:
        return sorted(self.rows.values(), key=lambda credential: credential.created_at)

    def get(self, credential_id: UUID) -> Credential | None:
        return self.rows.get(credential_id)

    def get_by_token_hash(self, token_hash: str) -> Credential | None:
        credential_id = self.hashes.get(token_hash)
        return self.rows.get(credential_id) if credential_id else None

    def add(
        self, name: str, token_prefix: str, token_hash: str, scopes: frozenset[str]
    ) -> Credential:
        credential = Credential(uuid4(), name, token_prefix, scopes, self._clock.now())
        self.rows[credential.id] = credential
        self.hashes[token_hash] = credential.id
        return credential

    def touch(self, credential_id: UUID, at: datetime) -> None:
        self.rows[credential_id] = replace(self.rows[credential_id], last_used_at=at)

    def revoke(self, credential_id: UUID, at: datetime) -> Credential:
        self.rows[credential_id] = replace(self.rows[credential_id], revoked_at=at)
        return self.rows[credential_id]


@dataclass
class FakeAuditTrail:
    events: list[AuditEvent] = field(default_factory=list)

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


class FakeLinkRepository:
    def __init__(self, clock: FakeClock) -> None:
        self.rows: dict[UUID, MemoryLink] = {}
        self._clock = clock

    def add(self, vault_id: int, from_id: UUID, to_id: UUID, relation: LinkRelation) -> MemoryLink:
        link = MemoryLink(uuid4(), vault_id, from_id, to_id, relation, self._clock.now())
        self.rows[link.id] = link
        return link

    def get(self, vault_id: int, link_id: UUID) -> MemoryLink | None:
        link = self.rows.get(link_id)
        return link if link and link.vault_id == vault_id else None

    def find(self, from_id: UUID, to_id: UUID, relation: LinkRelation) -> MemoryLink | None:
        return next(
            (
                link
                for link in self.rows.values()
                if (link.from_id, link.to_id, link.relation) == (from_id, to_id, relation)
            ),
            None,
        )

    def of(self, memory_ids: Sequence[UUID]) -> Sequence[MemoryLink]:
        ids = set(memory_ids)
        return [link for link in self.rows.values() if link.from_id in ids or link.to_id in ids]

    def delete(self, link_id: UUID) -> None:
        self.rows.pop(link_id, None)

    def delete_for(self, memory_id: UUID) -> None:
        for link in self.of([memory_id]):
            self.delete(link.id)

    def move(self, old_id: UUID, new_id: UUID) -> None:
        for link in self.of([old_id]):
            from_id = new_id if link.from_id == old_id else link.from_id
            to_id = new_id if link.to_id == old_id else link.to_id
            self.delete(link.id)
            if from_id != to_id and not self.find(from_id, to_id, link.relation):
                self.rows[link.id] = replace(link, from_id=from_id, to_id=to_id)


@dataclass
class FakeStore:
    """Every fake repository, sharing one clock, plus a :class:`Repositories` view."""

    clock: FakeClock = field(default_factory=FakeClock)
    tx: FakeTransaction = field(default_factory=FakeTransaction)
    audit: FakeAuditTrail = field(default_factory=FakeAuditTrail)
    vaults: FakeVaultRepository = field(default_factory=FakeVaultRepository)
    projects: FakeProjectRepository = field(default_factory=FakeProjectRepository)
    memories: FakeMemoryRepository = field(init=False)
    credentials: FakeCredentialRepository = field(init=False)
    links: FakeLinkRepository = field(init=False)
    oauth: FakeOAuthRepository = field(default_factory=FakeOAuthRepository)
    embedder: "FakeEmbedder | None" = None
    """Off by default; dedupe and hybrid-search tests switch it on."""
    dedupe: DedupePolicy = field(default_factory=DedupePolicy)

    def __post_init__(self) -> None:
        self.memories = FakeMemoryRepository(self.clock)
        self.credentials = FakeCredentialRepository(self.clock)
        self.links = FakeLinkRepository(self.clock)

    def repositories(self) -> Repositories:
        return Repositories(
            vaults=self.vaults,
            projects=self.projects,
            memories=self.memories,
            credentials=self.credentials,
            audit=self.audit,
            tx=self.tx,
            oauth=self.oauth,
            links=self.links,
            embedder=self.embedder,
            dedupe=self.dedupe,
        )

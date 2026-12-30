"""In-memory implementations of the service ports, for unit and API tests."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import count
from uuid import UUID, uuid4

from fallinbrain.api.deps import Repositories
from fallinbrain.domain.access import AuditEvent, Credential
from fallinbrain.domain.memory import (
    CapturePolicy,
    Memory,
    MemoryContent,
    MemoryQuery,
    MemoryStatus,
    Project,
    Vault,
)
from fallinbrain.services.ports import NewMemory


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


class FakeMemoryRepository:
    def __init__(self, clock: FakeClock) -> None:
        self.rows: dict[UUID, Memory] = {}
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
        )
        self.rows[stored.id] = stored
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
            if query.kind is not None and (content is None or content.kind != query.kind):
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
    ) -> Memory:
        updated = replace(
            self.rows[memory.id],
            content=content,
            project_id=project_id,
            status=status,
            updated_at=self._clock.now(),
        )
        self.rows[memory.id] = updated
        return updated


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

    def __post_init__(self) -> None:
        self.memories = FakeMemoryRepository(self.clock)
        self.credentials = FakeCredentialRepository(self.clock)

    def repositories(self) -> Repositories:
        return Repositories(
            vaults=self.vaults,
            projects=self.projects,
            memories=self.memories,
            credentials=self.credentials,
            audit=self.audit,
            tx=self.tx,
        )

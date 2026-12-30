"""Ports the services depend on. Repositories and adapters implement them."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from fallinbrain.domain.access import AuditEvent, Credential
from fallinbrain.domain.memory import (
    CapturePolicy,
    LinkRelation,
    Location,
    Memory,
    MemoryContent,
    MemoryKind,
    MemoryLink,
    MemoryQuery,
    MemorySource,
    MemoryStatus,
    Project,
    Vault,
)
from fallinbrain.domain.oauth import PendingAuthorization, StoredToken


class Transaction(Protocol):
    def commit(self) -> None: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class VaultRepository(Protocol):
    def list(self, keys: frozenset[str] | None = None) -> Sequence[Vault]: ...
    def get_by_key(self, key: str) -> Vault | None: ...
    def add(
        self, key: str, name: str, policy: CapturePolicy, denylist: tuple[str, ...]
    ) -> Vault: ...
    def update(
        self, vault_id: int, name: str, policy: CapturePolicy, denylist: tuple[str, ...]
    ) -> Vault: ...


class ProjectRepository(Protocol):
    def list(self, vault_id: int) -> Sequence[Project]: ...
    def get_by_key(self, vault_id: int, key: str) -> Project | None: ...
    def add(self, vault_id: int, key: str, name: str, git_remotes: tuple[str, ...]) -> Project: ...
    def find_by_remote(self, vault_ids: Sequence[int], remote: str) -> Sequence[Project]: ...


@dataclass(frozen=True)
class NewMemory:
    vault_id: int
    project_id: int | None
    content: MemoryContent
    status: MemoryStatus
    source: MemorySource
    embedding: "Vector | None" = None
    supersedes_id: UUID | None = None


Vector = tuple[float, ...]
"""A normalised embedding of a memory's title and body."""


@dataclass(frozen=True)
class SimilarQuery:
    """Nearest neighbours by cosine similarity inside one vault.

    With ``any_project`` false the project must equal ``project_id`` exactly (``None``
    matches only vault-level memories), which is what dedupe needs. Search sets it true and
    filters by project only when ``project_id`` is given.
    """

    vector: Vector
    statuses: tuple[MemoryStatus, ...] = (MemoryStatus.ACTIVE,)
    project_id: int | None = None
    any_project: bool = False
    kind: MemoryKind | None = None
    system: str | None = None
    tag: str | None = None
    min_similarity: float = 0.0
    limit: int = 10


@dataclass(frozen=True)
class Similar:
    memory: Memory
    similarity: float


class MemoryRepository(Protocol):
    def add(self, memory: NewMemory) -> Memory: ...
    def get(self, vault_id: int, memory_id: UUID) -> Memory | None: ...
    def search(self, vault_id: int, query: MemoryQuery) -> Sequence[Memory]: ...
    def similar(self, vault_id: int, query: SimilarQuery) -> Sequence[Similar]: ...
    def update(
        self,
        memory: Memory,
        *,
        content: MemoryContent | None,
        project_id: int | None,
        status: MemoryStatus,
        embedding: Vector | None,
    ) -> Memory: ...
    def set_status(self, memory_id: UUID, status: MemoryStatus) -> Memory: ...
    def without_embedding(self, limit: int) -> Sequence[Memory]: ...
    def set_embedding(self, memory_id: UUID, embedding: Vector) -> None: ...
    def find_by_location(
        self, vault_id: int, location: Location, statuses: tuple[MemoryStatus, ...]
    ) -> Sequence[Memory]:
        """Source memories pointing at the same system and locator (the url is ignored)."""
        ...


class LinkRepository(Protocol):
    def add(
        self, vault_id: int, from_id: UUID, to_id: UUID, relation: LinkRelation
    ) -> MemoryLink: ...
    def get(self, vault_id: int, link_id: UUID) -> MemoryLink | None: ...
    def find(self, from_id: UUID, to_id: UUID, relation: LinkRelation) -> MemoryLink | None: ...
    def of(self, memory_ids: Sequence[UUID]) -> Sequence[MemoryLink]:
        """Every link that starts or ends at one of these memories."""
        ...

    def delete(self, link_id: UUID) -> None: ...
    def delete_for(self, memory_id: UUID) -> None: ...
    def move(self, old_id: UUID, new_id: UUID) -> None:
        """Re-point links from ``old_id`` to ``new_id``; duplicates and self-links go."""
        ...


class Embedder(Protocol):
    """Turns texts into normalised vectors of ``EMBEDDING_DIMENSION`` floats."""

    def embed(self, texts: Sequence[str]) -> list[Vector]: ...
    def embed_query(self, text: str) -> Vector: ...


class CredentialRepository(Protocol):
    def list(self) -> Sequence[Credential]: ...
    def get(self, credential_id: UUID) -> Credential | None: ...
    def get_by_token_hash(self, token_hash: str) -> Credential | None: ...
    def add(
        self, name: str, token_prefix: str, token_hash: str, scopes: frozenset[str]
    ) -> Credential: ...
    def touch(self, credential_id: UUID, at: datetime) -> None: ...
    def revoke(self, credential_id: UUID, at: datetime) -> Credential: ...


class AuditTrail(Protocol):
    def record(self, event: AuditEvent) -> None: ...


@dataclass(frozen=True)
class Finding:
    """A secret-scanner hit. Names the rule only, never the matched text."""

    rule: str


class SecretScanner(Protocol):
    def scan(self, text: str) -> Sequence[Finding]: ...


class TokenIssuer(Protocol):
    """Mints opaque tokens and hashes them for storage and lookup."""

    def new_token(self) -> tuple[str, str]:
        """Return ``(token, display_prefix)``. The token is shown to the owner once."""
        ...

    def hash(self, token: str) -> str: ...


class OAuthRepository(Protocol):
    """OAuth clients, authorization requests and tokens. Secrets are stored hashed."""

    def get_client(self, client_id: str) -> dict[str, object] | None: ...
    def add_client(self, client_id: str, info: dict[str, object]) -> None: ...
    def count_clients(self) -> int: ...
    def add_pending(self, pending: PendingAuthorization) -> None: ...
    def get_pending(self, request_hash: str) -> PendingAuthorization | None: ...
    def get_pending_by_code(self, code_hash: str) -> PendingAuthorization | None: ...
    def save_pending(self, pending: PendingAuthorization) -> None: ...
    def mark_code_used(self, code_hash: str, at: datetime) -> bool:
        """Set ``used_at`` if still unset; False when the code was already used."""
        ...

    def add_token(self, token: StoredToken) -> None: ...
    def get_token(self, token_hash: str) -> StoredToken | None: ...
    def mark_rotated(self, token_hash: str, at: datetime) -> bool:
        """Set ``rotated_at`` if still unset; False when it was already rotated."""
        ...

    def delete_expired(self, before: datetime) -> int: ...

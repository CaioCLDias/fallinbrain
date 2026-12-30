"""Ports the services depend on. Repositories and adapters implement them."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from fallinbrain.domain.access import AuditEvent, Credential
from fallinbrain.domain.memory import (
    CapturePolicy,
    Memory,
    MemoryContent,
    MemoryQuery,
    MemorySource,
    MemoryStatus,
    Project,
    Vault,
)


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


class MemoryRepository(Protocol):
    def add(self, memory: NewMemory) -> Memory: ...
    def get(self, vault_id: int, memory_id: UUID) -> Memory | None: ...
    def search(self, vault_id: int, query: MemoryQuery) -> Sequence[Memory]: ...
    def update(
        self,
        memory: Memory,
        *,
        content: MemoryContent | None,
        project_id: int | None,
        status: MemoryStatus,
    ) -> Memory: ...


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

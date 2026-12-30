"""Vaults, projects and memories."""

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from fallinbrain.core.errors import InvalidInputError

KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
MAX_TITLE_LENGTH = 200
MAX_BODY_LENGTH = 1500
MAX_TAGS = 20
MAX_TAG_LENGTH = 50
EMBEDDING_DIMENSION = 384  # BAAI/bge-small-en-v1.5


class CapturePolicy(StrEnum):
    AUTO = "auto"
    REVIEW = "review"


class MemoryKind(StrEnum):
    FACT = "fact"
    DECISION = "decision"
    SOLUTION = "solution"
    PREFERENCE = "preference"
    HOWTO = "howto"


class MemoryStatus(StrEnum):
    ACTIVE = "active"
    PENDING_REVIEW = "pending_review"
    SUPERSEDED = "superseded"
    FORGOTTEN = "forgotten"


def validate_key(key: str, what: str) -> str:
    """Keys are lowercase slugs: they appear in URLs and in scopes."""
    if not KEY_PATTERN.fullmatch(key):
        raise InvalidInputError(
            f"Invalid {what} key: use 1-63 lowercase letters, digits or hyphens."
        )
    return key


def normalise_git_remote(remote: str) -> str:
    """Reduce any git remote URL to ``host/owner/repo`` in lowercase.

    ``git@github.com:Owner/Repo.git`` and ``https://user@github.com/owner/repo`` both
    become ``github.com/owner/repo``.
    """
    value = remote.strip().lower().rstrip("/")
    value = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value)
    value = re.sub(r"^[^@/]+@", "", value)
    value = re.sub(r"^([^/:]+):(?!\d+/)", r"\1/", value)
    value = re.sub(r"^([^/:]+):\d+/", r"\1/", value)
    value = re.sub(r"\.git$", "", value)
    return value.strip("/")


@dataclass(frozen=True)
class Vault:
    id: int
    key: str
    name: str
    policy: CapturePolicy
    denylist: tuple[str, ...] = ()


@dataclass(frozen=True)
class Project:
    id: int
    vault_id: int
    key: str
    name: str
    git_remotes: tuple[str, ...] = ()


@dataclass(frozen=True)
class MemorySource:
    """Where a memory came from. The session id is stored hashed by the client."""

    client: str
    session_hash: str | None = None
    captured_at: datetime | None = None


@dataclass(frozen=True)
class MemoryContent:
    """The editable part of a memory, validated on construction."""

    kind: MemoryKind
    title: str
    body: str
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.title.strip() or len(self.title) > MAX_TITLE_LENGTH:
            raise InvalidInputError(f"Title must have 1-{MAX_TITLE_LENGTH} characters.")
        if not self.body.strip() or len(self.body) > MAX_BODY_LENGTH:
            raise InvalidInputError(
                f"Body must have 1-{MAX_BODY_LENGTH} characters: store distilled notes only."
            )
        if len(self.tags) > MAX_TAGS or any(
            not tag.strip() or len(tag) > MAX_TAG_LENGTH for tag in self.tags
        ):
            raise InvalidInputError(
                f"Use at most {MAX_TAGS} tags of 1-{MAX_TAG_LENGTH} characters."
            )

    def searchable_text(self) -> str:
        return "\n".join([self.title, self.body, *self.tags])


@dataclass(frozen=True)
class Memory:
    id: UUID
    vault_id: int
    project_id: int | None
    content: MemoryContent | None
    status: MemoryStatus
    source: MemorySource
    created_at: datetime
    updated_at: datetime
    supersedes_id: UUID | None = None


@dataclass(frozen=True)
class MemoryQuery:
    """Filters for listing and searching memories inside one vault."""

    text: str | None = None
    project_id: int | None = None
    kind: MemoryKind | None = None
    statuses: tuple[MemoryStatus, ...] = (MemoryStatus.ACTIVE,)
    limit: int = 20
    offset: int = 0

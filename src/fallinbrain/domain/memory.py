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
SYSTEM_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_LOCATOR_LENGTH = 300
MAX_URL_LENGTH = 500
_URL_PATTERN = re.compile(r"^https?://[^\s/@]+(/\S*)?$", re.IGNORECASE)


class CapturePolicy(StrEnum):
    AUTO = "auto"
    REVIEW = "review"


class MemoryKind(StrEnum):
    FACT = "fact"
    DECISION = "decision"
    SOLUTION = "solution"
    PREFERENCE = "preference"
    HOWTO = "howto"
    SOURCE = "source"
    """Where something lives in another system; carries a :class:`Location`."""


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
class Location:
    """A pointer into another system: never the data itself, never a credential.

    ``system`` names the system (``postgres``, ``slack``, ``kanban``, ``datadog``...),
    ``locator`` says where inside it (``billing.invoices.status``, ``#support > thread``,
    ``service:checkout env:prod``) and ``url`` optionally links to it. A URL with a user or
    password in it is refused: credentials never belong in a pointer.
    """

    system: str
    locator: str
    url: str | None = None

    def __post_init__(self) -> None:
        if not SYSTEM_PATTERN.fullmatch(self.system):
            raise InvalidInputError(
                "Invalid location system: use 1-40 lowercase letters, digits or hyphens."
            )
        if (
            not self.locator.strip()
            or len(self.locator) > MAX_LOCATOR_LENGTH
            or "\n" in self.locator
        ):
            raise InvalidInputError(
                f"Location locator must be one line of 1-{MAX_LOCATOR_LENGTH} characters."
            )
        if self.url is not None and (
            len(self.url) > MAX_URL_LENGTH or not _URL_PATTERN.fullmatch(self.url)
        ):
            raise InvalidInputError(
                f"Location url must be an http(s) link of at most {MAX_URL_LENGTH} characters, "
                "without user or password."
            )

    def text(self) -> str:
        return " ".join(part for part in (self.system, self.locator, self.url) if part)

    def search_text(self) -> str:
        """``text()`` plus the locator split into words: full-text search reads
        ``shop.orders.status`` as one host-like token, so ``status`` alone would not match."""
        return f"{self.text()} {' '.join(re.findall(r'[^\W_]+', self.locator))}"


@dataclass(frozen=True)
class MemoryContent:
    """The editable part of a memory, validated on construction."""

    kind: MemoryKind
    title: str
    body: str
    tags: tuple[str, ...] = ()
    location: Location | None = None

    def __post_init__(self) -> None:
        if self.kind is MemoryKind.SOURCE and self.location is None:
            raise InvalidInputError("A source memory needs a location (system and locator).")
        if self.kind is not MemoryKind.SOURCE and self.location is not None:
            raise InvalidInputError("Only source memories carry a location.")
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
        location = [self.location.search_text()] if self.location else []
        return "\n".join([self.title, self.body, *location, *self.tags])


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
    system: str | None = None
    tag: str | None = None
    statuses: tuple[MemoryStatus, ...] = (MemoryStatus.ACTIVE,)
    limit: int = 20
    offset: int = 0


class LinkRelation(StrEnum):
    """How two memories of one vault relate. Read as ``from <relation> to``."""

    RELATES_TO = "relates_to"
    DOCUMENTED_IN = "documented_in"
    DISCUSSED_IN = "discussed_in"
    IMPLEMENTED_BY = "implemented_by"


@dataclass(frozen=True)
class MemoryLink:
    id: UUID
    vault_id: int
    from_id: UUID
    to_id: UUID
    relation: LinkRelation
    created_at: datetime

"""Request and response bodies of the REST API."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from fallinbrain.domain.access import Credential
from fallinbrain.domain.memory import (
    MAX_BODY_LENGTH,
    MAX_LOCATOR_LENGTH,
    MAX_TAGS,
    MAX_TITLE_LENGTH,
    MAX_URL_LENGTH,
    CapturePolicy,
    LinkRelation,
    Location,
    Memory,
    MemoryKind,
    MemoryStatus,
    Project,
    Vault,
)
from fallinbrain.services.memories import SaveOutcome
from fallinbrain.services.sources import LinkedMemory, SourceHit


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Vaults and projects


class VaultCreate(StrictModel):
    key: str = Field(min_length=1, max_length=63)
    name: str = Field(min_length=1, max_length=100)
    policy: CapturePolicy = CapturePolicy.REVIEW
    denylist: list[str] = Field(default_factory=list)


class VaultUpdate(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    policy: CapturePolicy | None = None
    denylist: list[str] | None = None


class VaultOut(BaseModel):
    key: str
    name: str
    policy: CapturePolicy
    denylist_size: int

    @classmethod
    def of(cls, vault: Vault) -> "VaultOut":
        # The terms themselves are not echoed: they often name clients or internal hosts.
        return cls(
            key=vault.key, name=vault.name, policy=vault.policy, denylist_size=len(vault.denylist)
        )


class ProjectCreate(StrictModel):
    key: str = Field(min_length=1, max_length=63)
    name: str = Field(min_length=1, max_length=100)
    git_remotes: list[str] = Field(default_factory=list, max_length=20)


class ProjectOut(BaseModel):
    key: str
    name: str
    git_remotes: list[str]

    @classmethod
    def of(cls, project: Project) -> "ProjectOut":
        return cls(key=project.key, name=project.name, git_remotes=list(project.git_remotes))


# Memories


class SourceIn(StrictModel):
    client: str = Field(min_length=1, max_length=100)
    session_hash: str | None = Field(default=None, max_length=128)
    captured_at: datetime | None = None


class LocationIn(StrictModel):
    system: str = Field(
        min_length=1, max_length=40, description="postgres, slack, kanban, datadog, sheet..."
    )
    locator: str = Field(
        min_length=1,
        max_length=MAX_LOCATOR_LENGTH,
        description="Where inside it: schema.table.column, channel and thread, log query...",
    )
    url: str | None = Field(default=None, max_length=MAX_URL_LENGTH)

    def to_domain(self) -> Location:
        return Location(self.system, self.locator, self.url)


class LocationOut(BaseModel):
    system: str
    locator: str
    url: str | None

    @classmethod
    def of(cls, location: Location | None) -> "LocationOut | None":
        if location is None:
            return None
        return cls(system=location.system, locator=location.locator, url=location.url)


class MemoryCreate(StrictModel):
    kind: MemoryKind
    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    body: str = Field(min_length=1, max_length=MAX_BODY_LENGTH)
    tags: list[str] = Field(default_factory=list, max_length=MAX_TAGS)
    location: LocationIn | None = Field(
        default=None, description="Required for kind `source`, refused for the other kinds"
    )
    project: str | None = Field(default=None, max_length=63)
    git_remote: str | None = Field(
        default=None,
        max_length=500,
        description="Used to find the project when `project` is not given",
    )
    source: SourceIn


class MemoryUpdate(StrictModel):
    kind: MemoryKind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=MAX_TITLE_LENGTH)
    body: str | None = Field(default=None, min_length=1, max_length=MAX_BODY_LENGTH)
    tags: list[str] | None = Field(default=None, max_length=MAX_TAGS)
    location: LocationIn | None = Field(default=None, description="New location of a source memory")
    project: str | None = Field(
        default=None,
        max_length=63,
        description="Move to this project. Send an empty string to detach from any project.",
    )


class SourceOut(BaseModel):
    client: str
    captured_at: datetime | None


class MemoryOut(BaseModel):
    id: UUID
    vault: str
    project: str | None
    status: MemoryStatus
    kind: MemoryKind | None
    title: str | None
    body: str | None
    tags: list[str]
    location: LocationOut | None = None
    source: SourceOut
    supersedes: UUID | None = Field(default=None, description="The memory this one replaced")
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, memory: Memory, vault_key: str, project_keys: dict[int, str]) -> "MemoryOut":
        content = memory.content
        return cls(
            id=memory.id,
            vault=vault_key,
            project=project_keys.get(memory.project_id) if memory.project_id else None,
            status=memory.status,
            kind=content.kind if content else None,
            title=content.title if content else None,
            body=content.body if content else None,
            tags=list(content.tags) if content else [],
            location=LocationOut.of(content.location if content else None),
            source=SourceOut(client=memory.source.client, captured_at=memory.source.captured_at),
            supersedes=memory.supersedes_id,
            created_at=memory.created_at,
            updated_at=memory.updated_at,
        )


class SavedMemoryOut(MemoryOut):
    outcome: SaveOutcome = Field(
        description="created; duplicate (nothing stored, `id` is the existing memory); or "
        "superseded (`related` was replaced, at once in auto vaults, on acceptance in review "
        "vaults)"
    )
    related: UUID | None = None


# Source map


class LinkCreate(StrictModel):
    to: UUID = Field(description="The memory this one points to, in the same vault")
    relation: LinkRelation = LinkRelation.RELATES_TO


class LinkOut(BaseModel):
    id: UUID
    vault: str
    from_id: UUID
    to_id: UUID
    relation: LinkRelation
    created_at: datetime


class LinkedMemoryOut(BaseModel):
    link: LinkOut
    direction: str = Field(description="outgoing (this memory -> other) or incoming")
    memory: MemoryOut

    @classmethod
    def of(
        cls, item: LinkedMemory, vault_key: str, project_keys: dict[int, str]
    ) -> "LinkedMemoryOut":
        link = item.link
        return cls(
            link=LinkOut(
                id=link.id,
                vault=vault_key,
                from_id=link.from_id,
                to_id=link.to_id,
                relation=link.relation,
                created_at=link.created_at,
            ),
            direction="outgoing" if item.outgoing else "incoming",
            memory=MemoryOut.of(item.memory, vault_key, project_keys),
        )


class SourceHitOut(BaseModel):
    source: MemoryOut
    via: MemoryOut | None = Field(
        default=None, description="The memory that matched and links to this source"
    )
    linked: list[LinkedMemoryOut]

    @classmethod
    def of(cls, hit: SourceHit, project_keys: dict[int, str]) -> "SourceHitOut":
        key = hit.vault.key
        return cls(
            source=MemoryOut.of(hit.source, key, project_keys),
            via=MemoryOut.of(hit.via, key, project_keys) if hit.via else None,
            linked=[LinkedMemoryOut.of(item, key, project_keys) for item in hit.linked],
        )


# Credentials


class CredentialCreate(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=50)


class CredentialOut(BaseModel):
    id: UUID
    name: str
    token_prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None

    @classmethod
    def of(cls, credential: Credential) -> "CredentialOut":
        return cls(
            id=credential.id,
            name=credential.name,
            token_prefix=credential.token_prefix,
            scopes=sorted(credential.scopes),
            created_at=credential.created_at,
            last_used_at=credential.last_used_at,
            revoked_at=credential.revoked_at,
        )


class IssuedCredentialOut(CredentialOut):
    token: str = Field(description="Shown once. Store it in a keychain or secret manager.")


# Context


class ContextOut(BaseModel):
    text: str = Field(description="Briefing rendered as a labelled block of stored data")
    memories: int = Field(description="Number of memories in the briefing")

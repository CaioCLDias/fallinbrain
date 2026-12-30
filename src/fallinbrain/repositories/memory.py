"""SQLAlchemy repositories for vaults, projects and memories."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, desc, func, or_, select, update
from sqlalchemy.orm import Session

from fallinbrain.domain.memory import (
    CapturePolicy,
    LinkRelation,
    Location,
    Memory,
    MemoryContent,
    MemoryLink,
    MemoryQuery,
    MemorySource,
    MemoryStatus,
    Project,
    Vault,
)
from fallinbrain.models import MemoryLinkRow, MemoryRow, ProjectRow, VaultRow
from fallinbrain.services.ports import NewMemory, Similar, SimilarQuery, Vector

SEARCH_CONFIG = "english"


def _vault(row: VaultRow) -> Vault:
    return Vault(row.id, row.key, row.name, row.policy, tuple(row.denylist or ()))


def _project(row: ProjectRow) -> Project:
    return Project(row.id, row.vault_id, row.key, row.name, tuple(row.git_remotes or ()))


def _memory(row: MemoryRow) -> Memory:
    content = None
    if row.kind is not None and row.title is not None and row.body is not None:
        location = None
        if row.location_system and row.location_locator:
            location = Location(row.location_system, row.location_locator, row.location_url)
        content = MemoryContent(row.kind, row.title, row.body, tuple(row.tags or ()), location)
    return Memory(
        id=row.id,
        vault_id=row.vault_id,
        project_id=row.project_id,
        content=content,
        status=row.status,
        source=MemorySource(row.source_client, row.source_session_hash, row.captured_at),
        created_at=row.created_at,
        updated_at=row.updated_at,
        supersedes_id=row.supersedes_id,
    )


class SqlAlchemyVaultRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list(self, keys: frozenset[str] | None = None) -> Sequence[Vault]:
        statement = select(VaultRow).order_by(VaultRow.key)
        if keys is not None:
            statement = statement.where(VaultRow.key.in_(keys))
        return [_vault(row) for row in self._session.scalars(statement)]

    def get_by_key(self, key: str) -> Vault | None:
        row = self._session.scalar(select(VaultRow).where(VaultRow.key == key))
        return _vault(row) if row else None

    def add(self, key: str, name: str, policy: CapturePolicy, denylist: tuple[str, ...]) -> Vault:
        row = VaultRow(key=key, name=name, policy=policy, denylist=list(denylist))
        self._session.add(row)
        self._session.flush()
        return _vault(row)

    def update(
        self, vault_id: int, name: str, policy: CapturePolicy, denylist: tuple[str, ...]
    ) -> Vault:
        row = self._session.get_one(VaultRow, vault_id)
        row.name, row.policy, row.denylist = name, policy, list(denylist)
        self._session.flush()
        return _vault(row)


class SqlAlchemyProjectRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list(self, vault_id: int) -> Sequence[Project]:
        statement = (
            select(ProjectRow).where(ProjectRow.vault_id == vault_id).order_by(ProjectRow.key)
        )
        return [_project(row) for row in self._session.scalars(statement)]

    def get_by_key(self, vault_id: int, key: str) -> Project | None:
        row = self._session.scalar(
            select(ProjectRow).where(ProjectRow.vault_id == vault_id, ProjectRow.key == key)
        )
        return _project(row) if row else None

    def add(self, vault_id: int, key: str, name: str, git_remotes: tuple[str, ...]) -> Project:
        row = ProjectRow(vault_id=vault_id, key=key, name=name, git_remotes=list(git_remotes))
        self._session.add(row)
        self._session.flush()
        return _project(row)

    def find_by_remote(self, vault_ids: Sequence[int], remote: str) -> Sequence[Project]:
        if not vault_ids:
            return []
        statement = (
            select(ProjectRow)
            .where(ProjectRow.vault_id.in_(vault_ids), ProjectRow.git_remotes.contains([remote]))
            .order_by(ProjectRow.vault_id, ProjectRow.key)
        )
        return [_project(row) for row in self._session.scalars(statement)]


class SqlAlchemyMemoryRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, memory: NewMemory) -> Memory:
        row = MemoryRow(
            vault_id=memory.vault_id,
            project_id=memory.project_id,
            status=memory.status,
            source_client=memory.source.client,
            source_session_hash=memory.source.session_hash,
            captured_at=memory.source.captured_at,
            supersedes_id=memory.supersedes_id,
            embedding=list(memory.embedding) if memory.embedding else None,
        )
        self._apply_content(row, memory.content)
        self._session.add(row)
        self._session.flush()
        self._session.refresh(row)
        return _memory(row)

    def get(self, vault_id: int, memory_id: UUID) -> Memory | None:
        row = self._session.scalar(
            select(MemoryRow).where(MemoryRow.vault_id == vault_id, MemoryRow.id == memory_id)
        )
        return _memory(row) if row else None

    def search(self, vault_id: int, query: MemoryQuery) -> Sequence[Memory]:
        statement = select(MemoryRow).where(
            MemoryRow.vault_id == vault_id, MemoryRow.status.in_(query.statuses)
        )
        if query.project_id is not None:
            statement = statement.where(MemoryRow.project_id == query.project_id)
        if query.kind is not None:
            statement = statement.where(MemoryRow.kind == query.kind)
        if query.system is not None:
            statement = statement.where(MemoryRow.location_system == query.system)
        if query.tag is not None:
            statement = statement.where(MemoryRow.tags.contains([query.tag]))
        if query.text:
            ts_query = func.websearch_to_tsquery(SEARCH_CONFIG, query.text)
            statement = statement.where(MemoryRow.search_vector.op("@@")(ts_query)).order_by(
                desc(func.ts_rank(MemoryRow.search_vector, ts_query)),
                desc(MemoryRow.updated_at),
            )
        else:
            statement = statement.order_by(desc(MemoryRow.updated_at))
        statement = statement.limit(query.limit).offset(query.offset)
        return [_memory(row) for row in self._session.scalars(statement)]

    def similar(self, vault_id: int, query: SimilarQuery) -> Sequence[Similar]:
        distance = MemoryRow.embedding.cosine_distance(list(query.vector))
        statement = select(MemoryRow, distance.label("distance")).where(
            MemoryRow.vault_id == vault_id,
            MemoryRow.status.in_(query.statuses),
            MemoryRow.embedding.is_not(None),
            distance <= 1 - query.min_similarity,
        )
        if not query.any_project:
            statement = statement.where(MemoryRow.project_id.is_not_distinct_from(query.project_id))
        elif query.project_id is not None:
            statement = statement.where(MemoryRow.project_id == query.project_id)
        if query.kind is not None:
            statement = statement.where(MemoryRow.kind == query.kind)
        if query.system is not None:
            statement = statement.where(MemoryRow.location_system == query.system)
        if query.tag is not None:
            statement = statement.where(MemoryRow.tags.contains([query.tag]))
        statement = statement.order_by(distance).limit(query.limit)
        return [
            Similar(_memory(row), 1 - float(dist)) for row, dist in self._session.execute(statement)
        ]

    def set_status(self, memory_id: UUID, status: MemoryStatus) -> Memory:
        row = self._session.get_one(MemoryRow, memory_id)
        row.status = status
        self._session.flush()
        self._session.refresh(row)
        return _memory(row)

    def without_embedding(self, limit: int) -> Sequence[Memory]:
        statement = (
            select(MemoryRow)
            .where(MemoryRow.embedding.is_(None), MemoryRow.title.is_not(None))
            .order_by(MemoryRow.created_at)
            .limit(limit)
        )
        return [_memory(row) for row in self._session.scalars(statement)]

    def set_embedding(self, memory_id: UUID, embedding: Vector) -> None:
        self._session.get_one(MemoryRow, memory_id).embedding = list(embedding)
        self._session.flush()

    def update(
        self,
        memory: Memory,
        *,
        content: MemoryContent | None,
        project_id: int | None,
        status: MemoryStatus,
        embedding: Vector | None,
    ) -> Memory:
        row = self._session.get_one(MemoryRow, memory.id)
        row.project_id = project_id
        row.status = status
        row.embedding = list(embedding) if embedding else None
        self._apply_content(row, content)
        self._session.flush()
        self._session.refresh(row)
        return _memory(row)

    def find_by_location(
        self, vault_id: int, location: Location, statuses: tuple[MemoryStatus, ...]
    ) -> Sequence[Memory]:
        statement = (
            select(MemoryRow)
            .where(
                MemoryRow.vault_id == vault_id,
                MemoryRow.location_system == location.system,
                MemoryRow.location_locator == location.locator,
                MemoryRow.status.in_(statuses),
            )
            .order_by(desc(MemoryRow.updated_at))
        )
        return [_memory(row) for row in self._session.scalars(statement)]

    @staticmethod
    def _apply_content(row: MemoryRow, content: MemoryContent | None) -> None:
        location = content.location if content else None
        row.location_system = location.system if location else None
        row.location_locator = location.locator if location else None
        row.location_url = location.url if location else None
        if content is None:
            row.kind, row.title, row.body, row.tags, row.search_text = None, None, None, [], ""
            return
        row.kind = content.kind
        row.title = content.title
        row.body = content.body
        row.tags = list(content.tags)
        row.search_text = content.searchable_text()


def _link(row: MemoryLinkRow) -> MemoryLink:
    return MemoryLink(row.id, row.vault_id, row.from_id, row.to_id, row.relation, row.created_at)


class SqlAlchemyLinkRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, vault_id: int, from_id: UUID, to_id: UUID, relation: LinkRelation) -> MemoryLink:
        row = MemoryLinkRow(vault_id=vault_id, from_id=from_id, to_id=to_id, relation=relation)
        self._session.add(row)
        self._session.flush()
        self._session.refresh(row)
        return _link(row)

    def get(self, vault_id: int, link_id: UUID) -> MemoryLink | None:
        row = self._session.scalar(
            select(MemoryLinkRow).where(
                MemoryLinkRow.vault_id == vault_id, MemoryLinkRow.id == link_id
            )
        )
        return _link(row) if row else None

    def find(self, from_id: UUID, to_id: UUID, relation: LinkRelation) -> MemoryLink | None:
        row = self._session.scalar(
            select(MemoryLinkRow).where(
                MemoryLinkRow.from_id == from_id,
                MemoryLinkRow.to_id == to_id,
                MemoryLinkRow.relation == relation,
            )
        )
        return _link(row) if row else None

    def of(self, memory_ids: Sequence[UUID]) -> Sequence[MemoryLink]:
        if not memory_ids:
            return []
        statement = (
            select(MemoryLinkRow)
            .where(or_(MemoryLinkRow.from_id.in_(memory_ids), MemoryLinkRow.to_id.in_(memory_ids)))
            .order_by(MemoryLinkRow.created_at)
        )
        return [_link(row) for row in self._session.scalars(statement)]

    def delete(self, link_id: UUID) -> None:
        self._session.execute(delete(MemoryLinkRow).where(MemoryLinkRow.id == link_id))

    def delete_for(self, memory_id: UUID) -> None:
        self._session.execute(
            delete(MemoryLinkRow).where(
                or_(MemoryLinkRow.from_id == memory_id, MemoryLinkRow.to_id == memory_id)
            )
        )

    def move(self, old_id: UUID, new_id: UUID) -> None:
        for link in self.of([old_id]):
            from_id = new_id if link.from_id == old_id else link.from_id
            to_id = new_id if link.to_id == old_id else link.to_id
            if from_id == to_id or self.find(from_id, to_id, link.relation):
                self.delete(link.id)
                continue
            self._session.execute(
                update(MemoryLinkRow)
                .where(MemoryLinkRow.id == link.id)
                .values(from_id=from_id, to_id=to_id)
            )
        self._session.flush()

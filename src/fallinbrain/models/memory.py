"""Vaults, projects and memories."""

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from fallinbrain.domain.memory import (
    EMBEDDING_DIMENSION,
    MAX_LOCATOR_LENGTH,
    MAX_URL_LENGTH,
    CapturePolicy,
    LinkRelation,
    MemoryKind,
    MemoryStatus,
)
from fallinbrain.models.base import Base, TimestampMixin, str_enum


class VaultRow(TimestampMixin, Base):
    __tablename__ = "vaults"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(63), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    policy: Mapped[CapturePolicy] = mapped_column(str_enum(CapturePolicy, "capture_policy"))
    denylist: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))


class ProjectRow(TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("vault_id", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    vault_id: Mapped[int] = mapped_column(ForeignKey("vaults.id", ondelete="RESTRICT"))
    key: Mapped[str] = mapped_column(String(63))
    name: Mapped[str] = mapped_column(String(100))
    git_remotes: Mapped[list[str]] = mapped_column(
        ARRAY(String(300)), server_default=text("'{}'::varchar[]")
    )


class MemoryRow(TimestampMixin, Base):
    """One distilled memory. Content columns are NULL once the memory is forgotten."""

    __tablename__ = "memories"
    __table_args__ = (
        Index("ix_memories_vault_status_updated", "vault_id", "status", "updated_at"),
        Index("ix_memories_search_vector", "search_vector", postgresql_using="gin"),
        Index(
            "ix_memories_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_memories_vault_location", "vault_id", "location_system", "location_locator"),
        CheckConstraint(
            "(kind = 'source') = (location_system IS NOT NULL AND location_locator IS NOT NULL)",
            name="location_only_on_sources",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    vault_id: Mapped[int] = mapped_column(ForeignKey("vaults.id", ondelete="RESTRICT"))
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[MemoryKind | None] = mapped_column(str_enum(MemoryKind, "memory_kind"))
    title: Mapped[str | None] = mapped_column(String(200))
    body: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(String(50)), server_default=text("'{}'::varchar[]")
    )
    # Set only on source memories: where the thing lives in another system.
    location_system: Mapped[str | None] = mapped_column(String(40))
    location_locator: Mapped[str | None] = mapped_column(String(MAX_LOCATOR_LENGTH))
    location_url: Mapped[str | None] = mapped_column(String(MAX_URL_LENGTH))
    status: Mapped[MemoryStatus] = mapped_column(str_enum(MemoryStatus, "memory_status"))
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL")
    )
    source_client: Mapped[str] = mapped_column(String(100))
    source_session_hash: Mapped[str | None] = mapped_column(String(128))
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Plain text kept by the repository (title, body, tags) so the tsvector below can be a
    # generated column: to_tsvector(regconfig, text) is immutable, array functions are not.
    search_text: Mapped[str] = mapped_column(Text, server_default="")
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english'::regconfig, search_text)", persisted=True)
    )
    # Normalised embedding of title and body (NULL when embeddings are off or forgotten).
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSION))


class MemoryLinkRow(Base):
    """A typed relation between two memories of the same vault."""

    __tablename__ = "memory_links"
    __table_args__ = (
        UniqueConstraint("from_id", "to_id", "relation"),
        CheckConstraint("from_id <> to_id", name="not_self"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    vault_id: Mapped[int] = mapped_column(ForeignKey("vaults.id", ondelete="RESTRICT"))
    from_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("memories.id", ondelete="CASCADE"))
    to_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), index=True
    )
    relation: Mapped[LinkRelation] = mapped_column(str_enum(LinkRelation, "link_relation"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )

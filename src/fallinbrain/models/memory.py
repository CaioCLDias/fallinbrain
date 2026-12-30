"""Vaults, projects and memories."""

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from fallinbrain.domain.memory import CapturePolicy, MemoryKind, MemoryStatus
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

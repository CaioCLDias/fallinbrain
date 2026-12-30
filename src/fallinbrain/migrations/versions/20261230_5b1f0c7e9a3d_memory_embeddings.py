"""memory embeddings (pgvector) for hybrid search and dedupe

Revision ID: 5b1f0c7e9a3d
Revises: 0d2498071a8d
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op

revision: str = "5b1f0c7e9a3d"
down_revision: str | None = "0d2498071a8d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Needs a role allowed to create extensions (the database owner on pgvector images).
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.add_column(
        "memories",
        sa.Column("embedding", pgvector.sqlalchemy.Vector(dim=384), nullable=True),
    )
    op.create_index(
        "ix_memories_embedding",
        "memories",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_memories_embedding", table_name="memories", postgresql_using="hnsw")
    op.drop_column("memories", "embedding")

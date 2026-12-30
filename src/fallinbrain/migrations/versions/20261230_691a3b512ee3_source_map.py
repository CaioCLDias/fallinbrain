"""Source map: source memories with a location, and typed links between memories.

Revision ID: 691a3b512ee3
Revises: b0496b7999a9
Create Date: 2026-12-30 18:01:56.944904
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "691a3b512ee3"
down_revision: str | None = "b0496b7999a9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "memory_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("vault_id", sa.Integer(), nullable=False),
        sa.Column("from_id", sa.Uuid(), nullable=False),
        sa.Column("to_id", sa.Uuid(), nullable=False),
        sa.Column(
            "relation",
            sa.Enum(
                "relates_to",
                "documented_in",
                "discussed_in",
                "implemented_by",
                name="link_relation",
                native_enum=False,
                create_constraint=True,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("from_id <> to_id", name=op.f("ck_memory_links_not_self")),
        sa.ForeignKeyConstraint(
            ["from_id"],
            ["memories.id"],
            name=op.f("fk_memory_links_from_id_memories"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["to_id"],
            ["memories.id"],
            name=op.f("fk_memory_links_to_id_memories"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["vault_id"],
            ["vaults.id"],
            name=op.f("fk_memory_links_vault_id_vaults"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_links")),
        sa.UniqueConstraint(
            "from_id", "to_id", "relation", name=op.f("uq_memory_links_from_id_to_id_relation")
        ),
    )
    op.create_index(op.f("ix_memory_links_to_id"), "memory_links", ["to_id"], unique=False)
    op.add_column("memories", sa.Column("location_system", sa.String(length=40), nullable=True))
    op.add_column("memories", sa.Column("location_locator", sa.String(length=300), nullable=True))
    op.add_column("memories", sa.Column("location_url", sa.String(length=500), nullable=True))
    op.create_index(
        "ix_memories_vault_location",
        "memories",
        ["vault_id", "location_system", "location_locator"],
        unique=False,
    )
    # The kind is a VARCHAR with a CHECK constraint (no native enum): widen it for 'source'.
    op.drop_constraint(op.f("ck_memories_memory_kind"), "memories", type_="check")
    op.create_check_constraint(
        op.f("ck_memories_memory_kind"),
        "memories",
        "kind IN ('fact', 'decision', 'solution', 'preference', 'howto', 'source')",
    )
    op.create_check_constraint(
        op.f("ck_memories_location_only_on_sources"),
        "memories",
        "(kind = 'source') = (location_system IS NOT NULL AND location_locator IS NOT NULL)",
    )


def downgrade() -> None:
    # Source memories cannot exist without the new columns: forget them first.
    op.execute(
        "UPDATE memories SET kind = NULL, title = NULL, body = NULL, tags = '{}', "
        "search_text = '', embedding = NULL, status = 'forgotten' WHERE kind = 'source'"
    )
    op.drop_constraint(op.f("ck_memories_location_only_on_sources"), "memories", type_="check")
    op.drop_constraint(op.f("ck_memories_memory_kind"), "memories", type_="check")
    op.create_check_constraint(
        op.f("ck_memories_memory_kind"),
        "memories",
        "kind IN ('fact', 'decision', 'solution', 'preference', 'howto')",
    )
    op.drop_index("ix_memories_vault_location", table_name="memories")
    op.drop_column("memories", "location_url")
    op.drop_column("memories", "location_locator")
    op.drop_column("memories", "location_system")
    op.drop_index(op.f("ix_memory_links_to_id"), table_name="memory_links")
    op.drop_table("memory_links")

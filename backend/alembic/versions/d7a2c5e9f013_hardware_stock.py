"""Hardware makers and stock, what stock is matched by, and a project line's entry

Revision ID: d7a2c5e9f013
Revises: c3e8f1a6b924
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d7a2c5e9f013"
down_revision: str | Sequence[str] | None = "c3e8f1a6b924"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # objects skipped during a print, and which of a plate's objects a row is
    op.add_column("print_jobs", sa.Column("skipped_objects", postgresql.JSONB))
    op.add_column("file_parts", sa.Column("object_ids", postgresql.JSONB))
    # Generated, so the rows there are get it now and no writer has to set it.
    op.add_column(
        "hardware_items",
        sa.Column(
            "base_key",
            sa.Text,
            sa.Computed(
                r"regexp_replace(key, '\|(material|finish)=[^|]*', '', 'g')", persisted=True
            ),
            nullable=False,
        ),
    )
    op.create_index("ix_hardware_items_base_key", "hardware_items", ["base_key"])
    op.create_table(
        "hardware_sources",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "hardware_id",
            sa.BigInteger,
            sa.ForeignKey("hardware_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("brand", sa.String(128), server_default=sa.text("''"), nullable=False),
        sa.Column("part_number", sa.String(100)),
        sa.Column("maker_key", sa.Text, nullable=False),
        sa.Column("hole_mm", sa.Float),
        sa.Column("url", sa.Text),
        sa.Column("notes", sa.Text),
        sa.Column(
            "created_by_user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("hardware_id", "maker_key", name="uq_hardware_sources_maker"),
    )
    op.execute(
        r"""
        INSERT INTO hardware_sources
            (hardware_id, brand, part_number, maker_key, hole_mm, created_by_user_id, created_at)
        SELECT id, brand, part_number,
            lower(btrim(regexp_replace(brand, '\s+', ' ', 'g'))) || '|' ||
            lower(btrim(regexp_replace(coalesce(part_number, ''), '\s+', ' ', 'g'))),
            hole_mm, created_by_user_id, created_at
        FROM (
            SELECT id, coalesce(brand, '') AS brand, part_number, hole_mm,
                created_by_user_id, created_at
            FROM hardware_items
            WHERE coalesce(brand, '') <> '' OR coalesce(part_number, '') <> ''
                OR hole_mm IS NOT NULL
        ) AS had
        """
    )
    for column in ("brand", "part_number", "hole_mm"):
        op.drop_column("hardware_items", column)
    op.create_table(
        "hardware_stock",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "user_id",
            sa.BigInteger,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "hardware_id",
            sa.BigInteger,
            sa.ForeignKey("hardware_items.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            sa.BigInteger,
            sa.ForeignKey("hardware_sources.id", ondelete="RESTRICT"),
        ),
        sa.Column("quantity", sa.Numeric(12, 2), nullable=False),
        sa.Column("unit_cost", sa.Numeric),
        sa.Column(
            "location_id",
            sa.BigInteger,
            sa.ForeignKey("storage_locations.id", ondelete="SET NULL"),
        ),
        sa.Column("notes", sa.String(500)),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "user_id",
            "hardware_id",
            "source_id",
            name="uq_hardware_stock_user_item",
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint("quantity >= 0", name="ck_hardware_stock_quantity"),
    )
    op.create_index("ix_hardware_stock_hardware_id", "hardware_stock", ["hardware_id"])
    op.create_index("ix_hardware_stock_source_id", "hardware_stock", ["source_id"])
    op.add_column(
        "project_items",
        sa.Column(
            "source_id",
            sa.BigInteger,
            sa.ForeignKey("hardware_sources.id", ondelete="SET NULL"),
        ),
    )
    op.add_column(
        "project_items",
        sa.Column(
            "hardware_id",
            sa.BigInteger,
            sa.ForeignKey("hardware_items.id", ondelete="SET NULL"),
        ),
    )


# Guides name makers by ``source_id``, which the older schema refuses.
_STRIP_MAKERS = sa.text(
    """
    UPDATE revision_guides SET doc = jsonb_set(doc, '{items}', (
        SELECT jsonb_agg(e - 'source_id' ORDER BY n)
        FROM jsonb_array_elements(doc->'items') WITH ORDINALITY AS t(e, n)))
    WHERE id IN (
        SELECT id FROM revision_guides
        WHERE jsonb_path_exists(doc, '$.items[*].source_id') LIMIT 200)
    """
)


def downgrade() -> None:
    while op.get_bind().execute(_STRIP_MAKERS).rowcount:
        pass
    op.drop_column("file_parts", "object_ids")
    op.drop_column("print_jobs", "skipped_objects")
    op.drop_column("project_items", "source_id")
    op.drop_column("project_items", "hardware_id")
    op.drop_table("hardware_stock")
    op.add_column("hardware_items", sa.Column("brand", sa.String(128)))
    op.add_column("hardware_items", sa.Column("part_number", sa.String(100)))
    op.add_column("hardware_items", sa.Column("hole_mm", sa.Float))
    # An entry held one maker: the first of each.
    op.execute(
        """
        UPDATE hardware_items i SET brand = nullif(s.brand, ''),
            part_number = s.part_number, hole_mm = s.hole_mm
        FROM (
            SELECT DISTINCT ON (hardware_id) * FROM hardware_sources ORDER BY hardware_id, id
        ) AS s
        WHERE s.hardware_id = i.id
        """
    )
    op.drop_table("hardware_sources")
    op.drop_index("ix_hardware_items_base_key", table_name="hardware_items")
    op.drop_column("hardware_items", "base_key")

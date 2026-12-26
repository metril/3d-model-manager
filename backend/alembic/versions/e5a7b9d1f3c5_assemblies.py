"""revision_assemblies and design_sources

Revision ID: e5a7b9d1f3c5
Revises: d4f6a8c0e2b4
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "e5a7b9d1f3c5"
down_revision = "d4f6a8c0e2b4"
branch_labels = None
depends_on = None


def _timestamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _revision_columns() -> list:
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("revision_id", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
    ]


def _keys() -> list:
    return [
        sa.ForeignKeyConstraint(["revision_id"], ["revisions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    ]


def upgrade() -> None:
    op.create_table(
        "revision_assemblies",
        *_revision_columns(),
        sa.Column("doc", postgresql.JSONB(), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.Column("updated_by_user_id", sa.BigInteger(), nullable=True),
        *_keys(),
        sa.UniqueConstraint("revision_id"),
    )
    op.create_table(
        "design_sources",
        *_revision_columns(),
        sa.Column("rel_path", sa.Text(), nullable=False),
        sa.Column("tool", sa.String(100), nullable=True),
        sa.Column("tool_version", sa.String(50), nullable=True),
        sa.Column("design_name", sa.String(200), nullable=True),
        sa.Column("units", sa.String(20), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("parameters", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("extra", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("links", postgresql.JSONB(), server_default="[]", nullable=False),
        _timestamp("updated_at"),
        sa.Column("updated_by_user_id", sa.BigInteger(), nullable=True),
        *_keys(),
        sa.UniqueConstraint("revision_id", "rel_path"),
    )


def downgrade() -> None:
    op.drop_table("design_sources")
    op.drop_table("revision_assemblies")

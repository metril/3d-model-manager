"""slicer_versions (profile and recipe history) and where a slice job came from

Revision ID: e3a7c9f1b4d6
Revises: b8d1f4a6c2e9
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e3a7c9f1b4d6"
down_revision: str | Sequence[str] | None = "b8d1f4a6c2e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _origin_columns() -> list[sa.Column]:
    return [
        sa.Column("via", sa.String(), server_default=sa.text("'app'"), nullable=False),
        sa.Column("via_id", sa.BigInteger(), nullable=True),
        sa.Column("via_label", sa.String(), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "slicer_versions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("profile_id", sa.BigInteger(), nullable=True),
        sa.Column("recipe_id", sa.BigInteger(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        *_origin_columns(),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["profile_id"], ["slicer_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recipe_id"], ["print_recipes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "(profile_id IS NULL) <> (recipe_id IS NULL)", name="ck_slicer_versions_one_owner"
        ),
        sa.UniqueConstraint("profile_id", "version", name="uq_slicer_versions_profile_id"),
        sa.UniqueConstraint("recipe_id", "version", name="uq_slicer_versions_recipe_id"),
    )
    op.create_index("ix_slicer_versions_user_id", "slicer_versions", ["user_id"])
    for column in _origin_columns():
        op.add_column("slice_jobs", column)


def downgrade() -> None:
    for column in _origin_columns():
        op.drop_column("slice_jobs", column.name)
    op.drop_table("slicer_versions")

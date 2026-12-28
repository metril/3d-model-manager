"""Guide comments, and where a project item taken from a guide came from

Revision ID: e9a4c2b7d5f1
Revises: d4b7e1f9a2c6
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e9a4c2b7d5f1"
down_revision: str | Sequence[str] | None = "d4b7e1f9a2c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guide_comments",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "revision_id",
            sa.BigInteger,
            sa.ForeignKey("revisions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("step_id", sa.Text),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column(
            "created_by_user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column(
            "resolved_by_user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")
        ),
    )
    op.create_index("ix_guide_comments_revision", "guide_comments", ["revision_id", "id"])
    op.create_index(
        "ix_guide_comments_open",
        "guide_comments",
        ["revision_id", "step_id"],
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.add_column("project_items", sa.Column("guide_model_id", sa.BigInteger))
    op.add_column("project_items", sa.Column("guide_ref", sa.Text))
    op.add_column("project_items", sa.Column("guide_values", postgresql.JSONB))
    op.create_foreign_key(
        "fk_project_items_guide_model",
        "project_items",
        "models",
        ["guide_model_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "uq_project_items_guide",
        "project_items",
        ["project_id", "guide_model_id", "guide_ref"],
        unique=True,
        postgresql_where=sa.text("guide_ref IS NOT NULL"),
    )
    op.create_index("ix_project_items_guide_model", "project_items", ["guide_model_id"])


def downgrade() -> None:
    op.drop_index("ix_project_items_guide_model", "project_items")
    op.drop_index("uq_project_items_guide", "project_items")
    op.drop_constraint("fk_project_items_guide_model", "project_items", type_="foreignkey")
    for name in ("guide_values", "guide_ref", "guide_model_id"):
        op.drop_column("project_items", name)
    op.drop_table("guide_comments")

"""Guide builds, and what is on each plate of a sliced file

Revision ID: c3e8f1a6b924
Revises: e9a4c2b7d5f1
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c3e8f1a6b924"
down_revision: str | Sequence[str] | None = "e9a4c2b7d5f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guide_builds",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "model_id",
            sa.BigInteger,
            sa.ForeignKey("models.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision_id", sa.BigInteger, sa.ForeignKey("revisions.id", ondelete="SET NULL")),
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("copies", sa.Integer, server_default="1", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("taken", postgresql.JSONB),
        sa.CheckConstraint("copies BETWEEN 1 AND 999", name="copies"),
    )
    op.create_index(
        "uq_guide_builds_open",
        "guide_builds",
        ["model_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("finished_at IS NULL"),
    )
    op.create_index("ix_guide_builds_mine", "guide_builds", ["model_id", "user_id", "finished_at"])
    op.add_column("file_parts", sa.Column("plate", sa.Integer))
    op.add_column("file_parts", sa.Column("part_key", sa.String(500)))
    op.add_column("file_parts", sa.Column("part_hash", sa.CHAR(64)))
    op.add_column("file_parts", sa.Column("part_print", sa.Text))
    op.add_column("files", sa.Column("plate_parts_v", sa.SmallInteger))
    op.add_column("files", sa.Column("plate_parts_error", sa.Text))
    op.add_column("files", sa.Column("plate_parts_tries", sa.SmallInteger))


def downgrade() -> None:
    op.drop_column("files", "plate_parts_tries")
    op.drop_column("files", "plate_parts_error")
    op.drop_column("files", "plate_parts_v")
    op.drop_column("file_parts", "part_print")
    op.drop_column("file_parts", "part_hash")
    op.drop_column("file_parts", "part_key")
    op.drop_column("file_parts", "plate")
    op.drop_table("guide_builds")

"""blob_parts: the parts of multi-part 3MF and STEP blobs

Revision ID: d4f6a8c0e2b4
Revises: c3e5a7b9d1f2
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "d4f6a8c0e2b4"
down_revision = "c3e5a7b9d1f2"
branch_labels = None
depends_on = None

_STATUSES = ("pending", "ok", "single", "too_large", "failed")


def upgrade() -> None:
    op.create_table(
        "blob_parts",
        sa.Column("blob_hash", sa.CHAR(64), nullable=False),
        sa.Column("version", sa.SmallInteger(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                *_STATUSES, name="blob_parts_status", native_enum=False, create_constraint=True
            ),
            nullable=False,
        ),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("part_count", sa.Integer(), nullable=True),
        sa.Column("parts", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["blob_hash"], ["blobs.hash"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("blob_hash"),
    )


def downgrade() -> None:
    op.drop_table("blob_parts")

"""file_parts: which parts a sliced print contains

Revision ID: e7f9a1b3c5d8
Revises: d6e8f0a2b4c7
"""

import sqlalchemy as sa

from alembic import op

revision = "e7f9a1b3c5d8"
down_revision = "d6e8f0a2b4c7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "file_parts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "file_id",
            sa.BigInteger(),
            sa.ForeignKey("files.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("part_file_id", sa.BigInteger(), sa.ForeignKey("files.id", ondelete="SET NULL")),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("count", sa.Integer(), server_default="1", nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.UniqueConstraint("file_id", "position"),
    )
    op.create_index("ix_file_parts_file_id", "file_parts", ["file_id"])
    op.create_index("ix_file_parts_part_file_id", "file_parts", ["part_file_id"])


def downgrade() -> None:
    op.drop_index("ix_file_parts_part_file_id", table_name="file_parts")
    op.drop_index("ix_file_parts_file_id", table_name="file_parts")
    op.drop_table("file_parts")

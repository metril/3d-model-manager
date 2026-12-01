"""files.created_at: lets the reaper age out unverified files with no job

Revision ID: c5d7e9f1a3b6
Revises: b4c6d8e0f2a5
"""

import sqlalchemy as sa

from alembic import op

revision = "c5d7e9f1a3b6"
down_revision = "b4c6d8e0f2a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "files",
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("files", "created_at")

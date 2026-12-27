"""what an upload-replace may overwrite

Revision ID: c4e8a2f6d9b1
Revises: e3a7c9f1b4d6
Create Date: 2026-12-27
"""

import sqlalchemy as sa

from alembic import op

revision = "c4e8a2f6d9b1"
down_revision = "e3a7c9f1b4d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("files", sa.Column("replaces_hash", sa.CHAR(64), nullable=True))
    op.add_column("pending_storage_deletes", sa.Column("blob_hash", sa.CHAR(64), nullable=True))


def downgrade() -> None:
    op.drop_column("pending_storage_deletes", "blob_hash")
    op.drop_column("files", "replaces_hash")

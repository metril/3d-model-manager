"""revisions can be in the trash

Revision ID: a7d3e9f1c5b2
Revises: c5b9e2d7a4f1
Create Date: 2026-12-29 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7d3e9f1c5b2"
down_revision: str | None = "c5b9e2d7a4f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("revisions", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.add_column("revisions", sa.Column("deleted_by_user_id", sa.BigInteger()))
    op.create_foreign_key(
        "fk_revisions_deleted_by_user_id_users",
        "revisions",
        "users",
        ["deleted_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_revisions_deleted_at", "revisions", ["deleted_at"])


def downgrade() -> None:
    op.drop_index("ix_revisions_deleted_at", "revisions")
    op.drop_constraint("fk_revisions_deleted_by_user_id_users", "revisions", type_="foreignkey")
    op.drop_column("revisions", "deleted_at")
    op.drop_column("revisions", "deleted_by_user_id")

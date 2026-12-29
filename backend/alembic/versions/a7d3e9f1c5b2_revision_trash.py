"""revisions can be in the trash

Downgrading drops those finished prints without a file that the old one-bare-row
per model index has no room for.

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
    # A finished print whose file is purged keeps its row without one.
    _bare_index("file_id IS NULL AND state <> 'done'")


def _bare_index(where: str) -> None:
    op.drop_index("uq_print_queue_model_id_bare", "print_queue")
    op.create_index(
        "uq_print_queue_model_id_bare",
        "print_queue",
        ["model_id"],
        unique=True,
        postgresql_where=sa.text(where),
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM print_queue WHERE state = 'done' AND id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY model_id ORDER BY state <> 'done' DESC, id DESC
                ) AS n
                FROM print_queue WHERE file_id IS NULL AND model_id IS NOT NULL
            ) bare WHERE n > 1
        )
        """
    )
    _bare_index("file_id IS NULL")
    op.drop_index("ix_revisions_deleted_at", "revisions")
    op.drop_constraint("fk_revisions_deleted_by_user_id_users", "revisions", type_="foreignkey")
    op.drop_column("revisions", "deleted_at")
    op.drop_column("revisions", "deleted_by_user_id")

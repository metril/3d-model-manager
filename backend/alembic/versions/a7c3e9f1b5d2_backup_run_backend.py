"""backup_runs: the backend a run was written to; database left out of git push.
files: an index on the folded file name, looked up before an object is deleted.

Revision ID: a7c3e9f1b5d2
Revises: e5a7b9d1f3c5
"""

import sqlalchemy as sa

from alembic import op

revision = "a7c3e9f1b5d2"
down_revision = "e5a7b9d1f3c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("backup_runs", sa.Column("backend_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "backup_runs",
        sa.Column("git_dump_skipped", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.create_foreign_key(
        "fk_backup_runs_backend_id_storage_backends",
        "backup_runs",
        "storage_backends",
        ["backend_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_backup_runs_backend_id", "backup_runs", ["backend_id"])
    op.create_index(
        "ix_files_storage_name_fold",
        "files",
        [
            sa.text(
                "lower(upper(lower("
                "normalize(regexp_replace(rtrim(storage_path, '/'), '^.*/', ''), NFC) "
                'COLLATE "und-x-icu")))'
            )
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_files_storage_name_fold", table_name="files")
    op.drop_index("ix_backup_runs_backend_id", table_name="backup_runs")
    op.drop_constraint(
        "fk_backup_runs_backend_id_storage_backends", "backup_runs", type_="foreignkey"
    )
    op.drop_column("backup_runs", "git_dump_skipped")
    op.drop_column("backup_runs", "backend_id")

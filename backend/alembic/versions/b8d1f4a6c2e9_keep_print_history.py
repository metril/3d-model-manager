"""keep print history when a printer is deleted

Revision ID: b8d1f4a6c2e9
Revises: a7c3e9f1b5d2
Create Date: 2026-12-26
"""

import sqlalchemy as sa

from alembic import op

revision = "b8d1f4a6c2e9"
down_revision = "a7c3e9f1b5d2"
branch_labels = None
depends_on = None

_FK = "fk_print_jobs_printer_id_printers"


def upgrade() -> None:
    op.add_column("print_jobs", sa.Column("printer_name", sa.Text(), nullable=True))
    op.alter_column("print_jobs", "printer_id", existing_type=sa.BigInteger(), nullable=True)
    op.drop_constraint(_FK, "print_jobs", type_="foreignkey")
    op.create_foreign_key(
        _FK, "print_jobs", "printers", ["printer_id"], ["id"], ondelete="SET NULL"
    )


def downgrade() -> None:
    # The old schema needs a printer for every job: keep the history under a
    # disabled stand-in per deleted printer name instead of dropping it.
    op.execute(
        """
        INSERT INTO printers (name, kind, host, serial, access_code_enc, enabled)
        SELECT name, 'bambu_lan', 'deleted.invalid', 'deleted-' || row_number() OVER (), '', false
        FROM (
            SELECT DISTINCT COALESCE(printer_name, 'Deleted printer') || ' (deleted)' AS name
            FROM print_jobs WHERE printer_id IS NULL
        ) AS gone
        """
    )
    op.execute(
        """
        UPDATE print_jobs j SET printer_id = p.id
        FROM printers p
        WHERE j.printer_id IS NULL AND p.host = 'deleted.invalid'
          AND p.name = COALESCE(j.printer_name, 'Deleted printer') || ' (deleted)'
        """
    )
    op.drop_constraint(_FK, "print_jobs", type_="foreignkey")
    op.create_foreign_key(_FK, "print_jobs", "printers", ["printer_id"], ["id"])
    op.alter_column("print_jobs", "printer_id", existing_type=sa.BigInteger(), nullable=False)
    op.drop_column("print_jobs", "printer_name")

"""Index the drawn file of hardware: deleting files looks it up.

Revision ID: c5b9e2d7a4f1
Revises: a3e8c1f6b2d9
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision = "c5b9e2d7a4f1"
down_revision = "a3e8c1f6b2d9"
branch_labels = None
depends_on = None

_TABLES = ("hardware_items", "hardware_sources")


def upgrade() -> None:
    for table in _TABLES:
        op.create_index(f"ix_{table}_cad_file_id", table, ["cad_file_id"])


def downgrade() -> None:
    for table in _TABLES:
        op.drop_index(f"ix_{table}_cad_file_id", table_name=table)

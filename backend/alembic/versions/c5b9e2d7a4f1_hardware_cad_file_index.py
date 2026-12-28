"""Index what deleting hardware looks up: the drawn file and parts list lines.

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

_INDEXES = (
    ("hardware_items", "cad_file_id"),
    ("hardware_sources", "cad_file_id"),
    ("project_items", "hardware_id"),
    ("project_items", "source_id"),
)


def upgrade() -> None:
    for table, column in _INDEXES:
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    for table, column in _INDEXES:
        op.drop_index(f"ix_{table}_{column}", table_name=table)

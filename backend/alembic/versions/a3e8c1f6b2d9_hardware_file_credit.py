"""A catalogue file says where it came from and its licence.

Revision ID: a3e8c1f6b2d9
Revises: a9d3c6f1b2e4
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "a3e8c1f6b2d9"
down_revision = "a9d3c6f1b2e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("hardware_files", sa.Column("source_url", sa.Text()))
    op.add_column("hardware_files", sa.Column("license", sa.Text()))


def downgrade() -> None:
    op.drop_column("hardware_files", "license")
    op.drop_column("hardware_files", "source_url")

"""spools: slicer filament id + nozzle temps for the OrcaSlicer filament sync

Revision ID: b2d4f6a8c0e1
Revises: a1c3e5f7b9d2
"""

import sqlalchemy as sa

from alembic import op

revision = "b2d4f6a8c0e1"
down_revision = "a1c3e5f7b9d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("spools", sa.Column("tray_info_idx", sa.String(), nullable=True))
    op.add_column("spools", sa.Column("nozzle_temp_min", sa.Integer(), nullable=True))
    op.add_column("spools", sa.Column("nozzle_temp_max", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("spools", "nozzle_temp_max")
    op.drop_column("spools", "nozzle_temp_min")
    op.drop_column("spools", "tray_info_idx")

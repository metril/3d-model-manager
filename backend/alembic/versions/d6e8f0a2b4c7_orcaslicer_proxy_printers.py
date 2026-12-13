"""OrcaSlicer proxy printers: internal virtual printers + queue entry source/slots

Revision ID: d6e8f0a2b4c7
Revises: c5d7e9f1a3b6
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "d6e8f0a2b4c7"
down_revision = "c5d7e9f1a3b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "virtual_printers",
        sa.Column("internal", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("virtual_printers", sa.Column("serial_secondary", sa.String(), nullable=True))
    op.add_column("virtual_printers", sa.Column("proxy_slot", sa.SmallInteger(), nullable=True))
    op.create_unique_constraint(
        "uq_virtual_printers_serial_secondary", "virtual_printers", ["serial_secondary"]
    )
    op.create_unique_constraint(
        "uq_virtual_printers_proxy_slot", "virtual_printers", ["proxy_slot"]
    )
    op.add_column("print_queue", sa.Column("source", sa.String(), nullable=True))
    op.add_column("print_queue", sa.Column("slots", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("print_queue", "slots")
    op.drop_column("print_queue", "source")
    op.drop_constraint("uq_virtual_printers_proxy_slot", "virtual_printers", type_="unique")
    op.drop_constraint("uq_virtual_printers_serial_secondary", "virtual_printers", type_="unique")
    op.drop_column("virtual_printers", "proxy_slot")
    op.drop_column("virtual_printers", "serial_secondary")
    op.drop_column("virtual_printers", "internal")

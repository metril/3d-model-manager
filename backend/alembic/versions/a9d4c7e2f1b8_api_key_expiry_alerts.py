"""API key expiry alerts

Revision ID: a9d4c7e2f1b8
Revises: f1b7d3a9c5e2
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9d4c7e2f1b8"
down_revision: str | Sequence[str] | None = "f1b7d3a9c5e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_tokens",
        sa.Column(
            "expiry_notified", sa.SmallInteger(), server_default=sa.text("0"), nullable=False
        ),
    )
    # Stages already passed are marked, so an upgrade sends no old alerts.
    op.execute(
        """
        UPDATE api_tokens SET expiry_notified = CASE
            WHEN expires_at <= now() THEN 3
            WHEN expires_at <= now() + interval '1 day' THEN 2
            WHEN expires_at <= now() + interval '7 days' THEN 1
            ELSE 0
        END
        WHERE scopes IS NOT NULL AND expires_at IS NOT NULL
        """
    )
    op.add_column(
        "user_email_preferences",
        sa.Column("api_key_expiry", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("user_email_preferences", "api_key_expiry")
    op.drop_column("api_tokens", "expiry_notified")

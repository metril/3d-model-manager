"""Screw standards that contradict the drive, stored by the old guess

Revision ID: a9d3c6f1b2e4
Revises: f2c7a9d4b6e1
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9d3c6f1b2e4"
down_revision: str | Sequence[str] | None = "f2c7a9d4b6e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# head, drive, stored, right. Pan with a cross drive may well be DIN 7985.
_WRONG = (
    ("countersunk", "torx", "ISO 10642", "ISO 14581"),
    ("countersunk", "phillips", "ISO 10642", "ISO 7046-1"),
    ("countersunk", "pozidriv", "ISO 10642", "ISO 7046-1"),
    ("pan", "torx", "DIN 7985", "ISO 14583"),
)


def upgrade() -> None:
    from app.services import hardware_search

    # The standard is not part of ``key`` or ``name``: no two entries can become
    # one. It is in ``search``, which is written again.
    bind = op.get_bind()
    find = sa.text(
        "SELECT id, category, spec, name FROM hardware_items WHERE category = 'screw' "
        "AND spec->>'head' = :head AND spec->>'drive' = :drive AND standard = :stored"
    )
    makers = sa.text("SELECT brand, part_number FROM hardware_sources WHERE hardware_id = :id")
    write = sa.text(
        "UPDATE hardware_items SET standard = :standard, search = :search, "
        "rank = :rank, sort_key = :sort_key WHERE id = :id"
    )
    for head, drive, stored, right in _WRONG:
        found = bind.execute(find, {"head": head, "drive": drive, "stored": stored}).all()
        for row in found:
            spec = json.loads(row.spec) if isinstance(row.spec, str) else row.spec
            said = [t for source in bind.execute(makers, {"id": row.id}) for t in source]
            columns = hardware_search.columns(row.category, spec, row.name, right, said)
            bind.execute(write, {"id": row.id, "standard": right, **columns})


def downgrade() -> None:
    """Nothing: the old values were wrong, and which rows held them is not kept."""

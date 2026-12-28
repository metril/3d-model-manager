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

# (head, drive, stored): right. main guessed nothing for a pan screw, so what one
# holds was stated by a file and stays.
_WRONG = {
    ("countersunk", "torx", "ISO 10642"): "ISO 14581",
    ("countersunk", "phillips", "ISO 10642"): "ISO 7046-1",
    ("countersunk", "pozidriv", "ISO 10642"): "ISO 7046-1",
    ("countersunk", "slotted", "ISO 10642"): None,
}
# what a new pan screw of this drive gets
_PAN = {"phillips": "ISO 7045", "pozidriv": "ISO 7045", "torx": "ISO 14583"}


def _right(spec: dict, standard: str | None, pack_kind: dict | None) -> str | None:
    if spec.get("category") != "screw":
        return standard
    head, drive = spec.get("head"), spec.get("drive")
    if (head, drive, standard) in _WRONG:
        return _WRONG[head, drive, standard]
    metric = str(spec.get("thread", "")).startswith("M")
    guessed = metric and not spec.get("self_tapping") and not pack_kind
    if head == "pan" and standard is None and guessed and drive in _PAN:
        return _PAN[drive]
    return standard


def _json(value):
    return json.loads(value) if isinstance(value, str) else value


def _entries(bind) -> None:
    from app.services import hardware_search

    # The standard is not part of ``key`` or ``name``: no two entries can become
    # one. It is in ``search``, which is written again.
    find = sa.text(
        "SELECT id, category, spec, name, standard, pack_kind FROM hardware_items "
        "WHERE category = 'screw' AND spec->>'head' IN ('countersunk', 'pan') ORDER BY id"
    )
    makers = sa.text("SELECT brand, part_number FROM hardware_sources WHERE hardware_id = :id")
    write = sa.text(
        "UPDATE hardware_items SET standard = :standard, search = :search, "
        "rank = :rank, sort_key = :sort_key WHERE id = :id"
    )
    for row in bind.execute(find).all():
        spec = _json(row.spec)
        right = _right(spec, row.standard, _json(row.pack_kind))
        if right == row.standard:
            continue
        said = [t for source in bind.execute(makers, {"id": row.id}) for t in source]
        columns = hardware_search.columns(row.category, spec, row.name, right, said)
        bind.execute(write, {"id": row.id, "standard": right, **columns})


def _imports(bind) -> None:
    """Previews not yet applied, and what an undo compares with and puts back."""
    find = sa.text(
        "SELECT import_id, n, data, made FROM hardware_import_rows "
        "WHERE data->'candidate'->'spec'->>'head' IN ('countersunk', 'pan') "
        "OR made::text LIKE '%\"standard\"%'"
    )
    write = sa.text(
        "UPDATE hardware_import_rows SET data = CAST(:data AS jsonb), "
        "made = CAST(:made AS jsonb) WHERE import_id = :import_id AND n = :n"
    )
    for row in bind.execute(find).all():
        data, made = _json(row.data), _json(row.made)
        before = json.dumps([data, made])
        if candidate := (data or {}).get("candidate"):
            candidate["standard"] = _right(
                candidate["spec"], candidate["standard"], candidate.get("pack_kind")
            )
        for what, _, values in (made or {}).get("taken", ()):
            if what == "item" and "standard" in values and "spec" in values:
                # [before, after] of a corrected part
                values["standard"] = [
                    _right(spec, standard, kind)
                    for spec, standard, kind in zip(
                        values["spec"], values["standard"], values["pack_kind"], strict=True
                    )
                ]
        if json.dumps([data, made]) == before:
            continue
        changed = {
            "data": None if data is None else json.dumps(data),
            "made": None if made is None else json.dumps(made),
        }
        bind.execute(write, {"import_id": row.import_id, "n": row.n, **changed})


def upgrade() -> None:
    bind = op.get_bind()
    _entries(bind)
    _imports(bind)


def downgrade() -> None:
    """Nothing: the old values were wrong, and which rows held them is not kept."""

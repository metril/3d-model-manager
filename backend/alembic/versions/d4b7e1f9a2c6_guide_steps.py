"""Guide steps in rows of their own, with what each refers to

Revision ID: d4b7e1f9a2c6
Revises: c8f3a1b5d9e2
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d4b7e1f9a2c6"
down_revision: str | Sequence[str] | None = "c8f3a1b5d9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BATCH = 20  # guides
_GAP, _FIRST = 1 << 20, 1 << 40  # step positions

# Frozen copies of ``services.guide_store``: nothing here may import the app.


def _summary(step: dict) -> dict:
    named: dict[str, set | None] = {}
    for action in step["actions"]:
        for entry in (*action["adds"], *action["moves"]):
            cid, picked = entry["component"], entry["placements"]
            if picked is None or named.get(cid, set()) is None:
                named[cid] = None
            else:
                named.setdefault(cid, set()).update(picked)
    return {
        "id": step["id"],
        "title": step["title"],
        "minutes": step["minutes"],
        "difficulty": step["difficulty"],
        "action_count": len(step["actions"]),
        "actions": [a["id"] for a in step["actions"]],
        "parts": step["parts"],
        "hardware": [{"item": h["item"], "quantity": h["quantity"]} for h in step["hardware"]],
        "photos": [p["path"] for p in step["photos"]],
        "components": {k: None if v is None else sorted(v) for k, v in named.items()},
    }


def _uses(step: dict) -> list[tuple]:
    out: list[tuple] = [("photo", p["path"], None, None) for p in step["photos"]]
    out += [("part", p["part"], p["quantity"], None) for p in step["parts"]]
    out += [("item", h["item"], repr(h["quantity"]), None) for h in step["hardware"]]
    placements: set[str] = set()
    for action in step["actions"]:
        out.append(("action", action["id"], None, action["id"]))
        highest: dict[str, int] = {}
        for entry in (*action["adds"], *action["moves"]):
            cid = entry["component"]
            picked = entry["placements"] or []
            highest[cid] = max(highest.get(cid, -1), *picked, -1)
            placements.update(f"{p}:{cid}" for p in picked)
        out += [("component", cid, n, action["id"]) for cid, n in highest.items()]
    return out + [("placement", ref, None, None) for ref in sorted(placements)]


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


steps = sa.table(
    "guide_steps",
    sa.column("revision_id", sa.BigInteger),
    sa.column("step_id", sa.Text),
    sa.column("section_id", sa.Text),
    sa.column("position", sa.BigInteger),
    sa.column("content", postgresql.JSONB),
    sa.column("summary", postgresql.JSONB),
    sa.column("motion", postgresql.JSONB),
    sa.column("size", sa.Integer),
    sa.column("version", sa.Integer),
)
uses = sa.table(
    "guide_uses",
    sa.column("revision_id", sa.BigInteger),
    sa.column("step_id", sa.Text),
    sa.column("kind", sa.String),
    sa.column("ref", sa.Text),
    sa.column("quantity", sa.Numeric),
    sa.column("action_id", sa.Text),
    sa.column("seq", sa.Integer),
)
guides = sa.table(
    "revision_guides",
    sa.column("id", sa.BigInteger),
    sa.column("revision_id", sa.BigInteger),
    sa.column("version", sa.Integer),
    sa.column("doc", postgresql.JSONB),
    sa.column("size", sa.BigInteger),
)


def _batches(bind):
    """Guide rows, a few at a time."""
    last = 0
    while True:
        rows = bind.execute(
            sa.select(guides.c.id, guides.c.revision_id, guides.c.version, guides.c.doc)
            .where(guides.c.id > last)
            .order_by(guides.c.id)
            .limit(_BATCH)
        ).all()
        if not rows:
            return
        yield from rows
        last = rows[-1].id


def upgrade() -> None:
    op.add_column(
        "revision_guides", sa.Column("size", sa.BigInteger, nullable=False, server_default="0")
    )
    op.add_column("revision_guides", sa.Column("warning_count", sa.Integer))
    op.add_column("revision_guides", sa.Column("warning_inputs", sa.String(64)))
    op.create_table(
        "guide_steps",
        sa.Column(
            "revision_id",
            sa.BigInteger,
            sa.ForeignKey("revisions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("step_id", sa.Text, primary_key=True),
        sa.Column("section_id", sa.Text, nullable=False),
        sa.Column("position", sa.BigInteger, nullable=False),
        sa.Column("content", postgresql.JSONB, nullable=False),
        sa.Column("summary", postgresql.JSONB, nullable=False),
        sa.Column("motion", postgresql.JSONB, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
    )
    op.create_index(
        "ix_guide_steps_place", "guide_steps", ["revision_id", "section_id", "position"]
    )
    op.create_table(
        "guide_uses",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("revision_id", sa.BigInteger, nullable=False),
        sa.Column("step_id", sa.Text, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("ref", sa.Text, nullable=False),
        sa.Column("quantity", sa.Numeric),
        sa.Column("action_id", sa.Text),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.ForeignKeyConstraint(
            ["revision_id", "step_id"],
            ["guide_steps.revision_id", "guide_steps.step_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_guide_uses_ref", "guide_uses", ["revision_id", "kind", "ref"])
    op.create_index("ix_guide_uses_step", "guide_uses", ["revision_id", "step_id"])
    op.create_index(
        "uq_guide_uses_action",
        "guide_uses",
        ["revision_id", "ref"],
        unique=True,
        postgresql_where=sa.text("kind = 'action'"),
    )

    bind = op.get_bind()
    for row in _batches(bind):
        new_steps, new_uses = [], []
        for section in row.doc["sections"]:
            for position, step in enumerate(section["steps"]):
                key = {"revision_id": row.revision_id, "step_id": step["id"]}
                new_steps.append(
                    {
                        **key,
                        "section_id": section["id"],
                        "position": _FIRST + position * _GAP,
                        "content": step,
                        "summary": _summary(step),
                        "motion": [
                            {k: a[k] for k in ("id", "adds", "moves", "camera")}
                            for a in step["actions"]
                        ],
                        "size": len(_dumps(step).encode()),
                        "version": row.version,
                    }
                )
                new_uses += [
                    {**key, "kind": k, "ref": r, "quantity": q, "action_id": a, "seq": n}
                    for n, (k, r, q, a) in enumerate(_uses(step))
                ]
        if new_steps:
            bind.execute(steps.insert(), new_steps)
        if new_uses:
            bind.execute(uses.insert(), new_uses)
        head = {**row.doc, "sections": [_head(s) for s in row.doc["sections"]]}
        bind.execute(
            guides.update()
            .where(guides.c.id == row.id)
            .values(doc=head, size=sum(s["size"] for s in new_steps))
        )


def _head(section: dict) -> dict:
    return {"id": section["id"], "title": section["title"]}


def downgrade() -> None:
    bind = op.get_bind()
    for row in _batches(bind):
        found: dict[str, list] = {}
        for section_id, content in bind.execute(
            sa.select(steps.c.section_id, steps.c.content)
            .where(steps.c.revision_id == row.revision_id)
            .order_by(steps.c.position)
        ):
            found.setdefault(section_id, []).append(content)
        doc = {k: v for k, v in row.doc.items() if k != "removed"}
        doc["sections"] = [{**s, "steps": found.get(s["id"], [])} for s in doc["sections"]]
        bind.execute(guides.update().where(guides.c.id == row.id).values(doc=doc))
    op.drop_table("guide_uses")
    op.drop_table("guide_steps")
    for column in ("warning_inputs", "warning_count", "size"):
        op.drop_column("revision_guides", column)

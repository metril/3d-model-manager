"""3D hardware in guides: places, the holes of parts, and the assembly layout
they were placed against

Revision ID: e1b6d4f8a357
Revises: d7a2c5e9f013
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.services import hardware_search

revision: str = "e1b6d4f8a357"
down_revision: str | Sequence[str] | None = "d7a2c5e9f013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BATCH = 200  # steps
_DRAWN = ("hardware_items", "hardware_sources")  # what has a drawn file

steps = sa.table(
    "guide_steps",
    sa.column("revision_id", sa.BigInteger),
    sa.column("step_id", sa.Text),
    sa.column("content", postgresql.JSONB),
    sa.column("summary", postgresql.JSONB),
    sa.column("motion", postgresql.JSONB),
)


def _actions(column: str, change: str) -> str:
    """``column``, a list of actions, with ``change`` made to each."""
    return (
        f"coalesce((select jsonb_agg(a {change} order by n) "
        f"from jsonb_array_elements({column}) with ordinality x(a, n)), '[]')"
    )


def _rewrite(change: str, summary: str) -> None:
    op.execute(
        "update guide_steps set "
        f"content = jsonb_set(content, '{{actions}}', {_actions("content->'actions'", change)}), "
        f"motion = {_actions('motion', change)}, summary = summary {summary}"
    )


def upgrade() -> None:
    op.create_index(
        "uq_guide_uses_place",
        "guide_uses",
        ["revision_id", "ref"],
        unique=True,
        postgresql_where=sa.text("kind = 'place'"),
    )
    op.create_table(
        "part_holes",
        sa.Column(
            "blob_hash",
            sa.CHAR(64),
            sa.ForeignKey("blobs.hash", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("part_key", sa.Text, primary_key=True),
        sa.Column("v", sa.SmallInteger, primary_key=True),
        sa.Column("holes", postgresql.JSONB),
        sa.Column("incomplete", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column("revision_guides", sa.Column("places_layout", sa.String(64)))
    op.add_column("revision_assemblies", sa.Column("layout_hash", sa.String(64)))
    # Files of catalogue items and of their makers; one of each may be drawn.
    op.create_table(
        "hardware_files",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "hardware_id",
            sa.BigInteger,
            sa.ForeignKey("hardware_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id", sa.BigInteger, sa.ForeignKey("hardware_sources.id", ondelete="CASCADE")
        ),
        sa.Column("blob_hash", sa.CHAR(64), sa.ForeignKey("blobs.hash"), nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("cad_state", sa.String(10)),
        sa.Column("cad_error", sa.Text),
        sa.Column(
            "added_by_user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "hardware_id",
            "source_id",
            "name",
            name="uq_hardware_files_name",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index("ix_hardware_files_blob_hash", "hardware_files", ["blob_hash"])
    op.create_index("ix_hardware_files_source_id", "hardware_files", ["source_id"])
    for table in _DRAWN:
        _add_drawn(table)
    _no_built_ins()
    _searchable()
    # Old steps read as having no places.
    _rewrite("""|| '{"places": []}'""", """|| '{"placed": []}'""")


def _add_drawn(table: str) -> None:
    by_user = sa.ForeignKey("users.id", ondelete="SET NULL")
    for column in (
        sa.Column("cad_file_id", sa.BigInteger),
        sa.Column("cad_name", sa.Text),
        sa.Column("cad_pose", postgresql.JSONB),
        sa.Column("cad_by_user_id", sa.BigInteger, by_user),
        sa.Column("cad_state", sa.String(10)),
        sa.Column("cad_error", sa.Text),
    ):
        op.add_column(table, column)
    op.create_foreign_key(
        f"fk_{table}_cad_file_id",
        table,
        "hardware_files",
        ["cad_file_id"],
        ["id"],
        ondelete="SET NULL",
    )


def _drop_places(bind) -> None:
    """Moves of places name nothing once places are gone."""
    revisions = bind.scalars(
        sa.text("select distinct revision_id from guide_uses where kind = 'place'")
    ).all()
    for revision_id in revisions:
        ids = set(
            bind.scalars(
                sa.text("select ref from guide_uses where revision_id = :r and kind = 'place'"),
                {"r": revision_id},
            )
        )
        last = ""
        while True:
            rows = bind.execute(
                sa.select(steps)
                .where(steps.c.revision_id == revision_id, steps.c.step_id > last)
                .order_by(steps.c.step_id)
                .limit(_BATCH)
            ).all()
            if not rows:
                break
            last = rows[-1].step_id
            for row in rows:
                if not ids & row.summary["components"].keys():
                    continue
                content, motion = row.content, row.motion
                for action in (*content["actions"], *motion):
                    for kind in ("adds", "moves"):
                        action[kind] = [e for e in action[kind] if e["component"] not in ids]
                named = row.summary["components"]
                summary = {
                    **row.summary,
                    "components": {k: v for k, v in named.items() if k not in ids},
                }
                bind.execute(
                    steps.update()
                    .where(steps.c.revision_id == revision_id, steps.c.step_id == row.step_id)
                    .values(content=content, motion=motion, summary=summary)
                )
        bind.execute(
            sa.text(
                "delete from guide_uses where revision_id = :r and ("
                "(kind = 'component' and ref = any(:ids)) or "
                "(kind = 'placement' and substr(ref, strpos(ref, ':') + 1) = any(:ids)))"
            ),
            {"r": revision_id, "ids": list(ids)},
        )


def _no_built_ins() -> None:
    """Built-in entries nobody changed, stocked, gave a maker or used go; the
    rest become ordinary."""
    named = "jsonb_build_array(jsonb_build_object('hardware_id', h.id))"
    op.execute(
        "DELETE FROM hardware_items h WHERE h.builtin AND h.updated_at = h.created_at "
        "AND NOT EXISTS (SELECT 1 FROM hardware_stock s WHERE s.hardware_id = h.id) "
        "AND NOT EXISTS (SELECT 1 FROM hardware_sources s WHERE s.hardware_id = h.id) "
        "AND NOT EXISTS (SELECT 1 FROM project_items p WHERE p.hardware_id = h.id) "
        "AND NOT EXISTS (SELECT 1 FROM revision_guides g WHERE g.doc -> 'items' "
        f"@> {named}) "
        f"AND NOT EXISTS (SELECT 1 FROM guide_builds b WHERE b.taken -> 'stock' @> {named})"
    )
    op.drop_column("hardware_items", "builtin")


def _searchable() -> None:
    for column in (
        sa.Column("search", sa.Text, nullable=False, server_default=""),
        sa.Column("rank", sa.SmallInteger, nullable=False, server_default="1"),
        sa.Column("sort_key", sa.Text(collation="C"), nullable=False, server_default=""),
    ):
        op.add_column("hardware_items", column)
    db = op.get_bind()
    read = sa.text(
        "SELECT h.id, h.category, h.spec, h.name, h.standard, ARRAY("
        "SELECT t FROM hardware_sources s, unnest(ARRAY[s.brand, s.part_number]) t "
        "WHERE s.hardware_id = h.id ORDER BY s.id) "
        "FROM hardware_items h WHERE h.id > :after ORDER BY h.id LIMIT 1000"
    )
    write = sa.text(
        "UPDATE hardware_items SET search = :search, rank = :rank, sort_key = :sort_key "
        "WHERE id = :id"
    )
    after = 0
    while rows := db.execute(read, {"after": after}).all():
        db.execute(write, [{"id": r[0], **hardware_search.columns(*r[1:])} for r in rows])
        after = rows[-1][0]
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index(
        "ix_hardware_items_search",
        "hardware_items",
        ["search"],
        postgresql_using="gin",
        postgresql_ops={"search": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_hardware_items_order", "hardware_items", ["rank", "category", "sort_key", "id"]
    )


# What the catalogue held before this revision.
_OLD = (
    "h.category in ('screw', 'nut', 'washer', 'insert', 'standoff', 'magnet', 'bearing') "
    "and (h.category <> 'screw' or h.spec->>'head' in "
    "('socket', 'button', 'countersunk', 'pan', 'hex', 'set'))"
)
_NEW_IDS = f"(select h.id from hardware_items h where not ({_OLD}))"


def _drop_new_kinds() -> None:
    """Entries the schema before cannot read go. Guides and projects keep the
    part by its name, as one of their own; stock of it cannot be kept."""
    op.execute(
        "update revision_guides g set doc = jsonb_set(g.doc, '{items}', ("
        "select jsonb_agg(case when h.id is null then i else i || jsonb_build_object("
        "'hardware_id', null, 'source_id', null, "
        "'name', coalesce(i->>'name', left(h.name, 200))) end order by n) "
        "from jsonb_array_elements(g.doc->'items') with ordinality x(i, n) "
        "left join hardware_items h on h.id = (i->>'hardware_id')::bigint "
        f"and not ({_OLD}))) "
        "where exists (select 1 from jsonb_array_elements(g.doc->'items') i "
        f"where (i->>'hardware_id')::bigint in {_NEW_IDS})"
    )
    op.execute(
        "update project_items p set name = coalesce(p.name, h.name), hardware_id = null, "
        "source_id = null from hardware_items h "
        f"where h.id = p.hardware_id and not ({_OLD})"
    )
    op.execute(f"delete from hardware_stock where hardware_id in {_NEW_IDS}")
    op.execute(f"delete from hardware_items where id in {_NEW_IDS}")


def downgrade() -> None:
    bind = op.get_bind()
    _drop_places(bind)
    _drop_new_kinds()
    _rewrite("- 'places'", "- 'placed'")
    op.execute("delete from guide_uses where kind in ('place', 'placed')")
    op.execute("update revision_guides set warning_count = null, warning_inputs = null")
    for table in _DRAWN:
        op.drop_constraint(f"fk_{table}_cad_file_id", table)
        for name in ("file_id", "name", "pose", "by_user_id", "state", "error"):
            op.drop_column(table, f"cad_{name}")
    op.drop_table("hardware_files")
    op.drop_index("ix_hardware_items_search", "hardware_items")
    op.drop_index("ix_hardware_items_order", "hardware_items")
    for name in ("search", "rank", "sort_key"):
        op.drop_column("hardware_items", name)
    # which entries were built in is gone for good
    op.add_column(
        "hardware_items",
        sa.Column("builtin", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.drop_column("revision_assemblies", "layout_hash")
    op.drop_column("revision_guides", "places_layout")
    op.drop_table("part_holes")
    op.drop_index("uq_guide_uses_place", "guide_uses")

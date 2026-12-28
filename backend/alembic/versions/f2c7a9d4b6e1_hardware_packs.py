"""Hardware packs: imports, what entries and files came from, kinds of packs and
saved column mappings

Revision ID: f2c7a9d4b6e1
Revises: e1b6d4f8a357
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f2c7a9d4b6e1"
down_revision: str | Sequence[str] | None = "e1b6d4f8a357"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = postgresql.JSONB


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True)


def _ref(name: str, target: str, **kw) -> sa.Column:
    return sa.Column(name, sa.BigInteger, sa.ForeignKey(target, ondelete="CASCADE"), **kw)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _false(name: str) -> sa.Column:
    return sa.Column(name, sa.Boolean, nullable=False, server_default=sa.false())


def upgrade() -> None:
    op.add_column("hardware_items", sa.Column("pack_kind", _JSON))
    for table in ("hardware_items", "hardware_sources"):
        op.add_column(table, sa.Column("import_id", sa.BigInteger))
        op.add_column(table, _false("changed"))
    op.add_column("hardware_stock", sa.Column("import_id", sa.BigInteger))
    op.add_column("hardware_stock", sa.Column("import_quantity", sa.Numeric(12, 2)))
    op.create_index("ix_hardware_stock_import_id", "hardware_stock", ["import_id"])
    op.create_table(
        "hardware_imports",
        _id(),
        _ref("user_id", "users.id", nullable=False),
        _false("by_ai"),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("filename", sa.Text, nullable=False),
        sa.Column("pack", _JSON),
        sa.Column("notes", _JSON),
        sa.Column("columns", _JSON),
        sa.Column("samples", _JSON),
        sa.Column("guessed", _JSON),
        sa.Column("mapping", _JSON),
        sa.Column("options", _JSON),
        sa.Column("total", sa.Integer),
        sa.Column("done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error", sa.Text),
        _now("created_at"),
        _now("updated_at"),
    )
    op.create_index("ix_hardware_imports_user_id", "hardware_imports", ["user_id"])
    op.create_index("ix_hardware_imports_state", "hardware_imports", ["state"])
    op.create_table(
        "hardware_import_rows",
        _ref("import_id", "hardware_imports.id", primary_key=True),
        sa.Column("n", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("resource", sa.Text, nullable=False),
        sa.Column("line", sa.Integer, nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("reason", sa.Text),
        sa.Column("kind", sa.Text, nullable=False, server_default=""),
        sa.Column("name", sa.Text, nullable=False, server_default=""),
        sa.Column("part_key", sa.Text),
        sa.Column("maker_key", sa.Text),
        sa.Column("data", _JSON),
        _false("picked"),
        _false("applied"),
        _false("take"),
        _false("adds"),
        _false("stocks"),
        sa.Column("made", _JSON),
    )
    op.create_index(
        "ix_hardware_import_rows_status", "hardware_import_rows", ["import_id", "status", "n"]
    )
    op.create_index(
        "ix_hardware_import_rows_key", "hardware_import_rows", ["import_id", "part_key"]
    )
    op.create_table(
        "hardware_packs",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("version", sa.Text),
        sa.Column("descriptor", _JSON, nullable=False),
        _now("updated_at"),
    )
    op.create_table(
        "hardware_pack_entries",
        _id(),
        _ref("hardware_id", "hardware_items.id", nullable=False),
        _ref("source_id", "hardware_sources.id"),
        sa.Column("pack", sa.Text, nullable=False),
        sa.Column("version", sa.Text),
        sa.Column("resource", sa.Text, nullable=False),
        sa.Column("row_key", sa.Text),
        sa.Column("licenses", _JSON),
        sa.Column("sources", _JSON),
        sa.Column("extra", _JSON),
        sa.UniqueConstraint(
            "hardware_id",
            "source_id",
            "pack",
            name="uq_hardware_pack_entries",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_hardware_pack_entries_row", "hardware_pack_entries", ["pack", "resource", "row_key"]
    )
    op.create_index("ix_hardware_pack_entries_source_id", "hardware_pack_entries", ["source_id"])
    op.create_table(
        "hardware_pack_files",
        _ref("file_id", "hardware_files.id", primary_key=True, autoincrement=False),
        sa.Column("pack", sa.Text, nullable=False),
        sa.Column("licenses", _JSON),
        sa.Column("pose", _JSON),
        sa.Column("import_id", sa.BigInteger),
    )
    op.create_table(
        "hardware_kinds",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("pack", sa.Text, nullable=False),
        sa.Column("definition", _JSON, nullable=False),
        sa.Column("tables", _JSON),
    )
    op.create_table(
        "hardware_mappings",
        _id(),
        _ref("user_id", "users.id", nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("mapping", _JSON, nullable=False),
        sa.UniqueConstraint("user_id", "name", name="uq_hardware_mappings_name"),
    )
    _rename()


def _rename() -> None:
    """Names say a bearing's size, and the unit beside an inch thread, now."""
    from app.services import hardware, hardware_search

    bind = op.get_bind()
    items = sa.table(
        "hardware_items",
        *(sa.column(n) for n in ("id", "category", "name", "standard", "search", "sort_key")),
        sa.column("spec", _JSON),
        sa.column("rank", sa.SmallInteger),
    )
    makers = sa.text(
        "select hardware_id, brand, part_number from hardware_sources "
        "where hardware_id = any(:ids) order by id"
    )
    changed = sa.or_(
        items.c.category == "bearing", items.c.spec["thread"].astext.regexp_match("^(#|[0-9])")
    )
    last = 0
    while True:
        stmt = sa.select(items).where(changed, items.c.id > last).order_by(items.c.id)
        rows = bind.execute(stmt.limit(500)).mappings().all()
        if not rows:
            return
        last = rows[-1]["id"]
        said: dict[int, list] = {}
        for s in bind.execute(makers, {"ids": [r["id"] for r in rows]}):
            said.setdefault(s.hardware_id, []).extend((s.brand, s.part_number))
        for r in rows:
            name = hardware._name(r["spec"])
            columns = hardware_search.columns(
                r["category"], r["spec"], name, r["standard"], said.get(r["id"], [])
            )
            bind.execute(items.update().where(items.c.id == r["id"]).values(name=name, **columns))


def downgrade() -> None:
    for table in (
        "hardware_mappings",
        "hardware_kinds",
        "hardware_pack_files",
        "hardware_pack_entries",
        "hardware_packs",
        "hardware_import_rows",
        "hardware_imports",
    ):
        op.drop_table(table)
    op.drop_column("hardware_items", "pack_kind")
    for table in ("hardware_items", "hardware_sources"):
        op.drop_column(table, "import_id")
        op.drop_column(table, "changed")
    op.drop_index("ix_hardware_stock_import_id", "hardware_stock")
    op.drop_column("hardware_stock", "import_id")
    op.drop_column("hardware_stock", "import_quantity")

"""Assembly guides and the hardware catalogue

Revision ID: b7e2c9a4d1f6
Revises: a9d4c7e2f1b8
"""

from collections.abc import Iterator, Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b7e2c9a4d1f6"
down_revision: str | Sequence[str] | None = "a9d4c7e2f1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen seed: nothing here may import the app.
_LENGTHS = {
    "M2": (4, 5, 6, 8, 10, 12, 14, 16),
    "M2.5": (5, 6, 8, 10, 12, 14, 16, 18, 20),
    "M3": (5, 6, 8, 10, 12, 14, 16, 18, 20, 25, 30, 35, 40),
    "M4": (6, 8, 10, 12, 14, 16, 18, 20, 25, 30, 35, 40),
    "M5": (8, 10, 12, 14, 16, 18, 20, 25, 30, 35, 40, 45, 50),
}
_HEADS = {"socket": "ISO 4762", "button": "ISO 7380", "countersunk": "ISO 10642"}
_SIZES = ("M2", "M2.5", "M3", "M4", "M5", "M6", "M8")
_INSERTS = (
    ("M2.5", 4, 3.6),
    ("M3", 4, 4.6),
    ("M3", 4, 5),
    ("M3", 5.7, 4.6),
    ("M4", 8.1, 5.6),
    ("M5", 9.5, 6.4),
)
_MAGNETS = ((5, 2), (6, 2), (6, 3), (8, 2), (8, 3), (10, 2), (10, 3))
_BEARINGS = (
    ("608", 8, 22, 7),
    ("623", 3, 10, 4),
    ("624", 4, 13, 5),
    ("625", 5, 16, 5),
    ("688", 8, 16, 5),
    ("6000", 10, 26, 8),
    ("6001", 12, 28, 8),
    ("MR105", 5, 10, 4),
    ("MR115", 5, 11, 4),
)


def _row(category: str, name: str, standard: str | None = None, **spec) -> dict:
    fields = (f"{k}={v.lower() if isinstance(v, str) else v}" for k, v in sorted(spec.items()))
    return {
        "key": "|".join([category, *fields]),
        "category": category,
        "spec": {"category": category, **spec},
        "name": name,
        "standard": standard,
        "builtin": True,
    }


def seed_rows() -> Iterator[dict]:
    for head, standard in _HEADS.items():
        for thread, lengths in _LENGTHS.items():
            for length in lengths:
                name = f"Screw, {head} head, {thread} x {length}"
                yield _row("screw", name, standard, head=head, thread=thread, length=length)
    for thread in _SIZES:
        yield _row("nut", f"Nut, hex, {thread}", "ISO 4032", style="hex", thread=thread)
        yield _row("nut", f"Nut, lock, {thread}", style="lock", thread=thread)
        name = f"Washer, flat, {thread}"
        yield _row("washer", name, "ISO 7089", style="flat", thread=thread)
    yield _row("nut", "Nut, square thin, M3", style="square_thin", thread="M3")
    for thread, length, od in _INSERTS:
        name = f"Heat-set insert, {thread} x {length}, OD {od}"
        yield _row("insert", name, thread=thread, length=length, outside_diameter=od)
    for diameter, thickness in _MAGNETS:
        name = f"Magnet, {diameter} x {thickness}"
        yield _row("magnet", name, shape="disc", diameter=diameter, thickness=thickness)
    for code, bore, od, width in _BEARINGS:
        yield _row(
            "bearing", f"Bearing {code}", code=code, bore=bore, outside_diameter=od, width=width
        )


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False)


def _stamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _user(table: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], ["users.id"], name=f"fk_{table}_{column}_users", ondelete="SET NULL"
    )


def upgrade() -> None:
    op.create_table(
        "revision_guides",
        _id(),
        sa.Column("revision_id", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("doc", postgresql.JSONB(), nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.Column("updated_by_user_id", sa.BigInteger()),
        sa.PrimaryKeyConstraint("id", name="pk_revision_guides"),
        sa.UniqueConstraint("revision_id", name="uq_revision_guides_revision_id"),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
            name="fk_revision_guides_revision_id_revisions",
            ondelete="CASCADE",
        ),
        _user("revision_guides", "updated_by_user_id"),
    )
    hardware = op.create_table(
        "hardware_items",
        _id(),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("spec", postgresql.JSONB(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("standard", sa.String(40)),
        sa.Column("brand", sa.String(128)),
        sa.Column("part_number", sa.String(100)),
        sa.Column("hole_mm", sa.Float()),
        sa.Column("notes", sa.Text()),
        sa.Column("created_by_user_id", sa.BigInteger()),
        sa.Column("added_by_ai", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("builtin", sa.Boolean(), server_default=sa.false(), nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.PrimaryKeyConstraint("id", name="pk_hardware_items"),
        sa.UniqueConstraint("key", name="uq_hardware_items_key"),
        _user("hardware_items", "created_by_user_id"),
    )
    op.bulk_insert(hardware, list(seed_rows()))


def downgrade() -> None:
    op.drop_table("hardware_items")
    op.drop_table("revision_guides")

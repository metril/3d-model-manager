"""Imported hardware packs: an import and its previewed rows, what each entry
and file came from, the kinds packs brought, and saved column mappings."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class HardwareImport(Base):
    __tablename__ = "hardware_imports"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    by_ai: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # reading, ready, applying, undoing, done, failed, cancelled, undone
    state: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    pack: Mapped[dict | None] = mapped_column(JSONB)  # the descriptor without resources
    notes: Mapped[list | None] = mapped_column(JSONB)
    columns: Mapped[dict | None] = mapped_column(JSONB)  # how each was read
    samples: Mapped[dict | None] = mapped_column(JSONB)  # of each column, as written
    mapping: Mapped[dict | None] = mapped_column(JSONB)  # the person's correction
    guessed: Mapped[dict | None] = mapped_column(JSONB)  # columns told by their values
    options: Mapped[dict | None] = mapped_column(JSONB)  # of the apply
    total: Mapped[int | None] = mapped_column(Integer)  # of the running phase
    done: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class HardwareImportRow(Base):
    __tablename__ = "hardware_import_rows"
    __table_args__ = (
        Index("ix_hardware_import_rows_status", "import_id", "status", "n"),
        Index("ix_hardware_import_rows_key", "import_id", "part_key"),
    )

    import_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hardware_imports.id", ondelete="CASCADE"), primary_key=True
    )
    n: Mapped[int] = mapped_column(Integer, primary_key=True)
    resource: Mapped[str] = mapped_column(Text, nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)  # row of its table, from 1
    # new, adds, differs, same, refused
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    # to an entry that is there: a maker, empty fields or files
    adds: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # changes nothing but would give the importer stock
    stocks: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    reason: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    name: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    part_key: Mapped[str | None] = mapped_column(Text)
    maker_key: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # candidate and plan
    picked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    applied: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # its differences are ticked and not yet taken
    take: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    made: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # what applying it added


class HardwarePack(Base):
    """A pack that was applied: its descriptor, for what is shown and exported."""

    __tablename__ = "hardware_packs"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[str | None] = mapped_column(Text)
    descriptor: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = _now()


class HardwarePackEntry(Base):
    """That a pack names an entry (or one of its makers), and what it said."""

    __tablename__ = "hardware_pack_entries"
    __table_args__ = (
        UniqueConstraint(
            "hardware_id",
            "source_id",
            "pack",
            name="uq_hardware_pack_entries",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_hardware_pack_entries_row", "pack", "resource", "row_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    hardware_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hardware_items.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("hardware_sources.id", ondelete="CASCADE"), index=True
    )
    pack: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[str | None] = mapped_column(Text)
    resource: Mapped[str] = mapped_column(Text, nullable=False)
    row_key: Mapped[str | None] = mapped_column(Text)  # its primaryKey
    licenses: Mapped[list | None] = mapped_column(JSONB)
    sources: Mapped[list | None] = mapped_column(JSONB)
    extra: Mapped[dict | None] = mapped_column(JSONB)


class HardwarePackFile(Base):
    __tablename__ = "hardware_pack_files"

    file_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hardware_files.id", ondelete="CASCADE"), primary_key=True
    )
    pack: Mapped[str] = mapped_column(Text, nullable=False)
    licenses: Mapped[list | None] = mapped_column(JSONB)
    pose: Mapped[dict | None] = mapped_column(JSONB)  # unit, rotation, seat
    import_id: Mapped[int | None] = mapped_column(BigInteger)  # that added the file


class HardwareKindDef(Base):
    """A kind a pack brought."""

    __tablename__ = "hardware_kinds"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    pack: Mapped[str] = mapped_column(Text, nullable=False)
    definition: Mapped[dict] = mapped_column(JSONB, nullable=False)
    tables: Mapped[dict | None] = mapped_column(JSONB)


class HardwareMapping(Base):
    """How one person reads a supplier's columns, saved under a name."""

    __tablename__ = "hardware_mappings"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_hardware_mappings_name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    mapping: Mapped[dict] = mapped_column(JSONB, nullable=False)

"""Assembly guides (one per revision) and the shared hardware catalogue."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
    func,
    inspect,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import (
    Mapped,
    declared_attr,
    mapped_column,
    object_session,
    relationship,
)

from app.models.base import Base


class RevisionGuide(Base):
    __tablename__ = "revision_guides"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    revision_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("revisions.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    doc: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    # bytes of the steps, for the guide's ceiling
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    # ``warning_count`` holds while ``warning_inputs`` still describes the version
    warning_count: Mapped[int | None] = mapped_column(Integer)
    warning_inputs: Mapped[str | None] = mapped_column(String(64))
    # the assembly's ``layout_hash`` when a place was last written
    places_layout: Mapped[str | None] = mapped_column(String(64))


class GuideStep(Base):
    """One step of a guide; sections and their order are in ``RevisionGuide``."""

    __tablename__ = "guide_steps"

    revision_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("revisions.id", ondelete="CASCADE"), primary_key=True
    )
    step_id: Mapped[str] = mapped_column(Text, primary_key=True)
    section_id: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(BigInteger, nullable=False)  # within the section
    content: Mapped[dict] = mapped_column(JSONB, nullable=False)
    summary: Mapped[dict] = mapped_column(JSONB, nullable=False)
    motion: Mapped[list] = mapped_column(JSONB, nullable=False)  # actions without texts
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)  # last changed by

    __table_args__ = (Index("ix_guide_steps_place", "revision_id", "section_id", "position"),)


class GuideUse(Base):
    """What a step refers to, for checks that must not read other steps."""

    __tablename__ = "guide_uses"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    revision_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    step_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    ref: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric)
    action_id: Mapped[str | None] = mapped_column(Text)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)  # order within the step

    __table_args__ = (
        ForeignKeyConstraint(
            ["revision_id", "step_id"],
            ["guide_steps.revision_id", "guide_steps.step_id"],
            ondelete="CASCADE",
        ),
        Index("ix_guide_uses_ref", "revision_id", "kind", "ref"),
        Index("ix_guide_uses_step", "revision_id", "step_id"),
        Index(
            "uq_guide_uses_action",
            "revision_id",
            "ref",
            unique=True,
            postgresql_where=text("kind = 'action'"),
        ),
        Index(
            "uq_guide_uses_place",
            "revision_id",
            "ref",
            unique=True,
            postgresql_where=text("kind = 'place'"),
        ),
    )


class Drawn:
    """The file of ``hardware_files`` that is drawn, its pose and state: of an
    entry (for every maker), and of one maker."""

    @declared_attr
    def cad_file_id(cls) -> Mapped[int | None]:  # noqa: N805
        key = ForeignKey(
            "hardware_files.id",
            ondelete="SET NULL",
            use_alter=True,
            name=f"fk_{cls.__tablename__}_cad_file_id",
        )
        return mapped_column(BigInteger, key, index=True)

    @declared_attr
    def cad_by_user_id(cls) -> Mapped[int | None]:  # noqa: N805
        return mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"))

    cad_name: Mapped[str | None] = mapped_column(Text)
    cad_pose: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    cad_state: Mapped[str | None] = mapped_column(String(10))  # pending, ready, failed
    cad_error: Mapped[str | None] = mapped_column(Text)


class HardwareItem(Drawn, Base):
    """``key`` and ``name`` are built from the spec by ``services.hardware``."""

    __tablename__ = "hardware_items"
    __table_args__ = (
        Index(
            "ix_hardware_items_search",
            "search",
            postgresql_using="gin",
            postgresql_ops={"search": "gin_trgm_ops"},
        ),
        Index("ix_hardware_items_order", "rank", "category", "sort_key", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    # ``key`` without material and finish: what stock is matched by.
    base_key: Mapped[str] = mapped_column(
        Text,
        Computed(r"regexp_replace(key, '\|(material|finish)=[^|]*', '', 'g')", persisted=True),
        nullable=False,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(20), nullable=False)
    spec: Mapped[dict] = mapped_column(JSONB, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    standard: Mapped[str | None] = mapped_column(String(40))
    notes: Mapped[str | None] = mapped_column(Text)
    # of a kind a pack brought: id, values, shape
    pack_kind: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    added_by_ai: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # the hardware import that made it; None: by hand
    import_id: Mapped[int | None] = mapped_column(BigInteger)
    # a person or someone else's import has changed it since: an undo leaves it
    changed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # written with the entry from the rest of it (``services.hardware_search``)
    search: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    rank: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    sort_key: Mapped[str] = mapped_column(Text(collation="C"), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class HardwareSource(Drawn, Base):
    """One maker's version of a catalogue entry."""

    __tablename__ = "hardware_sources"
    __table_args__ = (
        UniqueConstraint("hardware_id", "maker_key", name="uq_hardware_sources_maker"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    hardware_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hardware_items.id", ondelete="CASCADE"), nullable=False
    )
    brand: Mapped[str] = mapped_column(String(128), nullable=False, server_default=text("''"))
    part_number: Mapped[str | None] = mapped_column(String(100))
    # Brand and part number without case and extra spaces.
    maker_key: Mapped[str] = mapped_column(Text, nullable=False)
    hole_mm: Mapped[float | None] = mapped_column(Float)
    url: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    # the hardware import that made it; None: by hand
    import_id: Mapped[int | None] = mapped_column(BigInteger)
    # a person or someone else's import has changed it since: an undo leaves it
    changed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class HardwareFile(Base):
    """A file of a catalogue entry, of all its makers or of one; the bytes are
    kept by ``pipeline.hardware_cad``."""

    __tablename__ = "hardware_files"
    __table_args__ = (
        UniqueConstraint(
            "hardware_id",
            "source_id",
            "name",
            name="uq_hardware_files_name",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    hardware_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hardware_items.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("hardware_sources.id", ondelete="CASCADE"), index=True
    )
    blob_hash: Mapped[str] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # cad|document|image|other
    source_url: Mapped[str | None] = mapped_column(Text)  # where it came from (http/https)
    license: Mapped[str | None] = mapped_column(Text)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    added_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    # of its own conversion, while chosen to be drawn: pending, failed
    cad_state: Mapped[str | None] = mapped_column(String(10))
    cad_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# The database removes an entry's makers with it (ON DELETE CASCADE).
HardwareItem.sources = relationship(
    HardwareSource, lazy="selectin", order_by=HardwareSource.id, passive_deletes="all"
)


class HardwareStock(Base):
    """How many of a catalogue entry one person has of one maker (none: not
    known). 0 stays as a row."""

    __tablename__ = "hardware_stock"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "hardware_id",
            "source_id",
            name="uq_hardware_stock_user_item",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("quantity >= 0", name="ck_hardware_stock_quantity"),
        Index("ix_hardware_stock_hardware_id", "hardware_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    hardware_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hardware_items.id", ondelete="RESTRICT"), nullable=False
    )
    source_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("hardware_sources.id", ondelete="RESTRICT"), index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric)
    location_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("storage_locations.id", ondelete="SET NULL")
    )
    notes: Mapped[str | None] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # made by a hardware import, with this amount: its undo takes it back while so
    import_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    import_quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))


# what a person sets; what the app works out (search words, a fitted pose) is not
_SET_BY_PERSON = ("notes", "cad_file_id", "cad_name")
_WATCHED = {
    HardwareItem: ("spec", "name", "standard", "key", *_SET_BY_PERSON),
    HardwareSource: ("brand", "part_number", "url", "hole_mm", *_SET_BY_PERSON),
}


def _mark_changed(mapper, connection, row) -> None:
    """A change to what an import made, by anyone but that import: its undo then
    leaves the part (``session.info`` names the import that is at work)."""
    session = object_session(row)
    if row.import_id is None or session.info.get("hardware_import") == row.import_id:
        return
    attrs = inspect(row).attrs
    changed = any(attrs[name].history.has_changes() for name in _WATCHED[type(row)])
    placed = attrs["cad_pose"].history.has_changes() and (row.cad_pose or {}).get("by") == "person"
    if changed or placed:
        row.changed = True


for _model in _WATCHED:
    event.listen(_model, "before_update", _mark_changed)


class GuideProgress(Base):
    """One person's tick on a step, printed part, bought item or tool."""

    __tablename__ = "guide_progress"

    revision_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("revisions.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    item_id: Mapped[str] = mapped_column(Text, primary_key=True)
    done_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GuideComment(Base):
    """A person's remark on a version's guide, or on one of its steps."""

    __tablename__ = "guide_comments"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    revision_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False
    )
    step_id: Mapped[str | None] = mapped_column(Text)  # may name a step that is gone
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )

    __table_args__ = (
        Index("ix_guide_comments_revision", "revision_id", "id"),
        Index(
            "ix_guide_comments_open",
            "revision_id",
            "step_id",
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )


class GuideBuild(Base):
    """One person's making of ``copies`` of a model; open while ``finished_at`` is null."""

    __tablename__ = "guide_builds"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    model_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("models.id", ondelete="CASCADE"), nullable=False
    )
    revision_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("revisions.id", ondelete="SET NULL")
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    copies: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    # prints after this count; NULL: every print so far
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    taken: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))  # what Finish took

    __table_args__ = (
        CheckConstraint("copies BETWEEN 1 AND 999", name="copies"),
        Index(
            "uq_guide_builds_open",
            "model_id",
            "user_id",
            unique=True,
            postgresql_where=text("finished_at IS NULL"),
        ),
        Index("ix_guide_builds_mine", "model_id", "user_id", "finished_at"),
    )

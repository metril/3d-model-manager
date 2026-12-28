"""Assembly guides (one per revision) and the shared hardware catalogue."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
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
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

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


class HardwareItem(Base):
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
    category: Mapped[str] = mapped_column(String(20), nullable=False)
    spec: Mapped[dict] = mapped_column(JSONB, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    standard: Mapped[str | None] = mapped_column(String(40))
    brand: Mapped[str | None] = mapped_column(String(128))
    part_number: Mapped[str | None] = mapped_column(String(100))
    hole_mm: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    added_by_ai: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # written with the entry from the rest of it (``services.hardware_search``)
    search: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    rank: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    sort_key: Mapped[str] = mapped_column(Text(collation="C"), nullable=False, server_default="")
    # the file of ``hardware_files`` that is drawn, its pose and state
    cad_file_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "hardware_files.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_hardware_items_cad_file_id",
        ),
    )
    cad_name: Mapped[str | None] = mapped_column(Text)
    cad_pose: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    cad_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    cad_state: Mapped[str | None] = mapped_column(String(10))  # pending, ready, failed
    cad_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class HardwareFile(Base):
    """A file of a catalogue entry; its bytes are kept by ``pipeline.hardware_cad``."""

    __tablename__ = "hardware_files"
    __table_args__ = (UniqueConstraint("hardware_id", "name", name="uq_hardware_files_name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    hardware_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hardware_items.id", ondelete="CASCADE"), nullable=False
    )
    blob_hash: Mapped[str] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)  # cad|document|image|other
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    added_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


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

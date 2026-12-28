"""Printer domain: registered printers and their print jobs (SPEC ``printers``,
``print_jobs``).
"""

from datetime import datetime

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, str_enum
from app.models.enums import (
    ArchiveFetchState,
    ArchiveResult,
    ArchiveVerdict,
    PrinterKind,
    PrintJobOrigin,
    PrintJobState,
    VerdictSource,
)


class Printer(Base):
    """A registered printer (SPEC ``printers``). v1 ships only ``bambu_lan``,
    behind the extensible ``PrinterAdapter`` interface (SPEC "Printer
    integration").
    """

    __tablename__ = "printers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[PrinterKind] = mapped_column(str_enum(PrinterKind, "printer_kind"), nullable=False)
    # SPEC literally types this ``inet``, but the SMB backend section allows
    # DNS-name addressing too and ``inet`` would reject hostnames -- String
    # is the safe superset (accepts both a static IP and a DNS/mDNS name).
    host: Mapped[str] = mapped_column(String, nullable=False)
    serial: Mapped[str] = mapped_column(String, nullable=False)
    access_code_enc: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(String)
    # Last nozzle diameter printerd saw (live value lives in Redis state).
    nozzle_mm: Mapped[float | None] = mapped_column(Float)
    # Per-hour wear/depreciation rate added on top of the global machine rate
    # (NULL = no printer-specific wear charge).
    wear_cost_per_hour: Mapped[float | None] = mapped_column(Float)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
    # Cut the printer's power plug(s) when the queue drains (no more work).
    power_off_when_drained: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    options: Mapped[dict | None] = mapped_column(JSONB)
    # R13c: `{x, y, z}` mm, used by `GcodePreview`'s build-plate render.
    # Seeded from a small model-name -> volume map on create (see
    # `app.schemas.printers.seed_build_volume_mm`); editable afterward.
    build_volume_mm: Mapped[dict | None] = mapped_column(JSONB)
    # Q7: the dispatcher skips a printer in maintenance mode.
    maintenance_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # T3: set by printerd on FINISH/FAILED, cleared by `POST /printers/{id}/clear-plate`.
    # Gates dispatch only when the `queue.require_plate_clear` setting is on.
    awaiting_plate_clear: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )
    # When printerd last saw the printer enter FAILED / when a person last
    # confirmed the plate. A FAILED printer is dispatchable only once
    # ``plate_cleared_at >= failed_at`` (see dispatcher.failure_acknowledged).
    failed_at: Mapped[datetime | None] = mapped_column()
    plate_cleared_at: Mapped[datetime | None] = mapped_column()


class PlateReference(Base):
    """V4: one empty-plate reference frame for plate-empty detection, per
    printer + plate type (``plate_type`` '' = unspecified). At most
    ``plate_detection.MAX_REFERENCES`` per (printer, plate type); the oldest
    is rotated out."""

    __tablename__ = "plate_references"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    printer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("printers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    plate_type: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    label: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    jpeg: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class AmsLabel(Base):
    """T3: user label for one physical AMS unit, keyed by its serial so it
    survives moving the unit between printers."""

    __tablename__ = "ams_labels"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ams_serial: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    ams_id: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class PrintJob(Base):
    """A send-to-printer job and its live/last-known status (SPEC
    ``print_jobs``).
    """

    __tablename__ = "print_jobs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # NULL once the printer is deleted: the history stays, under ``printer_name``.
    printer_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("printers.id", ondelete="SET NULL")
    )
    printer_name: Mapped[str | None] = mapped_column(Text)
    # NULL for an `external` job (a print the printer started on its own).
    file_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("files.id", ondelete="SET NULL"), nullable=True
    )
    origin: Mapped[PrintJobOrigin] = mapped_column(
        str_enum(PrintJobOrigin, "print_job_origin"),
        nullable=False,
        server_default=text("'app'"),
    )
    plate: Mapped[int | None] = mapped_column(Integer)
    # ``identify_id``s the printer accepted a skip of during this print
    skipped_objects: Mapped[list[int] | None] = mapped_column(JSONB(none_as_null=True))
    subtask_name: Mapped[str | None] = mapped_column(String)
    state: Mapped[PrintJobState] = mapped_column(
        str_enum(PrintJobState, "print_job_state"), nullable=False, index=True
    )
    progress_pct: Mapped[float | None] = mapped_column(Float)
    remaining_min: Mapped[int | None] = mapped_column(Integer)
    layer: Mapped[int | None] = mapped_column(Integer)
    total_layers: Mapped[int | None] = mapped_column(Integer)
    printer_error: Mapped[str | None] = mapped_column(Text)
    # SPEC shorthand "timestamps" -- print_jobs has a genuine
    # queued/started/finished lifecycle (see the state enum), so all three
    # are kept distinct rather than collapsing to created_at alone.
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    # When the job last entered PAUSED; cleared on resume/terminal.
    paused_at: Mapped[datetime | None]
    # When the start command was sent (state -> STARTING). The dispatcher fails
    # a job stuck here unless the printer is visibly preparing/printing it.
    starting_at: Mapped[datetime | None]
    # The printer's ``print_error`` when the job entered STARTING (None =
    # unknown). The same value later is a leftover of a previous print.
    print_error_at_send: Mapped[int | None]
    # Set when the run's archive/print was deleted on purpose: the job row stays
    # (spool usage, queue, billing reference it) but `archive_sweep` must never
    # re-archive it and the job lists hide it.
    archive_dismissed_at: Mapped[datetime | None]
    raw_status: Mapped[dict | None] = mapped_column(JSONB)
    __table_args__ = (Index("ix_print_jobs_printer_state", "printer_id", "state"),)
    # Slicer filament index -> AMS tray, as sent (app-origin jobs only).
    ams_mapping: Mapped[list | None] = mapped_column(JSONB)
    # P5 spool tray plan: `{"start": [tray...], "end": [tray...]}` AMS tray
    # state captured at job start/end, for reconciling spool usage.
    tray_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    # P8 Home Assistant plan: the `ha:energy:acc:{pid}` running-total
    # accumulator (kWh), snapshotted by printerd at job start/finish so
    # `app.services.costing.job_energy_kwh` can price the delta even
    # through an intervening counter reset.
    energy_start_kwh: Mapped[float | None] = mapped_column(Float)
    energy_end_kwh: Mapped[float | None] = mapped_column(Float)
    # Electricity price (per kWh) sampled from the configured HA sensor at job
    # start/finish; NULL when the source is fixed or the sensor was unavailable.
    energy_price_start: Mapped[float | None] = mapped_column(Float)
    energy_price_end: Mapped[float | None] = mapped_column(Float)


class PrintArchive(Base):
    """The archived record of one finished print job (P2): artifact blobs
    pulled off the printer plus run metadata. One row per job."""

    __tablename__ = "print_archives"
    # ``release_blobs`` asks "does any archive still reference this blob?" per
    # column; partial indexes keep that off a seq scan (most rows are NULL).
    __table_args__ = (
        *(
            Index(
                f"ix_print_archives_{col}",
                col,
                postgresql_where=text(f"{col} IS NOT NULL"),
            )
            for col in (
                "archive_blob",
                "thumbnail_blob",
                "snapshot_blob",
                "timelapse_blob",
                "source_blob",
                "f3d_blob",
            )
        ),
        Index(
            "ix_print_archives_photos",
            "photos",
            postgresql_using="gin",
            postgresql_ops={"photos": "jsonb_path_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    print_job_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("print_jobs.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    model_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("models.id", ondelete="SET NULL"), index=True
    )
    revision_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("revisions.id", ondelete="SET NULL")
    )
    archive_blob: Mapped[str | None] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash", ondelete="SET NULL")
    )
    thumbnail_blob: Mapped[str | None] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash", ondelete="SET NULL")
    )
    snapshot_blob: Mapped[str | None] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash", ondelete="SET NULL")
    )
    timelapse_blob: Mapped[str | None] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash", ondelete="SET NULL")
    )
    # W5 layer timelapse: frames stitched / last layer captured (NULL for a
    # printer-recorded timelapse).
    timelapse_frames: Mapped[int | None] = mapped_column(Integer)
    timelapse_layers: Mapped[int | None] = mapped_column(Integer)
    # P4 camera plan: a free-text note about the captured media (e.g. "camera
    # disconnected mid-print").
    media_note: Mapped[str | None] = mapped_column(Text)
    result: Mapped[ArchiveResult] = mapped_column(
        str_enum(ArchiveResult, "archive_result"), nullable=False, index=True
    )
    duration_s: Mapped[int | None] = mapped_column(Integer)
    # [{tray, type, color, grams, meters}]
    est_filament: Mapped[list | None] = mapped_column(JSONB)
    plate: Mapped[int | None] = mapped_column(Integer)
    slicer_meta: Mapped[dict | None] = mapped_column(JSONB)
    fetch_state: Mapped[ArchiveFetchState] = mapped_column(
        str_enum(ArchiveFetchState, "archive_fetch_state"),
        nullable=False,
        server_default=text("'pending'"),
    )
    fetch_error: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # V4: explicit project link (progress also auto-matches by model/plate).
    project_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # T7 archive extras.
    notes: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    result_override: Mapped[ArchiveResult | None] = mapped_column(
        str_enum(ArchiveResult, "archive_result_override"), nullable=True
    )
    confirm_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # sha256 hex of the plaintext token (only ever shown in the notification).
    confirm_token: Mapped[str | None] = mapped_column(Text, unique=True)
    confirm_token_used_at: Mapped[datetime | None] = mapped_column()
    confirm_expires_at: Mapped[datetime | None] = mapped_column()
    user_verdict: Mapped[ArchiveVerdict | None] = mapped_column(
        str_enum(ArchiveVerdict, "archive_user_verdict"), nullable=True
    )
    user_verdict_source: Mapped[VerdictSource | None] = mapped_column(
        str_enum(VerdictSource, "archive_verdict_source"), nullable=True
    )
    verdict_at: Mapped[datetime | None] = mapped_column()
    verdict_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # [{filename, blob, kind: photo|timelapse, uploaded_by, at}]
    photos: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # Source attachments: the editable project behind the print. `source_*` is
    # the slicer project / CAD export (3MF, STEP, STL ...), `f3d_*` the Fusion
    # (or any other native CAD) file. Blobs live under the archive store.
    source_blob: Mapped[str | None] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash", ondelete="SET NULL")
    )
    source_name: Mapped[str | None] = mapped_column(Text)
    f3d_blob: Mapped[str | None] = mapped_column(
        CHAR(64), ForeignKey("blobs.hash", ondelete="SET NULL")
    )
    f3d_name: Mapped[str | None] = mapped_column(Text)
    # True when the source was linked from the library model, not uploaded.
    source_linked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    # W5: runs (``prints.archive_id``) of this file+plate. The per-run columns
    # above (result, media, verdict, ``print_job_id``) mirror the latest run.
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))

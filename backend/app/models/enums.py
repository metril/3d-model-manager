"""``StrEnum`` types backing the ``sa.Enum(..., native_enum=False)`` columns.

Values (not member names) are what SPEC lists and what gets persisted to the
DB (see ``app.models.base.str_enum``). Where SPEC marks a column ``enum``
without spelling out a value list (``imports.site``, ``imports.state``),
values below are a judgment call grounded in the "Gallery importers" and
"Data model" SPEC sections.
"""

from enum import StrEnum

TRASH_HOLD = "model_in_trash"  # PrintQueueEntry.hold_reason for entries of trashed models


class BlobKind(StrEnum):
    """Coarse content category of a blob (SPEC ``blobs.kind``)."""

    MESH = "mesh"
    CAD = "cad"
    SLICED = "sliced"
    GCODE = "gcode"
    IMAGE = "image"
    # R13c: reference documents attached to a model (instructions, BOMs,
    # notes) -- distinct from every other kind, which are all 3D-printing
    # artifacts. Never enters the GLB/thumb pipeline (see `PIPELINE_STEPS`).
    DOC = "doc"
    # P4 camera plan: printer-captured snapshot/timelapse media
    # (`PrintArchive.snapshot_blob`/`timelapse_blob`).
    VIDEO = "video"
    OTHER = "other"


class BlobFormat(StrEnum):
    """File format of a blob (SPEC ``blobs.format``)."""

    STL = "stl"
    THREEMF = "3mf"
    OBJ = "obj"
    STEP = "step"
    IGES = "iges"
    GCODE_3MF = "gcode_3mf"
    GCODE = "gcode"
    PNG = "png"
    JPG = "jpg"
    WEBP = "webp"
    # R13c: doc formats (`BlobKind.DOC`) -- see `infer_blob_kind_format`.
    PDF = "pdf"
    MD = "md"
    TXT = "txt"
    DOCX = "docx"
    # P4 camera plan: timelapse video formats (`BlobKind.VIDEO`).
    MP4 = "mp4"
    AVI = "avi"
    OTHER = "other"


class DerivativeKind(StrEnum):
    """Kind of generated derivative (SPEC ``derivatives.kind``)."""

    THUMB_256 = "thumb_256"
    THUMB_1024 = "thumb_1024"
    GLB = "glb"
    GLB_PREVIEW = "glb_preview"


class DerivativeStatus(StrEnum):
    """Pipeline status shared by ``derivatives.status`` and
    ``assembly_thumbs.status`` (SPEC states the latter tersely as bare
    ``status`` right after defining this same status vocabulary for
    ``derivatives`` -- reusing one enum for both is the natural reading).
    """

    PENDING = "pending"
    OK = "ok"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


class PrinterKind(StrEnum):
    """Discriminates ``PrinterAdapter`` implementations (SPEC ``printers.kind``).

    Only ``bambu_lan`` ships in v1; future adapters (Moonraker/Klipper,
    OctoPrint, PrusaLink) add members here without core changes.
    """

    BAMBU_LAN = "bambu_lan"


class PrintJobState(StrEnum):
    """Lifecycle of a print job (SPEC ``print_jobs.state``)."""

    QUEUED = "queued"
    UPLOADING = "uploading"
    STARTING = "starting"
    PRINTING = "printing"
    PAUSED = "paused"
    FINISHED = "finished"
    FAILED = "failed"
    CANCELED = "canceled"


class ImportSite(StrEnum):
    """Gallery site an import came from (SPEC ``imports.site``, values not
    enumerated in SPEC -- taken from the "Gallery importers" table).
    """

    THINGIVERSE = "thingiverse"
    PRINTABLES = "printables"
    MAKERWORLD = "makerworld"


class ImportState(StrEnum):
    """Lifecycle of a gallery import (SPEC ``imports.state``, values not
    enumerated in SPEC -- inferred from the importer flow: canonicalize ->
    fetch_metadata -> resolve_download -> ingest, atomic on success).
    """

    PENDING = "pending"
    FETCHING = "fetching"
    DOWNLOADING = "downloading"
    DONE = "done"
    FAILED = "failed"


class CollectionSyncMode(StrEnum):
    """What a periodic collection sync does with a NEWLY discovered item
    (M8 H). Chosen per followed list, so a trusted collection can auto-import
    while a noisy one only queues items for approval."""

    AUTO = "auto"  # import it straight into the library
    REVIEW = "review"  # queue it in `pending_imports` for one-click approval


class PrintResult(StrEnum):
    """Outcome of a logged print attempt (Branch 5 Task 1 ``prints.result``) --
    a user-entered per-model print history, distinct from ``print_jobs.state``
    (live send-to-printer telemetry, M4)."""

    SUCCESS = "success"
    FAIL = "fail"
    PARTIAL = "partial"


class UserRole(StrEnum):
    """Account role (P1 multi-user): ``admin`` manages everything, ``member``
    works with the library, ``viewer`` is read-only."""

    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"


class MembershipSource(StrEnum):
    """How a ``group_members`` row came to exist: set by an admin
    (``local``) or synced from an OIDC groups claim (``oidc``)."""

    LOCAL = "local"
    OIDC = "oidc"


class PrintJobOrigin(StrEnum):
    """Where a print job came from: started by the app, or detected as a
    print the printer began on its own (P2 ``print_jobs.origin``)."""

    APP = "app"
    EXTERNAL = "external"


class ArchiveResult(StrEnum):
    """How an archived run ended (P2 ``print_archives.result``)."""

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    STOPPED = "stopped"


class ArchiveVerdict(StrEnum):
    """T7 outcome-confirm verdict on an archived run."""

    GOOD = "good"
    BAD = "bad"


class VerdictSource(StrEnum):
    DIALOG = "dialog"
    LINK = "link"
    PLATE_CLEAR = "plate_clear"
    CARD = "card"
    API = "api"


class ArchiveFetchState(StrEnum):
    """Progress of pulling a run's artifacts off the printer (P2
    ``print_archives.fetch_state``)."""

    PENDING = "pending"
    DONE = "done"
    MISSING = "missing"
    ERROR = "error"


class PrintSource(StrEnum):
    """Whether a ``prints`` row was logged by hand or created by the archiver
    (P2 ``prints.source``)."""

    MANUAL = "manual"
    AUTO = "auto"


class PrintQuality(StrEnum):
    """User verdict on a finished run (P2 ``prints.quality``)."""

    GOOD = "good"
    REJECT = "reject"


class ProfileKind(StrEnum):
    """Which role a slicer profile fills (P6 ``slicer_profiles.kind``):
    machine ("printer"), print settings ("process"), or filament."""

    PRINTER = "printer"
    PROCESS = "process"
    FILAMENT = "filament"


class ProfileSource(StrEnum):
    """How a ``slicer_profiles`` row came to exist (P6): parsed from an
    imported bundle/sidecar (default), or hand-entered via the API (M7
    final-review fix wave: renamed from ``manual`` to ``builtin`` to match
    the spec's own wording)."""

    IMPORT = "import"
    BUILTIN = "builtin"
    # Pulled from the slicer sidecar's bundled Bambu presets (re-sync may
    # overwrite it); editing one flips it to BUILTIN so it's never clobbered.
    SYNCED = "synced"


class Fanout(StrEnum):
    """How a ``print_recipes`` row spreads copies across eligible printers
    (P6 dispatcher ``select_printers``)."""

    SINGLE = "single"
    SPREAD = "spread"
    FIRST_N = "first_n"


class QueueState(StrEnum):
    """Lifecycle of a ``print_queue`` entry through the P6 slice-and-dispatch
    pipeline, from enqueue to a finished print."""

    WAITING = "waiting"
    SLICING = "slicing"
    READY = "ready"
    DISPATCHED = "dispatched"
    HELD = "held"
    FAILED = "failed"
    DONE = "done"
    SKIPPED = "skipped"


class LedgerKind(StrEnum):
    """Kind of a ``ledger_entries`` row (P7 review/billing plan). ``deposit``/
    ``adjustment``/``charge`` feed the cost center's cached ``balance``
    (``BALANCE_KINDS``); ``reservation``/``release`` are the paired
    hold-then-undo pair a queue item posts while its estimate is pending
    settlement (``RESERVE_KINDS``), netting to zero once released."""

    DEPOSIT = "deposit"
    ADJUSTMENT = "adjustment"
    CHARGE = "charge"
    RESERVATION = "reservation"
    RELEASE = "release"


class ReviewState(StrEnum):
    """Lifecycle of a ``print_queue`` entry through the P7 review gate:
    ``none`` (review not required), ``pending`` (awaiting a reviewer),
    ``approved``, or ``rejected``."""

    NONE = "none"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class HaRole(StrEnum):
    """What a linked Home Assistant entity feeds (P8 ``ha_links.role``):
    an energy accumulator for cost tracking, a power sensor, or an alert
    source (door/smoke/temp/humidity) that can hold the dispatcher and/or
    pause a running print."""

    ENERGY_KWH = "energy_kwh"
    POWER_W = "power_w"
    DOOR = "door"
    SMOKE = "smoke"
    TEMP = "temp"
    HUMIDITY = "humidity"


class SpoolUsageSource(StrEnum):
    """How a ``spool_usage`` row's grams were determined (P5 spool tray
    plan): parsed from a sliced 3MF, inferred from an AMS weight delta, or
    entered by hand."""

    THREE_MF = "3mf"
    AMS_DELTA = "ams_delta"
    MANUAL = "manual"


class VirtualPrinterMode(StrEnum):
    """What a ``virtual_printers`` row does with a job a slicer "prints" to
    it (Q11): ``archive`` stores the file only; ``queue`` adds a READY queue
    entry; ``review`` adds it pending in the review inbox; ``proxy`` queues
    it pinned to ``target_printer_id`` (the dispatcher plans the AMS
    mapping against that real printer)."""

    QUEUE = "queue"
    REVIEW = "review"
    ARCHIVE = "archive"
    PROXY = "proxy"


class PartsStatus(StrEnum):
    PENDING = "pending"
    OK = "ok"
    SINGLE = "single"
    TOO_LARGE = "too_large"
    FAILED = "failed"

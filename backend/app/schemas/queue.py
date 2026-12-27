"""Print queue: an ordered "models to print" worklist (Branch 4 Task 1),
extended by the P6 slicer/dispatch plan (Task 6) with per-file queue items
that carry a plate/printer/recipe and track their own slice-and-send
lifecycle.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from app.models.enums import QueueState, ReviewState
from app.schemas.library import FileOut, ModelSummary
from app.schemas.slice_overrides import SliceBase, SliceOverrides


class CreatedByOut(BaseModel):
    """M6: who queued an item -- just enough for the review inbox to show
    a name without a separate `/users/{id}` round trip."""

    id: int
    username: str


class PlanOptions(BaseModel):
    """Pre-print toggles shared by the print-plan preview (``app.schemas
    .print_flow.PlanOut``, which re-exports this) and a per-file queue
    entry's stored ``print_options`` (P6 Task 6). Defined here rather than
    in ``print_flow`` to avoid a ``printers -> queue -> print_flow ->
    printers`` import cycle (``app.schemas.printers`` imports
    ``QueueEntryOut``, and ``print_flow`` imports from ``printers``).
    """

    bed_levelling: bool = True
    flow_cali: bool = True
    timelapse: bool = False


class QueueEnqueueIn(BaseModel):
    # Bare legacy entry (model only, no specific file chosen yet) when
    # ``file_id`` is None -- idempotent, unchanged from Branch 4 Task 1.
    model_id: int | None = Field(None, description="Model to queue. Needed without file_id.")
    file_id: int | None = Field(None, description="File to queue.")
    plate: int | None = Field(None, ge=1, description="Plate number.")
    printer_id: int | None = Field(None, description="Printer to print on. Empty means any.")
    recipe_id: int | None = Field(None, description="Recipe to slice with.")
    copies: int = Field(1, ge=1, le=50, description="Number of copies.")
    ams_mapping: list[int] | None = Field(None, description="AMS tray for each filament slot.")
    options: PlanOptions | None = Field(None, description="Pre-print options.")
    # ``PrintDialog``'s "Slice and send": inserts at position 1 instead of
    # appending at the end.
    front: bool = Field(False, description="Put it first in the queue.")
    # P7 review/billing plan: which cost center to reserve against when
    # billing is on. ``None`` lazily resolves to the enqueuer's own private
    # center (``app.services.billing.ensure_private_center``).
    cost_center_id: int | None = Field(None, description="Cost center to bill.")
    # T4 scheduling (see ``app.services.dispatcher``).
    scheduled_at: AwareDatetime | None = Field(None, description="Do not start before this time.")
    manual_start: bool = Field(False, description="Wait until someone starts it.")
    require_previous_success: bool = Field(
        False, description="Skip it if the previous print on the printer failed."
    )
    auto_off_after: bool = Field(False, description="Power the printer off afterwards.")
    preheat_override: Literal["on", "off"] | None = Field(
        None, description="Turn preheating on or off for this entry."
    )
    preheat_chamber_target: int | None = Field(
        default=None, ge=0, le=65, description="Chamber temperature for preheating, degrees C."
    )
    batch_id: int | None = Field(None, description="Add it to this batch.")
    # Queue a recipe slice even when the part does not fit the printer bed.
    force: bool = Field(False, description="Slice even if the part does not fit the bed.")
    # Deprecated alias for ``base="file"``.
    file_settings: bool = Field(False, description='Deprecated alias for base="file".')
    # What the slice starts from: the 3MF's own settings or the recipe. Omitted =
    # "file" when ``file_settings``, else "recipe" when ``recipe_id`` is set.
    base: SliceBase | None = Field(
        None, description="Slice from the file's own settings or the recipe."
    )
    overrides: SliceOverrides | None = Field(None, description="Settings to change for this slice.")


class QueueEnqueuePlatesIn(BaseModel):
    """``POST /queue/plates``: one entry per plate of a file, grouped into a
    print batch. ``printer_id`` None = any compatible printer (the dispatcher
    assigns each plate to the next idle one and maps AMS at that moment)."""

    file_id: int
    plates: list[int] = Field(min_length=1, max_length=50)
    printer_id: int | None = None
    recipe_id: int | None = None
    copies: int = Field(1, ge=1, le=50)
    ams_mapping: list[int] | None = None
    # plate number (as string) -> AMS mapping for that plate; falls back to ``ams_mapping``.
    plate_ams_mappings: dict[str, list[int]] | None = None
    options: PlanOptions | None = None
    cost_center_id: int | None = None
    scheduled_at: AwareDatetime | None = None
    manual_start: bool = False
    require_previous_success: bool = False
    auto_off_after: bool = False
    preheat_override: Literal["on", "off"] | None = None
    preheat_chamber_target: int | None = Field(default=None, ge=0, le=65)
    force: bool = False
    file_settings: bool = False
    base: SliceBase | None = None
    overrides: SliceOverrides | None = None
    name: str | None = Field(default=None, max_length=200)
    # Add the plate entries to this existing batch instead of creating one.
    batch_id: int | None = None

    @model_validator(mode="after")
    def _plates_valid(self) -> QueueEnqueuePlatesIn:
        if any(p < 1 for p in self.plates) or len(set(self.plates)) != len(self.plates):
            raise ValueError("plates must be unique plate numbers >= 1")
        return self


class ReviewIn(BaseModel):
    """``POST /queue/{entry_id}/review`` payload (P7 review/billing plan
    Task 6)."""

    action: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=500)


class ReviewCountOut(BaseModel):
    count: int


class QueueReorderIn(BaseModel):
    """``PATCH /queue/{entry_id}`` payload: move the entry to this 1-based
    position, clamped to ``[1, n]`` by the service layer.
    """

    position: int | None = Field(None, description="New place in the queue, from 1.")
    # Print on this printer instead; releases a ``printer_deleted`` hold.
    printer_id: int | None = Field(None, description="Print on this printer instead.")
    # T4: scheduling fields -- only keys present in the body are applied
    # (an explicit ``null`` clears ``scheduled_at``/``preheat_*``).
    scheduled_at: AwareDatetime | None = Field(None, description="Do not start before this time.")
    manual_start: bool | None = Field(None, description="Wait until someone starts it.")
    require_previous_success: bool | None = Field(
        None, description="Skip it if the previous print on the printer failed."
    )
    auto_off_after: bool | None = Field(None, description="Power the printer off afterwards.")
    preheat_override: Literal["on", "off"] | None = Field(
        None, description="Turn preheating on or off for this entry."
    )
    preheat_chamber_target: int | None = Field(
        default=None, ge=0, le=65, description="Chamber temperature for preheating, degrees C."
    )

    @model_validator(mode="after")
    def _non_empty(self) -> QueueReorderIn:
        if not self.model_fields_set:
            raise ValueError("at least one field required")
        return self


class BatchRefOut(BaseModel):
    id: int
    name: str


class SlicedPlateOut(BaseModel):
    index: int
    prediction_s: int | None = None
    weight_g: float | None = None


class SlicedMetaOut(BaseModel):
    print_time_s: int | None = None
    filament_g: float | None = None
    plate_count: int | None = None
    plates: list[SlicedPlateOut] = []
    file_name: str | None = None


class QueueFilamentOut(BaseModel):
    """One required filament slot of a queue item's sliced plate, with the
    spool mapped onto it (if any)."""

    slot: int
    type: str | None = None
    color: str | None = None
    grams: float | None = None
    tray: int | None = None
    spool_id: int | None = None
    spool_name: str | None = None
    spool_color: str | None = None
    colour_mismatch: bool = False


class QueueEntryOut(BaseModel):
    id: int
    model_id: int
    position: int
    # A member may only trade places between their own entries with the same value;
    # null: not ready to run, so it can't move past anyone.
    swap_group: str | None
    added_at: datetime
    model: ModelSummary
    # Round 8 Task 3: the newest (highest File.id) file on the model's
    # CURRENT revision whose blob is a sliced `.gcode.3mf`, if any -- lets a
    # queue row offer a "Print" action directly rather than sending the user
    # back to the model detail page. Deliberately NOT keyed off
    # `ModelSummary.has_sliced` (that means "metadata extracted", a
    # different condition -- see `library.newest_printable_files`). `None`
    # when the model has no current revision, or none of its current-
    # revision files are a sendable gcode_3mf yet.
    printable_file: FileOut | None = None
    # P6 Task 6: per-file dispatch columns -- see `PrintQueueEntry`'s
    # docstring (`app.models.library`) for the full state machine.
    printer_id: int | None = None
    recipe_id: int | None = None
    recipe_name: str | None = None
    file_id: int | None = None
    sliced_file_id: int | None = None
    plate: int | None = None
    copies: int = 1
    state: QueueState = QueueState.WAITING
    assigned_printer_id: int | None = None
    print_job_id: int | None = None
    attempts: int = 0
    last_error: str | None = None
    # Tail of the slicer CLI output from the last failed slice.
    last_log: str | None = None
    # Time/grams/plates of `sliced_file_id`, once its metadata is extracted.
    sliced_meta: SlicedMetaOut | None = None
    # Display name of the requested ``file_id`` (its `rel_path`'s basename),
    # `None` for a bare entry.
    file_name: str | None = None
    # P7 review/billing plan columns -- see `PrintQueueEntry`'s docstring
    # (`app.models.library`) for the full state machine.
    cost_center_id: int | None = None
    review_state: ReviewState = ReviewState.NONE
    # ``"orcaslicer"`` when printed from the OrcaSlicer sidecar; the slots it uses (1-based,
    # display only: ``[{"slot", "color", "material"}]``, ``[]`` when unknown).
    source: str | None = None
    slots: list[dict] = []
    reviewed_by: int | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = None
    reserved_cost: float | None = None
    hold_reason: str | None = None
    # P8 Task 7: the HA-alert hold currently keeping this entry's TARGET
    # printer off the dispatcher (``app.services.dispatcher.
    # printer_hold_reason``) -- distinct from ``hold_reason`` above, which
    # is the entry's OWN hold (budget, etc). A targeted entry reports its
    # one target's hold; an untargeted entry reports "All printers held"
    # only when every ENABLED printer is currently held, else None.
    printer_hold_reason: str | None = None
    # M6: who queued it, so the review inbox can show a name rather than
    # just a cost/plate. `None` for a legacy entry with no creator on file.
    created_by: CreatedByOut | None = None
    # T4 scheduling.
    scheduled_at: datetime | None = None
    manual_start: bool = False
    require_previous_success: bool = False
    auto_off_after: bool = False
    preheat_override: str | None = None
    preheat_chamber_target: int | None = None
    released_at: datetime | None = None
    # preheating | soaking while the dispatcher stages a preheat.
    stage: str | None = None
    # ``hold_reason`` when ``state == skipped`` (e.g. "previous_failed").
    skipped_reason: str | None = None
    # Why a waiting/ready entry is not being dispatched:
    # scheduled | manual | plate | printer_failed | <hold_reason> | None.
    waiting_reason: str | None = None
    batch_id: int | None = None
    batch: BatchRefOut | None = None
    # ``{base, overrides}`` this entry slices with (None = as-sliced / no re-slice).
    slice_options: dict | None = None
    # What the sliced file actually carries (``source_meta.effective``) plus any
    # ``override_mismatch`` keys.
    effective: dict | None = None
    override_mismatch: list[str] = []
    # Queue-card details (computed on read from the sliced plate + mapping).
    filaments: list[QueueFilamentOut] = []
    colour_mismatch: bool = False
    # Filament (mapped spools' prices) + machine + wear x predicted time,
    # all copies; None until the item has a sliced file.
    estimated_cost: float | None = None

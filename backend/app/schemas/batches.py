"""T4 print batches: a named run of N queue entries."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from app.schemas.queue import PlanOptions
from app.schemas.slice_overrides import SliceBase, SliceOverrides


class _SchedulingIn(BaseModel):
    """Scheduling fields applied to every entry the batch creates."""

    scheduled_at: AwareDatetime | None = None
    manual_start: bool = False
    require_previous_success: bool = False
    auto_off_after: bool = False
    preheat_override: Literal["on", "off"] | None = None
    preheat_chamber_target: int | None = Field(default=None, ge=0, le=65)


def _check_plates(v: dict[str, int] | None) -> dict[str, int] | None:
    if v is None:
        return v
    for k, q in v.items():
        if not k.isdigit() or int(k) < 1:
            raise ValueError("plate_targets keys must be plate numbers >= 1")
        if q < 1:
            raise ValueError("plate_targets quantities must be >= 1")
    return v


class BatchIn(_SchedulingIn):
    name: str = Field(min_length=1, max_length=200)
    model_id: int | None = None
    file_id: int | None = None
    recipe_id: int | None = None
    printer_id: int | None = None
    quantity: int = Field(ge=1, le=500)
    due_date: date | None = None
    notes: str = Field(default="", max_length=2000)
    plate_targets: dict[str, int] = Field(default_factory=dict)
    cost_center_id: int | None = None
    ams_mapping: list[int] | None = None
    options: PlanOptions | None = None
    copies_per_entry: int = Field(1, ge=1, le=50)
    # Per-plate AMS mapping (plate number -> mapping); falls back to ``ams_mapping``.
    plate_ams_mappings: dict[str, list[int]] | None = None
    # Print every plate of one file: a recipe slices the whole project ONCE and
    # each plate entry reuses that sliced file.
    all_plates: bool = False
    # Deprecated alias for ``base="file"``.
    file_settings: bool = False
    base: SliceBase | None = None
    overrides: SliceOverrides | None = None

    _plates = field_validator("plate_targets")(_check_plates)

    @field_validator("plate_ams_mappings")
    @classmethod
    def _check_plate_maps(cls, v: dict[str, list[int]] | None) -> dict[str, list[int]] | None:
        if v is not None and any(not k.isdigit() or int(k) < 1 for k in v):
            raise ValueError("plate_ams_mappings keys must be plate numbers >= 1")
        return v


class BatchDispatchIn(BaseModel):
    # Queue even when the part does not fit the recipe's printer bed.
    force: bool = False


class BatchPatch(BaseModel):
    """Only keys present are applied. Structural fields (``quantity``,
    ``plate_targets``, ``recipe_id``, ``printer_id``) require ``draft``."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    quantity: int | None = Field(default=None, ge=1, le=500)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)
    plate_targets: dict[str, int] | None = None
    recipe_id: int | None = None
    printer_id: int | None = None

    _plates = field_validator("plate_targets")(_check_plates)


class BatchProgress(BaseModel):
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    waiting: int = 0


class BatchOut(BaseModel):
    id: int
    name: str
    model_id: int | None = None
    file_id: int | None = None
    recipe_id: int | None = None
    printer_id: int | None = None
    quantity: int
    status: Literal["draft", "active", "done", "cancelled"]
    due_date: date | None = None
    notes: str = ""
    plate_targets: dict[str, int] = Field(default_factory=dict)
    cost_center_id: int | None = None
    created_by_user_id: int | None = None
    created_at: datetime
    model_name: str | None = None
    file_name: str | None = None
    ams_mapping: list[int] | None = None
    options: PlanOptions | None = None
    copies_per_entry: int = 1
    progress: BatchProgress = Field(default_factory=BatchProgress)

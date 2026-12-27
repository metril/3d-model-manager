"""Schemas for slicer profiles, print recipes, and sidecar health (P6
"slicer, profiles, recipes and dispatch" plan, Task 4). CRUD lives behind
``app.api.profiles``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.models.enums import Fanout, ProfileKind, ProfileSource
from app.schemas.library import NonEmptyStr
from app.schemas.slice_overrides import SliceBase, SliceOverrides


class ProfileIn(BaseModel):
    name: NonEmptyStr
    kind: ProfileKind
    printer_model: str | None = None
    nozzle_mm: float | None = None
    data: dict


class ProfileUpdate(BaseModel):
    """All fields optional; only the ones present in the request body are
    applied (``model_dump(exclude_unset=True)``, mirrors
    ``MaterialUpdate``'s patch semantics)."""

    name: NonEmptyStr | None = None
    printer_model: str | None = None
    nozzle_mm: float | None = None
    data: dict | None = None


class ProfileOut(BaseModel):
    id: int
    name: str
    kind: ProfileKind
    printer_model: str | None = None
    nozzle_mm: float | None = None
    source: ProfileSource
    # System-derived scope metadata (read-only; see slicer_profiles.derive_profile_meta).
    printer_model_key: str | None = None
    compat: list[dict] | None = None
    layer_height_mm: float | None = None
    # Set only by ``GET /profiles?printer_id=``: whether the row is in scope.
    in_scope: bool | None = None
    scope_reason: str | None = None
    # Set with a printer: names that printer's model (+ nozzle) explicitly.
    preferred: bool | None = None
    # ``?dedup=1``: this user copy replaced a stock row of the same name.
    overrides_stock: bool | None = None
    # "orca" / "bambu" for a profile synced from a cloud account, else None.
    cloud_source: str | None = None
    created_by_user_id: int | None = None
    can_edit: bool = False
    created_by_username: str | None = None
    created_at: datetime
    updated_at: datetime
    # Omitted from list responses unless ``?full=1``; always present on
    # ``GET /profiles/{id}``.
    data: dict | None = None
    # From the newest history entry: who changed it, and whether over MCP.
    changed_by: str | None = None
    changed_by_ai: bool = False


class ProfileListOut(BaseModel):
    items: list[ProfileOut]
    # Rows matching ``kind``/``q`` before scope filtering ("N of M").
    total: int
    # "override" | "live" | "last_seen" | "assumed"; None without a printer/nozzle.
    nozzle_source: str | None = None
    # The nozzle the scope was resolved with (None when unscoped).
    nozzle_mm: float | None = None


class SettingOut(BaseModel):
    value: Any
    parent_value: Any = None
    inherited: bool
    changed: bool
    tab: str
    group: str


class SectionCount(BaseModel):
    tab: str
    group: str
    total: int
    changed: int


class SectionMap(BaseModel):
    tab: str
    group: str
    keys: list[str]


class ProfileParentOut(BaseModel):
    id: int
    name: str


class ProfileSettingsOut(BaseModel):
    id: int
    name: str
    kind: ProfileKind
    source: ProfileSource
    read_only: bool
    can_edit: bool = False
    created_by_username: str | None = None
    inherits: str | None = None
    parent: ProfileParentOut | None = None
    changed_count: int
    section_counts: list[SectionCount]
    sections: list[SectionMap]
    settings: dict[str, SettingOut]
    # From the newest history entry: who changed it, and whether over MCP.
    changed_by: str | None = None
    changed_by_ai: bool = False


class ProfileSettingsPatch(BaseModel):
    set: dict[str, Any] = {}
    reset: list[str] = []


class ProfileSaveAsIn(ProfileSettingsPatch):
    name: NonEmptyStr


class CompareRow(BaseModel):
    key: str
    tab: str
    group: str
    values: dict[int, Any]
    all_equal: bool


class ProfileCompareOut(BaseModel):
    kind: ProfileKind
    profiles: list[ProfileParentOut]
    rows: list[CompareRow]


class ProfileImportOut(BaseModel):
    created: int
    updated: int
    skipped: int = 0
    # Names left alone because they are someone else's (counted in ``skipped``).
    not_owner: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)


class RecipeIn(BaseModel):
    name: NonEmptyStr
    printer_profile_id: int
    process_profile_id: int
    filament_profile_ids: list[int | None] = []
    bed_type: NonEmptyStr
    options: dict = {}
    target_printer_id: int | None = None
    target_printer_model: str | None = None
    fanout: Fanout = Fanout.SINGLE
    n: int | None = None


class RecipeFromSettingsIn(BaseModel):
    """``POST /files/{id}/recipe-from-settings``: a recipe cut from a 3MF's own
    settings, optionally with explicit overrides baked in."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    overrides: SliceOverrides | None = None
    printer_id: int | None = None


class RecipeUpdate(BaseModel):
    name: NonEmptyStr | None = None
    printer_profile_id: int | None = None
    process_profile_id: int | None = None
    filament_profile_ids: list[int | None] | None = None
    bed_type: NonEmptyStr | None = None
    options: dict | None = None
    target_printer_id: int | None = None
    target_printer_model: str | None = None
    fanout: Fanout | None = None
    n: int | None = None


class RecipeOut(BaseModel):
    id: int
    name: str
    printer_profile_id: int
    process_profile_id: int
    filament_profile_ids: list[int | None]
    bed_type: str
    options: dict
    target_printer_id: int | None = None
    target_printer_model: str | None = None
    fanout: Fanout
    n: int | None = None
    created_by_user_id: int | None = None
    can_edit: bool = False
    created_by_username: str | None = None
    created_at: datetime
    # The process profile the recipe slices with (it replaces the model
    # file's own process settings) and its layer height.
    process_profile_name: str | None = None
    process_layer_height_mm: float | None = None
    # The recipe's printer profile (vs the machine a 3MF was made for).
    printer_profile_name: str | None = None
    printer_nozzle_mm: float | None = None
    # Set only when listed with ``?printer_id=``; ``None`` otherwise.
    compatible: bool | None = None
    incompatible_reason: str | None = None
    # From the newest history entry: who changed it, and whether over MCP.
    changed_by: str | None = None
    changed_by_ai: bool = False


class SlicerHealthOut(BaseModel):
    busy: bool | None = None
    running: int | None = None
    max_concurrency: int | None = None
    job_timeout_s: float | None = None
    mem_limit: int | None = None
    slicer_name: str | None = None
    slicer_version: str | None = None
    configured: bool
    ok: bool
    version: str | None = None
    error: str | None = None


class SliceJobIn(BaseModel):
    recipe_id: int | None = Field(None, description="Recipe to slice with.")
    plate: int | None = Field(None, ge=1, description="Plate number.")
    # Slice even when the part doesn't fit the recipe's printer bed.
    force: bool = Field(False, description="Slice even if the part does not fit the bed.")
    # Deprecated alias for ``base="file"``.
    file_settings: bool = Field(False, description='Deprecated alias for base="file".')
    base: SliceBase | None = Field(
        None, description="Slice from the file's own settings or the recipe."
    )
    overrides: SliceOverrides | None = Field(None, description="Settings to change for this slice.")
    # The printer the slice targets (resolves the printer profile for a
    # recipe-less file-settings slice).
    printer_id: int | None = Field(None, description="Printer the slice is for.")


class SliceJobOut(BaseModel):
    id: uuid.UUID
    file_id: int
    model_id: int | None = None
    model_slug: str | None = None
    file_name: str | None = None
    recipe_id: int | None = None
    pipeline_id: int | None = None
    plate: int | None = None
    state: Literal["queued", "running", "done", "failed", "cancelled"]
    error: str | None = None
    log_tail: str | None = None
    sliced_file_id: int | None = None
    # {print_time_s, filament_g, filament_m, filament_types, layer_height,
    # nozzle, printer_model, plate_count, plates: [{index, prediction_s,
    # weight_g}]} -- set once `done`.
    meta: dict | None = None
    created_at: datetime
    updated_at: datetime


class HistoryChange(BaseModel):
    key: str
    before: Any = None
    after: Any = None


class CopiedFromOut(BaseModel):
    """Where a copy the AI made came from, and what came with it unchecked."""

    name: str
    owner: str | None = None
    system: bool = False
    outside_limits: list[str] = []
    gcode: list[str] = []
    no_limit: list[str] = []
    no_limit_more: int = 0
    no_preset: bool = False


class HistoryEntryOut(BaseModel):
    """One edit of a profile or recipe; restoring ``version`` undoes it and
    every later one."""

    version: int
    at: datetime
    by: str | None = None
    by_ai: bool = False
    via_label: str | None = None
    created: bool = False  # the row was made by this; nothing to restore
    gap: bool = False  # versions after it were removed, so nobody is named
    copied_from: CopiedFromOut | None = None
    changes: list[HistoryChange] = []

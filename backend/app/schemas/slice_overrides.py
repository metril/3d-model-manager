"""Explicit, per-setting overrides on top of a slice's base (the 3MF's own
settings or a recipe), shared by the queue, batch and slice-job payloads."""

from __future__ import annotations

from typing import Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

SliceBase = Literal["file", "recipe"]

# Process keys an override may set (name -> project_settings.config key).
PROCESS_KEYS = (
    "layer_height",
    "sparse_infill_density",
    "sparse_infill_pattern",
    "wall_loops",
    "top_shell_layers",
    "bottom_shell_layers",
    "enable_support",
    "support_type",
    "brim_type",
)

BASE_KEY = "base"
OVERRIDES_KEY = "overrides"


class SliceOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layer_height: float | None = Field(None, ge=0.04, le=0.6)
    sparse_infill_density: str | None = Field(None, pattern=r"^\d{1,3}%$")
    sparse_infill_pattern: str | None = Field(None, min_length=1, max_length=64)
    wall_loops: int | None = Field(None, ge=0, le=20)
    top_shell_layers: int | None = Field(None, ge=0, le=50)
    bottom_shell_layers: int | None = Field(None, ge=0, le=50)
    enable_support: bool | None = None
    support_type: str | None = Field(None, min_length=1, max_length=64)
    brim_type: str | None = Field(None, min_length=1, max_length=64)
    # file filament slot (0-based) -> slicer filament profile id
    filament_profile_ids: dict[int, int] | None = None

    @field_validator("sparse_infill_density")
    @classmethod
    def _density(cls, v: str | None) -> str | None:
        if v is not None and int(v[:-1]) > 100:
            raise ValueError("sparse_infill_density must be 0%-100%")
        return v

    @field_validator("filament_profile_ids")
    @classmethod
    def _slots(cls, v: dict[int, int] | None) -> dict[int, int] | None:
        if v is not None and any(k < 0 or k > 63 for k in v):
            raise ValueError("filament slots are 0-based and below 64")
        return v

    def explicit(self) -> dict:
        """Only the fields the caller set (JSON-safe: slot keys become strings)."""
        out = self.model_dump(mode="json", exclude_none=True)
        if not out.get("filament_profile_ids"):
            out.pop("filament_profile_ids", None)
        return out


def _cfg_value(key: str, value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if key == "layer_height":
        return f"{float(value):g}"
    return str(value)


def process_patch(overrides: dict | None) -> dict[str, str]:
    """``{project_settings key: value}`` for the process overrides (the slicer's
    config stores every scalar as a string)."""
    return {
        k: _cfg_value(k, overrides[k]) for k in PROCESS_KEYS if (overrides or {}).get(k) is not None
    }


def filament_overrides(overrides: dict | None) -> dict[int, int]:
    return {
        int(k): int(v) for k, v in ((overrides or {}).get("filament_profile_ids") or {}).items()
    }


def resolve_base(base: str | None, recipe_id: int | None, file_settings: bool) -> SliceBase | None:
    """The effective base, or ``None`` when the payload names no slice at all
    (a bare as-sliced queue entry). ``file_settings`` is the deprecated alias
    for ``base="file"`` and wins over a bare ``recipe_id``."""
    if base is not None:
        return base  # type: ignore[return-value]
    if file_settings:
        return "file"
    if recipe_id is not None:
        return "recipe"
    return None


def require_base(base: str | None, recipe_id: int | None, file_settings: bool) -> SliceBase:
    resolved = resolve_base(base, recipe_id, file_settings)
    if resolved is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "base or recipe_id required to slice"
        )
    if resolved == "recipe" and recipe_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "base=recipe needs recipe_id")
    return resolved


def slice_options_for(
    base: SliceBase | None, overrides: SliceOverrides | dict | None, existing: dict | None = None
) -> dict | None:
    """Fold base + overrides into a ``slice_options`` / job-options dict."""
    out = dict(existing or {})
    if base is None:
        return out or None
    ov = overrides.explicit() if isinstance(overrides, SliceOverrides) else (overrides or {})
    if base == "recipe" and not ov:
        return out or None  # a plain recipe slice stores nothing extra
    out[BASE_KEY] = base
    if base == "file":
        out["file_settings"] = True
    if ov:
        out[OVERRIDES_KEY] = ov
    return out

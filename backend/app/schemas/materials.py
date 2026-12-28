"""Materials: a user-defined filament/resin catalog (R13c) -- distinct from
``prints.filament`` (a free-text per-print snapshot). CRUD lives behind
``app.api.materials``; the nested shape a ``PrintOut`` embeds is
``app.schemas.prints.PrintMaterialOut`` instead (no ``print_count`` there).
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.schemas.library import NonEmptyStr

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _validate_color(value: str | None) -> str | None:
    if value is not None and not _HEX_COLOR_RE.match(value):
        raise ValueError("color must be a hex string like #RRGGBB")
    return value


_Name = Annotated[NonEmptyStr, StringConstraints(max_length=128)]


class MaterialCreate(BaseModel):
    name: _Name = Field(description="Material name, unique in any letter case.")
    kind: str | None = Field(default=None, max_length=64, description="Such as PLA or PETG.")
    color: str | None = Field(default=None, description="Color as #RRGGBB.")
    vendor: str | None = Field(default=None, max_length=128, description="Maker or seller.")
    notes: str | None = Field(default=None, max_length=4000, description="Free text.")

    @field_validator("color")
    @classmethod
    def _check_color(cls, value: str | None) -> str | None:
        return _validate_color(value)


class MaterialUpdate(BaseModel):
    """All fields optional; only the ones present in the request body are
    applied (``model_dump(exclude_unset=True)`` in ``app.api.materials``,
    mirrors ``CategoryUpdate``/``ModelPatch``'s patch semantics).
    """

    name: _Name | None = None
    kind: str | None = Field(default=None, max_length=64)
    color: str | None = None
    vendor: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("color")
    @classmethod
    def _check_color(cls, value: str | None) -> str | None:
        return _validate_color(value)


class MaterialOut(BaseModel):
    id: int
    name: str
    kind: str | None = None
    color: str | None = None
    vendor: str | None = None
    notes: str | None = None
    # Number of prints currently referencing this material -- computed by
    # `app.services.materials` (one `GROUP BY`/`COUNT` for the whole list,
    # never per-material).
    print_count: int = 0
    # Shared list: only admins change or delete.
    can_edit: bool = False
    created_by_username: str | None = None

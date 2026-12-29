"""Shapes of assemblies and design sources (session API, library API, MCP).

Everything a client sends is strict: unknown fields, coerced types, non-finite
numbers, NULs and lone surrogates are refused. Rules that relate items to each
other (ids, groups, references) are in the services.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal, get_args
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

# Information only: nothing is ever scaled by it.
Units = Literal["mm", "cm", "m", "um", "in", "ft", "yd"]
UNITS: tuple[str, ...] = get_args(Units)

MAX_BODY = 1024 * 1024
MAX_PLACEMENTS = 2000
MAX_GROUP_DEPTH = 8
_MAX_LENGTH = 100_000
_MAX_INT = 2**63


def _clean(value: str) -> str:
    if "\x00" in value or any("\ud800" <= c <= "\udfff" for c in value):
        raise ValueError("NUL and surrogate characters are not allowed")
    return value


def _text(max_length: int, min_length: int = 0, *, strip: bool = False) -> Any:
    return Annotated[
        str,
        StringConstraints(strip_whitespace=strip, min_length=min_length, max_length=max_length),
        AfterValidator(_clean),
    ]


ItemId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
ItemName = _text(200, 1, strip=True)
FilePath = _text(1024, 1)
PartKey = _text(500, 1)
# Either case is accepted; stored lower case.
Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$"), AfterValidator(str.lower)]
Coord = Annotated[float, Field(ge=-_MAX_LENGTH, le=_MAX_LENGTH, allow_inf_nan=False)]
Vector = Annotated[list[Coord], Field(min_length=3, max_length=3)]
Quaternion = Annotated[list[Coord], Field(min_length=4, max_length=4)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Ref(_In):
    path: FilePath = Field(description="File path in the version, as get_version lists it")
    part: PartKey | None = Field(None, description="Part key from get_parts; null: the whole file")


class Placement(_In):
    position: Vector = Field([0.0, 0.0, 0.0], description="[x,y,z] offset in mm, Z up")
    rotation: Quaternion = Field(
        [0.0, 0.0, 0.0, 1.0],
        description="Unit quaternion [x,y,z,w], applied before the offset",
    )

    @field_validator("rotation")
    @classmethod
    def _unit(cls, value: list[float]) -> list[float]:
        norm = math.hypot(*value)
        if abs(norm - 1.0) > 1e-3:
            raise ValueError("quaternion norm must be 1")
        return [v / norm for v in value]


class Group(_In):
    id: ItemId = Field(description="Your own id: a-z, 0-9, _ and -, unique among groups")
    name: ItemName = Field(description="Name to show")
    parent: ItemId | None = Field(None, description="id of the group it is in; 8 deep at most")


class Component(_In):
    id: ItemId = Field(
        description="Your own id: a-z, 0-9, _ and -, unique among components; keep it"
    )
    name: ItemName = Field(description="Name to show")
    group: ItemId | None = Field(None, description="id of an entry in groups")
    ref: Ref = Field(description="The file or part it shows")
    color: Color | None = Field(None, description='Colour to show it in, "#rrggbb"; null: its own')
    placements: list[Placement] = Field(
        default_factory=lambda: [Placement()],
        min_length=1,
        max_length=200,
        description="One per copy of the part; 2000 in all",
    )


class Move(_In):
    component: ItemId = Field(description="id of a component; once per view")
    direction: Vector = Field(description="[x,y,z] way it moves, Z up; any length but zero")
    distance: Annotated[float, Field(ge=0, le=_MAX_LENGTH, allow_inf_nan=False)] = Field(
        description="mm moved when fully exploded"
    )
    step: Annotated[int, Field(ge=1, le=999)] | None = Field(
        None,
        description="Order when stepping through, low first; parts of later steps are hidden "
        "until their turn",
    )

    @field_validator("direction")
    @classmethod
    def _normalise(cls, value: list[float]) -> list[float]:
        norm = math.hypot(*value)
        if norm < 1e-9:
            raise ValueError("direction must not be zero")
        return [v / norm for v in value]


class View(_In):
    id: ItemId = Field(description="Your own id, unique among views")
    name: ItemName = Field(description="Name to show, unique among views")
    moves: list[Move] = Field(
        default_factory=list, max_length=500, description="What moves; the rest stays"
    )


class AssemblyIn(_In):
    field_docs: ClassVar[dict[str, str]] = {
        "groups": "Named groups of components, to show or hide together.",
        "components": "Parts and where they sit. At most 500.",
        "views": "Exploded views. At most 20.",
        "accept_changed": "Accept referenced files that changed, clearing their changed "
        "status. Only after checking those parts.",
    }
    groups: list[Group] = Field(default_factory=list, max_length=200)
    components: list[Component] = Field(default_factory=list, max_length=500)
    views: list[View] = Field(default_factory=list, max_length=20)
    accept_changed: bool = False


class AssemblyColorsIn(_In):
    colors: dict[ItemId, Color | None] = Field(
        min_length=1,
        max_length=500,
        description='Component id to "#rrggbb", or null for its own colour. Others stay.',
    )


class ComponentOut(BaseModel):
    id: str
    name: str
    group: str | None
    ref: Ref
    color: str | None = None
    placements: list[Placement]
    status: Literal["ok", "changed", "missing", "pending"]
    file_id: int | None = None
    blob_hash: str | None = None
    format: str | None = None
    node: str | None = None
    bbox: list[list[float]] | None = None


class AssemblyOut(BaseModel):
    version: int
    revision_id: int
    groups: list[Group]
    components: list[ComponentOut]
    views: list[View]


def _check_url(value: str) -> str:
    """https, a host and no credentials. The server never fetches it."""
    if any(c <= " " or c == "\x7f" or c == "\\" for c in value):
        raise ValueError("url must not contain spaces, control characters or backslashes")
    try:
        url = urlsplit(value)
        _ = url.port
    except ValueError:
        raise ValueError("url is not valid") from None
    if url.scheme != "https" or not url.hostname:
        raise ValueError("url must be an https:// address")
    if "@" in url.netloc:
        raise ValueError("url must not contain credentials")
    return value


def _check_values(value: dict[str, Any]) -> dict[str, Any]:
    if len(value) > 200:
        raise ValueError("at most 200 entries")
    for key, item in value.items():
        _clean(key)
        if not 1 <= len(key) <= 64:
            raise ValueError("keys must be 1-64 characters")
        if isinstance(item, str):
            _clean(item)
            if len(item) > 2000:
                raise ValueError("text values must be at most 2000 characters")
        elif isinstance(item, int):
            if abs(item) >= _MAX_INT:
                raise ValueError("number out of range")
        elif not isinstance(item, float) or not math.isfinite(item):
            raise ValueError("values must be text, finite numbers or booleans")
    return value


Values = Annotated[dict[str, Any], AfterValidator(_check_values)]


class DesignSourceIn(_In):
    """The whole record; a field left out is cleared. ``{"marked": false}``
    unmarks the file."""

    field_docs: ClassVar[dict[str, str]] = {
        "marked": "false unmarks the file; send nothing else then.",
        "tool": "CAD tool, such as OpenSCAD.",
        "tool_version": "Version of the tool.",
        "design_name": "Name of the design.",
        "units": "Units, for information only.",
        "url": "https address of the design. Never fetched.",
        "notes": "Free text.",
        "parameters": "Design parameters, name to text, number or boolean. At most 200.",
        "extra": "Other values, name to text, number or boolean. At most 200.",
        "links": "Files of this version that the design produced.",
    }
    marked: bool = True
    tool: _text(100, strip=True) | None = None
    tool_version: _text(50, strip=True) | None = None
    design_name: _text(200, strip=True) | None = None
    units: Units | None = None
    url: Annotated[_text(2000), AfterValidator(_check_url)] | None = None
    notes: _text(10000) | None = None
    parameters: Values = Field(default_factory=dict)
    extra: Values = Field(default_factory=dict)
    links: list[Ref] = Field(default_factory=list, max_length=500)


class DesignSourceOut(BaseModel):
    """``marked: false`` (after unmarking) carries no other details."""

    marked: bool
    file_id: int
    path: str
    version: int | None = None
    label: str | None = None
    tool: str | None = None
    tool_version: str | None = None
    design_name: str | None = None
    units: str | None = None
    url: str | None = None
    notes: str = ""
    parameters: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    links: list[Ref] = []
    updated_at: datetime | None = None


class PartOut(BaseModel):
    key: str
    name: str
    path: list[str]
    bbox: list[list[float]]
    triangles: int
    transform: list[float]
    color: str


class FilePartsOut(BaseModel):
    status: Literal["pending", "ok", "single", "too_large", "failed", "none"]
    error: str | None
    parts: list[PartOut]


class AssemblyHole(BaseModel):
    """A round hole of a placed part, in assembly coordinates."""

    component: str
    placement: int
    at: list[float] = Field(description="Centre of the mouth, mm")
    axis: list[float] = Field(description="Out of the mouth")
    d: float = Field(description="Diameter, mm")
    depth: float
    through: bool = Field(description="Open at both ends; listed from each")
    countersunk: bool | None = None


class AssemblyHolesOut(BaseModel):
    holes: list[AssemblyHole]
    pending: list[str] = Field(description="Components still being searched: ask again")
    failed: list[str] = Field(description="Components that cannot be searched")
    incomplete: list[str] = Field(
        default_factory=list,
        description="Components whose search stopped early: they may have more holes than listed",
    )
    next_cursor: str | None = None

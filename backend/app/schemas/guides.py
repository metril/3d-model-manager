"""Shapes of assembly guides (session API, library API, MCP). Strict like
``schemas.assemblies``; rules that relate items are in ``services.guides``."""

from __future__ import annotations

import math
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator

from app.schemas.assemblies import (
    MAX_PLACEMENTS,
    FilePath,
    ItemId,
    ItemName,
    Ref,
    Vector,
    _check_url,
    _In,
    _text,
)
from app.schemas.hardware import HardwareOut


class GuideNote(_In):
    id: ItemId
    title: ItemName
    text: _text(10000) = ""


class GuidePart(_In):
    id: ItemId
    name: ItemName
    ref: Ref
    quantity: Annotated[int, Field(ge=1, le=10000)]
    material: _text(100) | None = None
    color: _text(100) | None = None
    print_notes: _text(2000) | None = None


class GuideItem(_In):
    id: ItemId
    hardware_id: Annotated[int, Field(ge=1, lt=2**63)] | None = None
    name: ItemName | None = None
    details: _text(500) | None = None
    quantity: Annotated[float, Field(gt=0, le=100000, allow_inf_nan=False)]
    unit: _text(20) | None = None
    unit_cost: Annotated[float, Field(ge=0, le=1e6, allow_inf_nan=False)] | None = None
    url: Annotated[_text(2000), AfterValidator(_check_url)] | None = None
    notes: _text(2000) | None = None

    @model_validator(mode="after")
    def _named(self) -> GuideItem:
        if self.hardware_id is None and self.name is None:
            raise ValueError("needs hardware_id or name")
        return self


class GuideTool(_In):
    id: ItemId
    name: ItemName
    used_for: _text(500) | None = None


class GuidePhoto(_In):
    path: FilePath
    caption: _text(500) | None = None


class GuideHardwareUse(_In):
    item: ItemId
    quantity: Annotated[float, Field(gt=0, le=100000, allow_inf_nan=False)]
    where: _text(500) | None = None


class GuidePartUse(_In):
    part: ItemId
    quantity: Annotated[int, Field(ge=1, le=10000)]


Placements = Annotated[
    list[Annotated[int, Field(ge=0, lt=MAX_PLACEMENTS)]],
    Field(min_length=1, max_length=MAX_PLACEMENTS),
]


class GuideAdd(_In):
    component: ItemId
    placements: Placements | None = None


class GuideMove(_In):
    component: ItemId
    placements: Placements | None = None
    path: list[Vector] = Field(min_length=2, max_length=10)


def _direction(value: list[float]) -> list[float]:
    norm = math.hypot(*value)
    if norm < 1e-9:
        raise ValueError("direction must not be zero")
    return [v / norm for v in value]


class GuideCamera(_In):
    direction: Vector
    up: Vector | None = None
    target: Vector | None = None
    distance: Annotated[float, Field(gt=0, le=1e7, allow_inf_nan=False)] | None = None

    @field_validator("direction", "up")
    @classmethod
    def _normalise(cls, value: list[float] | None) -> list[float] | None:
        return None if value is None else _direction(value)


class GuideAction(_In):
    id: ItemId
    text: _text(5000, 1)
    adds: list[GuideAdd] = Field(default_factory=list, max_length=100)
    moves: list[GuideMove] = Field(default_factory=list, max_length=100)
    camera: GuideCamera | None = None


class GuideStep(_In):
    id: ItemId
    title: ItemName
    text: _text(10000) | None = None
    minutes: Annotated[int, Field(ge=0, le=10000)] | None = None
    difficulty: Literal["easy", "medium", "hard"] | None = None
    warnings: list[_text(1000, 1)] = Field(default_factory=list, max_length=20)
    photos: list[GuidePhoto] = Field(default_factory=list, max_length=20)
    hardware: list[GuideHardwareUse] = Field(default_factory=list, max_length=100)
    parts: list[GuidePartUse] = Field(default_factory=list, max_length=100)
    actions: list[GuideAction] = Field(default_factory=list, max_length=50)


class GuideSection(_In):
    id: ItemId
    title: ItemName
    steps: list[GuideStep] = Field(default_factory=list, max_length=300)


class GuideIn(_In):
    field_docs: ClassVar[dict[str, str]] = {
        "notes": "Introductory texts, in Markdown.",
        "parts": "Printed parts, each pointing at a file or part.",
        "items": "Bought parts: a catalogue entry (hardware_id) or a custom name.",
        "tools": "Tools needed.",
        "sections": "Sections of numbered steps.",
        "accept_changed": "Accept referenced files that changed.",
    }
    notes: list[GuideNote] = Field(default_factory=list, max_length=30)
    parts: list[GuidePart] = Field(default_factory=list, max_length=500)
    items: list[GuideItem] = Field(default_factory=list, max_length=500)
    tools: list[GuideTool] = Field(default_factory=list, max_length=100)
    sections: list[GuideSection] = Field(default_factory=list, max_length=50)
    accept_changed: bool = False


class GuidePartOut(GuidePart):
    status: Literal["ok", "changed", "missing", "pending"]
    file_id: int | None = None


class GuideItemOut(GuideItem):
    hardware: HardwareOut | None = None


class WarningWhere(BaseModel):
    section: str | None = None
    step: str | None = None
    action: str | None = None
    part: str | None = None
    item: str | None = None


class GuideWarning(BaseModel):
    code: Literal[
        "part_unused",
        "part_count",
        "item_unused",
        "item_count",
        "file_missing",
        "file_changed",
        "photo_missing",
        "component_missing",
        "component_unused",
        "more",
    ]
    message: str
    where: WarningWhere


class GuideOut(BaseModel):
    version: int
    revision_id: int
    notes: list[GuideNote]
    parts: list[GuidePartOut]
    items: list[GuideItemOut]
    tools: list[GuideTool]
    sections: list[GuideSection]
    warnings: list[GuideWarning]
    can_edit: bool


TickKind = Literal["step", "part", "item", "tool"]


class GuideTickIn(_In):
    kind: TickKind
    id: ItemId
    done: bool


class GuideProgressOut(BaseModel):
    """The ids the caller has ticked off."""

    step: list[str] = Field(default_factory=list)
    part: list[str] = Field(default_factory=list)
    item: list[str] = Field(default_factory=list)
    tool: list[str] = Field(default_factory=list)

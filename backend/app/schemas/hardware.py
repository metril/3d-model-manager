"""Shapes of the hardware catalogue. A client sends a ``spec``; ``key`` and
``name`` are built from it by ``services.hardware``."""

from __future__ import annotations

import re
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, Field, model_validator

from app.schemas.assemblies import _In, _text

Category = Literal["screw", "nut", "washer", "insert", "standoff", "magnet", "bearing"]
MAX_BATCH = 100

_THREAD = re.compile(
    r"(M\d{1,3}(\.\d{1,2})?(x\d(\.\d{1,3})?)?|ST\d(\.\d{1,2})?|(#\d{1,2}|\d{1,2}(/\d{1,2})?)-\d{1,3})"
)


def _thread(value: str) -> str:
    out = re.sub(r"\s+", "", value).replace("×", "x").lower()
    out = re.sub(r"^(m|st)", lambda m: m[1].upper(), out)
    out = re.sub(r"(\.\d*?)0+(?=x|$)", r"\1", out).replace(".x", "x").rstrip(".")
    if not _THREAD.fullmatch(out):
        raise ValueError("thread must be like M3, M3x0.35, ST2.2, #4-40 or 1/4-20")
    return out


Thread = Annotated[_text(30, 1), AfterValidator(_thread)]
Mm = Annotated[float, Field(gt=0, le=10_000, allow_inf_nan=False)]
Word = _text(40, 1, strip=True)


class _Spec(_In):
    material: Word | None = None
    finish: Word | None = None


class ScrewSpec(_Spec):
    category: Literal["screw"]
    head: Literal["socket", "button", "countersunk", "pan", "hex", "set"]
    thread: Thread
    length: Mm
    self_tapping: bool = False
    drive: Literal["hex", "torx", "phillips", "slotted", "pozidriv"] | None = None


class NutSpec(_Spec):
    category: Literal["nut"]
    style: Literal["hex", "lock", "square", "square_thin", "flange", "t_slot"]
    thread: Thread


class WasherSpec(_Spec):
    category: Literal["washer"]
    style: Literal["flat", "large", "spring"]
    thread: Thread


class InsertSpec(_Spec):
    category: Literal["insert"]
    thread: Thread
    length: Mm
    outside_diameter: Mm


class StandoffSpec(_Spec):
    category: Literal["standoff"]
    ends: Literal["male_female", "female_female"]
    thread: Thread
    length: Mm


class MagnetSpec(_Spec):
    category: Literal["magnet"]
    shape: Literal["disc", "block"]
    thickness: Mm
    diameter: Mm | None = None
    length: Mm | None = None
    width: Mm | None = None
    grade: Word | None = None

    @model_validator(mode="after")
    def _sizes(self) -> MagnetSpec:
        sizes = (self.diameter is not None, self.length is not None, self.width is not None)
        if sizes != ((True, False, False) if self.shape == "disc" else (False, True, True)):
            raise ValueError("a disc needs diameter; a block needs length and width")
        return self


class BearingSpec(_Spec):
    category: Literal["bearing"]
    code: Annotated[
        _text(20, 1), AfterValidator(lambda v: re.sub(r"\s+", "", v).upper()), Field(min_length=1)
    ]
    bore: Mm
    outside_diameter: Mm
    width: Mm


Spec = Annotated[
    ScrewSpec | NutSpec | WasherSpec | InsertSpec | StandoffSpec | MagnetSpec | BearingSpec,
    Field(discriminator="category"),
]

Brand = _text(128, strip=True)
PartNumber = _text(100, strip=True)
Notes = _text(2000)


class HardwareEntryIn(_In):
    spec: Spec
    brand: Brand | None = None
    part_number: PartNumber | None = None
    hole_mm: Mm | None = None
    notes: Notes | None = None


class HardwareAddIn(_In):
    field_docs: ClassVar[dict[str, str]] = {
        "items": "Up to 100 entries: a spec, and optionally brand, part_number, hole_mm, notes.",
    }
    items: list[HardwareEntryIn] = Field(min_length=1, max_length=MAX_BATCH)


class HardwareBatch(_In):
    """``HardwareAddIn`` with the entries unchecked: each is judged alone."""

    items: list[Any] = Field(min_length=1, max_length=MAX_BATCH)


class HardwarePatchIn(_In):
    """Only the fields sent change."""

    spec: Spec | None = None
    brand: Brand | None = None
    part_number: PartNumber | None = None
    hole_mm: Mm | None = None
    notes: Notes | None = None


class HardwareOut(BaseModel):
    id: int
    category: Category
    spec: dict[str, Any]
    name: str
    standard: str | None
    brand: str | None
    part_number: str | None
    hole_mm: float | None
    notes: str | None
    added_by_ai: bool
    builtin: bool


class HardwarePage(BaseModel):
    items: list[HardwareOut]
    total: int


class HardwareResult(BaseModel):
    index: int
    status: Literal["added", "exists", "invalid"]
    item: HardwareOut | None = None
    error: str | None = None


class HardwareAddOut(BaseModel):
    results: list[HardwareResult]

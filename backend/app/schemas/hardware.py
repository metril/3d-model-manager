"""Shapes of the hardware catalogue. A client sends a ``spec``; ``key`` and
``name`` are built from it by ``services.hardware``."""

from __future__ import annotations

import re
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, Field, model_validator

from app.schemas.assemblies import _check_url, _In, _text

Category = Literal["screw", "nut", "washer", "insert", "standoff", "magnet", "bearing"]
MAX_BATCH = 100

_THREAD = re.compile(
    r"(M[0-9]{1,3}(\.[0-9]{1,2})?(x[0-9](\.[0-9]{1,3})?)?|ST[0-9](\.[0-9]{1,2})?"
    r"|(#[0-9]{1,2}|[0-9]{1,2}(/[0-9]{1,2})?)-[0-9]{1,3})"
)
COARSE_PITCH = {"M2": 0.4, "M2.5": 0.45, "M3": 0.5, "M4": 0.7, "M5": 0.8}
COARSE_PITCH |= {"M6": 1, "M8": 1.25, "M10": 1.5, "M12": 1.75}
# A seal or shield written onto the number: 6002RS is 6002-RS, 6082RS is 608-2RS.
_ATTACHED = re.compile(r"([A-Z]*(?:6[0-9]0[0-9]|[0-9]{3}))(2RS|2Z|ZZ|RS|Z)")


def thread_form(value: str) -> str:
    """One spelling of a thread; text that is not one comes back unchecked."""
    out = re.sub(r"\s+", "", value).replace("×", "x").lower()
    out = re.sub(r"^(m|st)", lambda m: m[1].upper(), out)
    out = re.sub(r"(?<![0-9.])0+(?=[1-9])", "", out)
    out = re.sub(r"(\.[0-9]*?)0+(?=x|$)", r"\1", out).replace(".x", "x").rstrip(".")
    if re.fullmatch(r"[0-9]{1,2}-[0-9]{1,3}", out):
        out = f"#{out}"
    size, _, pitch = out.partition("x")
    coarse = COARSE_PITCH.get(size)
    if coarse and re.fullmatch(r"[0-9](\.[0-9]+)?", pitch) and float(pitch) == coarse:
        return size
    return out


def _thread(value: str) -> str:
    out = thread_form(value)
    if not _THREAD.fullmatch(out):
        raise ValueError("thread must be like M3, M3x0.35, ST2.2, #4-40 or 1/4-20")
    return out


def _bearing_code(value: str) -> str:
    """``608 2rs`` and ``608-2RS`` are ``608-2RS``; ``MR 105`` is ``MR105``."""
    out = "-".join(w for w in re.split(r"[\s_-]+", value.upper()) if w)
    out = re.sub(r"^([A-Z]+)-(?=[0-9])", r"\1", out)
    if match := _ATTACHED.fullmatch(out):
        out = f"{match[1]}-{match[2]}"
    return out


Thread = Annotated[
    _text(30, 1), AfterValidator(_thread), Field(description="M3, M3x0.35, ST2.2 or #4-40")
]
Mm = Annotated[float, Field(ge=0.01, le=10_000, allow_inf_nan=False)]
Word = _text(40, 1, strip=True)


class _Spec(_In):
    material: Word | None = Field(None, description="Such as steel A2 or brass")
    finish: Word | None = Field(None, description="Such as black oxide")


class ScrewSpec(_Spec):
    category: Literal["screw"]
    head: Literal["socket", "button", "countersunk", "pan", "hex", "set"] = Field(
        description="set: a grub screw"
    )
    thread: Thread
    length: Mm = Field(description="mm")
    self_tapping: bool = Field(False, description="Cuts its own thread")
    drive: Literal["hex", "torx", "phillips", "slotted", "pozidriv"] | None = Field(
        None, description="Tool that turns it"
    )


class NutSpec(_Spec):
    category: Literal["nut"]
    style: Literal["hex", "lock", "square", "square_thin", "flange", "t_slot"] = Field(
        description="lock: with a nylon ring"
    )
    thread: Thread


class WasherSpec(_Spec):
    category: Literal["washer"]
    style: Literal["flat", "large", "spring"] = Field(description="large: wide outside")
    thread: Thread


class InsertSpec(_Spec):
    category: Literal["insert"]
    thread: Thread
    length: Mm = Field(description="mm")
    outside_diameter: Mm = Field(description="mm")


class StandoffSpec(_Spec):
    category: Literal["standoff"]
    ends: Literal["male_female", "female_female"] = Field(description="Threaded ends")
    thread: Thread
    length: Mm = Field(description="Body length, mm")


class MagnetSpec(_Spec):
    category: Literal["magnet"]
    shape: Literal["disc", "block"] = Field(description="Which sizes apply")
    thickness: Mm = Field(description="mm")
    diameter: Mm | None = Field(None, description="Discs only, mm")
    length: Mm | None = Field(None, description="Blocks only, mm")
    width: Mm | None = Field(None, description="Blocks only, mm")
    grade: Word | None = Field(None, description="Such as N42")

    @model_validator(mode="after")
    def _sizes(self) -> MagnetSpec:
        sizes = (self.diameter is not None, self.length is not None, self.width is not None)
        if sizes != ((True, False, False) if self.shape == "disc" else (False, True, True)):
            raise ValueError("a disc needs diameter; a block needs length and width")
        if self.shape == "block" and self.width > self.length:
            self.length, self.width = self.width, self.length
        return self


class BearingSpec(_Spec):
    category: Literal["bearing"]
    code: Annotated[_text(20, 1), AfterValidator(_bearing_code), Field(min_length=1)] = Field(
        description="Such as 608-2RS"
    )
    bore: Mm = Field(description="mm")
    outside_diameter: Mm = Field(description="mm")
    width: Mm = Field(description="mm")


Spec = Annotated[
    ScrewSpec | NutSpec | WasherSpec | InsertSpec | StandoffSpec | MagnetSpec | BearingSpec,
    Field(discriminator="category"),
]

Brand = _text(128, strip=True)
PartNumber = _text(100, strip=True)
Notes = _text(2000)


class HardwareEntryIn(_In):
    spec: Spec = Field(description="What the part is; category picks the other fields")
    brand: Brand | None = Field(None, description="Maker, if it matters")
    part_number: PartNumber | None = Field(None, description="The maker's number")
    hole_mm: Mm | None = Field(None, description="Hole to model for it, mm")
    notes: Notes | None = Field(None, description="Anything else")


class HardwareAddIn(_In):
    field_docs: ClassVar[dict[str, str]] = {
        "items": "Up to 100 entries: a spec, and optionally brand, part_number, hole_mm, notes.",
    }
    items: list[HardwareEntryIn] = Field(
        min_length=1, max_length=MAX_BATCH, description="Parts to add"
    )


class HardwareBatch(_In):
    """``HardwareAddIn`` with the entries unchecked: each is judged alone."""

    items: list[Any] = Field(min_length=1, max_length=MAX_BATCH)


class HardwarePatchIn(_In):
    """Only the fields sent change. A maker's fields are its source's."""

    spec: Spec | None = None
    notes: Notes | None = None


Url = Annotated[_text(2000), AfterValidator(_check_url)]


class HardwareSourceIn(_In):
    """One maker's version of an entry. Only the fields sent change."""

    brand: Brand | None = Field(None, description="Maker")
    part_number: PartNumber | None = Field(None, description="The maker's number")
    hole_mm: Mm | None = Field(None, description="Hole to model for it, mm")
    url: Url | None = Field(None, description="Where to buy (http/https)")
    notes: Notes | None = Field(None, description="Anything else")


class HardwareSourceOut(BaseModel):
    id: int
    brand: str
    part_number: str | None
    hole_mm: float | None
    url: str | None
    notes: str | None
    created_by_user_id: int | None = None


class HardwareHave(BaseModel):
    """Part of what a person has that fits a need: one maker and material."""

    source: HardwareSourceOut | None = Field(description="None: maker not known")
    material: str | None
    quantity: float


class HardwareOut(BaseModel):
    id: int
    category: Category
    spec: dict[str, Any]
    name: str
    standard: str | None
    notes: str | None
    added_by_ai: bool
    builtin: bool
    sources: list[HardwareSourceOut] = Field(default_factory=list, description="Its makers")


class HardwarePage(BaseModel):
    items: list[HardwareOut]
    total: int


class HardwareListed(HardwareOut):
    mine: float = 0


class HardwareListedPage(BaseModel):
    items: list[HardwareListed]
    total: int


class HardwareResult(BaseModel):
    index: int
    status: Literal["added", "exists", "invalid", "limited"]
    item: HardwareOut | None = None
    error: str | None = None


class HardwareAddOut(BaseModel):
    results: list[HardwareResult]

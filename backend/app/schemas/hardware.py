"""Shapes of the hardware catalogue. A client sends a ``spec``; ``key`` and
``name`` are built from it by ``services.hardware``."""

from __future__ import annotations

import math
import re
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.schemas.assemblies import _check_url, _In, _text

Category = Literal[
    "screw", "nut", "washer", "insert", "standoff", "magnet", "bearing",
    "threaded_rod", "pin", "spring", "o_ring", "rivet", "spacer", "custom",
]  # fmt: skip

# Any way a size of thread is written (metric, UNC, UNF, wood, sheet metal, pipe):
# only what would not fit a name is refused. What is not understood is not drawn.
_THREAD = re.compile(r"[^\x00-\x1f|]*[0-9][^\x00-\x1f|]*")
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
        raise ValueError("thread must give a size, like M3, M3x0.35, ST2.2, #4-40 or 1/4-20")
    return out


def _bearing_code(value: str) -> str:
    """``608 2rs`` and ``608-2RS`` are ``608-2RS``; ``MR 105`` is ``MR105``."""
    out = "-".join(w for w in re.split(r"[\s_-]+", value.upper()) if w)
    out = re.sub(r"^([A-Z]+)-(?=[0-9])", r"\1", out)
    if match := _ATTACHED.fullmatch(out):
        out = f"{match[1]}-{match[2]}"
    return out


Thread = Annotated[
    _text(30, 1),
    AfterValidator(_thread),
    Field(description="M3, M3x0.35, ST2.2, #4-40, 1/4-20, ..."),
]
Mm = Annotated[float, Field(ge=0.01, le=10_000, allow_inf_nan=False)]
Word = _text(40, 1, strip=True)


class _Spec(_In):
    material: Word | None = Field(None, description="Such as steel A2 or brass")
    finish: Word | None = Field(None, description="Such as black oxide")


class ScrewSpec(_Spec):
    category: Literal["screw"]
    head: Literal[
        "socket", "button", "countersunk", "pan", "hex", "set",
        "cheese", "low_profile", "flange", "button_flange", "thumb", "shoulder",
    ] = Field(description="set: a grub screw")  # fmt: skip
    thread: Thread
    length: Mm = Field(description="mm")
    self_tapping: bool = Field(False, description="Cuts its own thread")
    drive: Literal["hex", "torx", "phillips", "slotted", "pozidriv"] | None = Field(
        None, description="Tool that turns it"
    )
    shoulder_diameter: Mm | None = Field(None, description="Shoulder screws only, mm")
    shoulder_length: Mm | None = Field(None, description="Shoulder screws only, mm")

    @model_validator(mode="after")
    def _shoulder(self) -> ScrewSpec:
        if self.head != "shoulder":
            self.shoulder_diameter = self.shoulder_length = None
        elif self.shoulder_diameter is None or self.shoulder_length is None:
            raise ValueError("a shoulder screw needs shoulder_diameter and shoulder_length")
        return self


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
    style: Literal["heat_set", "wood"] = Field("heat_set", description="wood: screwed in")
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


class ThreadedRodSpec(_Spec):
    category: Literal["threaded_rod"]
    thread: Thread
    length: Mm = Field(description="mm")


class PinSpec(_Spec):
    category: Literal["pin"]
    diameter: Mm = Field(description="mm")
    length: Mm = Field(description="mm")


class SpringSpec(_Spec):
    category: Literal["spring"]
    outside_diameter: Mm = Field(description="mm")
    wire: Mm = Field(description="Wire diameter, mm")
    length: Mm = Field(description="Free length, mm")
    rate: Mm | None = Field(None, description="N/mm; does not tell entries apart")


class ORingSpec(_Spec):
    category: Literal["o_ring"]
    inside_diameter: Mm = Field(description="mm")
    section: Mm = Field(description="Cross section, mm")


class RivetSpec(_Spec):
    category: Literal["rivet"]
    head: Literal["dome", "countersunk", "large"] = Field(description="large: wide flange")
    diameter: Mm = Field(description="mm")
    length: Mm = Field(description="mm")


class SpacerSpec(_Spec):
    category: Literal["spacer"]
    inside_diameter: Mm = Field(description="mm")
    outside_diameter: Mm = Field(description="mm")
    length: Mm = Field(description="mm")


Offset = Annotated[float, Field(ge=-100_000, le=100_000, allow_inf_nan=False)]


class CustomSpec(_Spec):
    category: Literal["custom"]
    kind: Annotated[_text(40, 1, strip=True), Field(min_length=1)] = Field(
        description="What it is, in your words: Clip, Hinge"
    )
    label: Annotated[_text(80, 1, strip=True), Field(min_length=1)] | None = Field(
        None, description="Which one"
    )
    size: tuple[Mm, Mm, Mm] | None = Field(
        None, strict=False, description="x, y, z in mm; z out of the hole"
    )
    fields: dict[_text(40, 1, strip=True), Offset | _text(100, strip=True)] | None = Field(
        None, description="Anything else worth keeping, by name"
    )

    @field_validator("fields")
    @classmethod
    def _distinct(cls, fields: dict | None) -> dict | None:
        if fields and len({" ".join(k.lower().split()) for k in fields}) != len(fields):
            raise ValueError("two names differ only in case or spaces")
        return fields


Spec = Annotated[
    ScrewSpec
    | NutSpec
    | WasherSpec
    | InsertSpec
    | StandoffSpec
    | MagnetSpec
    | BearingSpec
    | ThreadedRodSpec
    | PinSpec
    | SpringSpec
    | ORingSpec
    | RivetSpec
    | SpacerSpec
    | CustomSpec,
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
        "items": "Entries: a spec, and optionally brand, part_number, hole_mm, notes.",
    }
    items: list[HardwareEntryIn] = Field(min_length=1, description="Parts to add")


class HardwareBatch(_In):
    """``HardwareAddIn`` with the entries unchecked: each is judged alone."""

    items: list[Any] = Field(min_length=1)


class HardwareKind(BaseModel):
    category: Category
    kind: str | None = None  # of a custom one, as most often written
    count: int


class CadPoseIn(_In):
    """Only the fields sent change; ``file_id`` draws that file of the entry instead.
    A point p of the file is at ``rotation * (unit * p) + seat`` in the part's frame:
    seat at 0, z out of the hole."""

    file_id: int | None = Field(None, gt=0, lt=2**63, description="File to draw in guides")
    source_id: int | None = Field(
        None, gt=0, lt=2**63, description="Of this maker's file; none: of the entry's"
    )
    unit: Literal["mm", "inch"] | None = Field(None, description="Unit of the file")
    rotation: tuple[Offset, Offset, Offset, Offset] | None = Field(
        None, strict=False, description="Quaternion x, y, z, w"
    )
    seat: tuple[Offset, Offset, Offset] | None = Field(None, strict=False, description="Shift, mm")

    @model_validator(mode="after")
    def _unit_quaternion(self) -> CadPoseIn:
        if self.rotation is not None:
            size = math.hypot(*self.rotation)
            if not 0.5 < size < 2:
                raise ValueError("rotation must be a unit quaternion")
            self.rotation = tuple(v / size for v in self.rotation)
        return self


class CadPose(BaseModel):
    unit: Literal["mm", "inch"]
    rotation: tuple[float, float, float, float]
    seat: tuple[float, float, float]


class HardwareFileOut(BaseModel):
    id: int
    name: str
    kind: Literal["cad", "document", "image", "other"]
    size: int
    source_id: int | None = None  # of one maker only
    drawn: bool = False  # the one guides draw
    # Chosen to be drawn: converting, or it could not be and the drawn one stayed.
    cad_state: Literal["pending", "failed"] | None = None
    cad_error: str | None = None
    licenses: list | None = None  # of the pack it came from
    source_url: str | None = None  # where this file came from
    license: str | None = None  # of this file


class CadOut(BaseModel):
    """The file that is drawn."""

    file_id: int
    name: str
    state: Literal["pending", "ready", "failed"]
    error: str | None = None
    pose: CadPose | None = None
    pose_sure: bool = False
    size_differs: bool = False
    mesh_url: str | None = None
    length: float | None = None  # mm, z extent of the posed box; None until ready
    by: str | None = None
    can_edit: bool = False


class HardwarePatchIn(_In):
    """Only the fields sent change. A maker's fields are its source's."""

    field_docs: ClassVar[dict[str, str]] = {
        "spec": "What the part is, in full; the name and standard follow from it.",
        "notes": "Anything else.",
    }
    spec: Spec | None = None
    notes: Notes | None = None


class HardwareUpdateIn(_In):
    """``update_hardware`` over MCP: an entry, or with ``source_id`` one of its
    makers. Only the fields sent change."""

    field_docs: ClassVar[dict[str, str]] = {
        "source_id": "To change this maker of the entry (sources[].id), not the entry.",
        "spec": "What the part is, in full; not with source_id.",
        "notes": "Anything else, of the entry or of the maker.",
        "brand": "Maker; with source_id.",
        "part_number": "The maker's number; with source_id.",
        "hole_mm": "Hole to model for it, mm; with source_id.",
        "url": "Where to buy (http/https); with source_id.",
    }
    source_id: int | None = Field(None, gt=0, lt=2**63)
    spec: Spec | None = None
    notes: Notes | None = None
    brand: Brand | None = None
    part_number: PartNumber | None = None
    hole_mm: Mm | None = None
    url: str | None = None

    @model_validator(mode="after")
    def _one_thing(self) -> HardwareUpdateIn:
        of_maker = {"brand", "part_number", "hole_mm", "url"} & self.model_fields_set
        if self.source_id is None and of_maker:
            raise ValueError(f"{', '.join(sorted(of_maker))}: of a maker, so send source_id")
        if self.source_id is not None and "spec" in self.model_fields_set:
            raise ValueError("spec is the entry's: send it without source_id")
        return self


class LatheSolid(BaseModel):
    """A closed ``[r, z]`` outline, counter-clockwise, turned about z."""

    kind: Literal["lathe"] = "lathe"
    profile: list[tuple[float, float]]
    sides: Literal[6, 4, 32] = 32
    round: float | None = None  # points up to this radius stay on a circle


class BoxSolid(BaseModel):
    kind: Literal["box"] = "box"
    size: tuple[float, float, float]
    z: float  # of its middle


class Shape(BaseModel):
    """The nominal form of a part, mm; seat at 0, z out of the hole."""

    length: float
    solids: list[LatheSolid | BoxSolid]
    tone: Literal["steel", "dark", "brass", "magnet"]


Url = Annotated[_text(2000), AfterValidator(_check_url)]


def _check_web_url(value: str) -> str:
    """As ``_check_url``, but http too: it is only shown as a link."""
    if not value.lower().startswith(("http://", "https://")):
        raise ValueError("url must be an http:// or https:// address")
    _check_url("https://" + value.split("://", 1)[1])
    return value


WebUrl = Annotated[_text(2000), AfterValidator(_check_web_url)]
License = _text(200, 1, strip=True)


class FileCreditIn(_In):
    """Where an uploaded file came from and under what licence."""

    source_url: WebUrl | None = None
    license: License | None = None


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
    cad: CadOut | None = None  # its own file, drawn for this maker


class HardwareHave(BaseModel):
    """Part of what a person has that fits a need: one maker and material."""

    source: HardwareSourceOut | None = Field(description="None: maker not known")
    material: str | None
    quantity: float


class PackRef(BaseModel):
    """A pack that names an entry: where it came from and its licence."""

    name: str
    title: str | None = None
    version: str | None = None
    source_id: int | None = None  # of this maker
    licenses: list | None = None
    sources: list | None = None
    contributors: list | None = None
    homepage: str | None = None
    extra: dict[str, Any] | None = Field(None, description="Columns the app does not know")


class HardwareSize(BaseModel):
    """One number with where it comes from."""

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    value: float
    unit: Literal["mm", "deg"] = "mm"
    origin: Literal["standard", "entry", "estimate"] = Field(alias="from")
    note: str | None = Field(None, exclude_if=lambda v: v is None)


class HardwareDesign(BaseModel):
    """What it takes to model a part's joint."""

    dimensions: dict[str, HardwareSize] = Field(default_factory=dict)
    holes: dict[str, HardwareSize] = Field(
        default_factory=dict, description="Nominal holes to model; no print allowance"
    )
    holes_note: str | None = Field(None, description="Which holes have no sourced size")
    seat: str | None = Field(None, description="Where z = 0 of its CAD is on the part")


class HardwareOut(HardwareDesign):
    id: int
    category: Category
    spec: dict[str, Any]
    name: str
    standard: str | None
    notes: str | None
    added_by_ai: bool
    sources: list[HardwareSourceOut] = Field(default_factory=list, description="Its makers")
    shape: Shape | None = None  # how to draw it
    cad: CadOut | None = None  # its own file, drawn for every maker without one
    files: list[HardwareFileOut] = []
    packs: list[PackRef] = []
    can_edit: bool = False  # its files


class HardwareSuggestion(HardwareDesign):
    """A part read from the search text that no entry is; adding ``spec`` makes it."""

    spec: dict[str, Any]
    name: str
    standard: str | None = None
    shape: Shape | None = None
    note: str | None = None


class HardwarePage(BaseModel):
    items: list[HardwareOut]
    total: int
    next_cursor: str | None = None
    suggested: list[HardwareSuggestion] = []  # typed in ``q`` and not held yet
    understood: dict[str, Any] | None = None  # of a part typed only in part
    print_allowance: HardwareSize | None = None  # a hint, in none of the holes
    hint: str | None = None  # how to go on when nothing was found


class HardwareListed(HardwareOut):
    mine: float = 0


class HardwareListedPage(HardwarePage):
    items: list[HardwareListed]


class HardwareGroup(BaseModel):
    """Parts of one kind and size; ``key`` opens it, ``variant|size``."""

    category: Category
    kind: str | None = None  # of a custom one, as most often written
    kind_key: str | None = None  # the same, as kinds are compared
    key: str
    variant: str | None = None  # head, style, ends or shape
    size: str | None = None  # thread, a diameter in mm, or a custom label
    count: int
    ids: list[int] | None = None  # its parts, when all groups' fit one page


class HardwareGroupPage(BaseModel):
    groups: list[HardwareGroup]
    total: int  # parts in all groups
    next_cursor: str | None = None
    threads: list[str] = []  # held, of this kind and search, any thread
    kinds: list[HardwareKind] = []  # every kind, with how many match the search
    suggested: list[HardwareSuggestion] = []
    understood: dict[str, Any] | None = None


class HardwareResult(BaseModel):
    index: int
    status: Literal["added", "exists", "invalid"]
    item: HardwareOut | None = None
    error: str | None = None


class HardwareAddOut(BaseModel):
    results: list[HardwareResult]

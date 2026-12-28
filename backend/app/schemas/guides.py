"""Shapes of assembly guides (session API, library API, MCP). Strict like
``schemas.assemblies``; rules that relate items are in ``services.guides``."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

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
from app.schemas.hardware import Brand, HardwareOut, HardwareSourceOut, PartNumber

# A guide's own ceiling, for the stored document and a request body. Nothing
# counts its steps or actions.
GUIDE_MAX_BODY = 16 * 1024 * 1024


def _without(data, *names: str):
    """Fields a read adds, ignored when sent back."""
    if not isinstance(data, dict):
        return data
    return {k: v for k, v in data.items() if k not in names}


class GuideNote(_In):
    id: ItemId = Field(description="Your own short id, unique among notes")
    title: ItemName = Field(description="Heading")
    text: _text(10000) = Field("", description="Markdown")


class GuidePart(_In):
    id: ItemId = Field(description="Your own id; steps point at it")
    name: ItemName = Field(description="Name to show")
    ref: Ref = Field(
        description="File (path in the version) and, for a multi-part file, part key from get_parts"
    )
    quantity: Annotated[int, Field(ge=1, le=10000)] = Field(description="How many to print")
    material: _text(100) | None = Field(None, description="Such as PETG")
    color: _text(100) | None = Field(None, description="Color to print in")
    print_notes: _text(2000) | None = Field(None, description="Orientation, supports, settings")

    @model_validator(mode="before")
    @classmethod
    def _read_only(cls, data):
        return _without(data, "status", "file_id")


class GuideItem(_In):
    id: ItemId = Field(description="Your own id; steps point at it")
    hardware_id: Annotated[int, Field(ge=1, lt=2**63)] | None = Field(
        None, description="Catalogue id from find_hardware; needs this or name"
    )
    name: ItemName | None = Field(
        None, description="Name of a bought part that is not in the catalogue"
    )
    spec: _text(2000) | dict[str, Any] | None = Field(
        None,
        description="In place of hardware_id: 'm3x8 shcs' or a spec of add_hardware; adds the "
        "entry if missing (inventory scope)",
    )
    source_id: Annotated[int, Field(ge=1, lt=2**63)] | None = Field(
        None, description="This maker only, from the entry's sources; none: any maker"
    )
    brand: Brand | None = Field(
        None, description="This maker only, in place of source_id: must be listed on the entry"
    )
    part_number: PartNumber | None = Field(None, description="The maker's number, with brand")
    details: _text(500) | None = Field(None, description="Size or variant")
    quantity: Annotated[float, Field(gt=0, le=100000, allow_inf_nan=False)] = Field(
        description="Total the steps use"
    )
    unit: _text(20) | None = Field(None, description="Such as m; empty for pieces")
    unit_cost: Annotated[float, Field(ge=0, le=1e6, allow_inf_nan=False)] | None = Field(
        None, description="Price of one unit"
    )
    url: Annotated[_text(2000), AfterValidator(_check_url)] | None = Field(
        None, description="Where to buy (http/https)"
    )
    notes: _text(2000) | None = Field(None, description="Anything else")

    @model_validator(mode="after")
    def _named(self) -> GuideItem:
        if self.hardware_id is None and self.name is None and self.spec is None:
            raise ValueError("needs hardware_id or name")
        if self.hardware_id is None and (self.source_id or self.brand or self.part_number):
            raise ValueError("a maker goes with hardware_id")
        return self

    @model_validator(mode="before")
    @classmethod
    def _read_only(cls, data):
        return _without(data, "hardware", "source")


class GuideTool(_In):
    id: ItemId = Field(description="Your own id")
    name: ItemName = Field(description="Name")
    used_for: _text(500) | None = Field(None, description="What it is for")


class GuidePhoto(_In):
    path: FilePath = Field(description="Image file path in this version")
    caption: _text(500) | None = Field(None, description="Caption")


class GuideHardwareUse(_In):
    item: ItemId = Field(description="id of an entry in items")
    quantity: Annotated[float, Field(gt=0, le=100000, allow_inf_nan=False)] = Field(
        description="How many this step uses"
    )
    where: _text(500) | None = Field(None, description="Where they go")


class GuidePartUse(_In):
    part: ItemId = Field(description="id of an entry in parts")
    quantity: Annotated[int, Field(ge=1, le=10000)] = Field(description="How many this step uses")


Placements = Annotated[
    list[Annotated[int, Field(ge=0, lt=MAX_PLACEMENTS)]],
    Field(min_length=1, max_length=MAX_PLACEMENTS),
]


class GuideAdd(_In):
    component: ItemId = Field(description="Component id from get_assembly")
    placements: Placements | None = Field(
        None, description="0-based indexes into its placements; absent: all"
    )


class GuideMove(_In):
    component: ItemId = Field(description="Component id from get_assembly")
    placements: Placements | None = Field(
        None, description="0-based indexes into its placements; absent: all"
    )
    path: list[Vector] = Field(
        min_length=2,
        max_length=10,
        description="2-10 [x,y,z] offsets in mm from the assembled place, Z up: "
        "start first, rest (usually [0,0,0]) last",
    )


def _direction(value: list[float]) -> list[float]:
    norm = math.hypot(*value)
    if norm < 1e-9:
        raise ValueError("direction must not be zero")
    if abs(norm - 1) < 1e-12:  # already a unit: saving again must not change it
        return value
    return [v / norm for v in value]


class GuideCamera(_In):
    direction: Vector = Field(description="From the target towards the viewer, Z up")
    up: Vector | None = Field(None, description="Up vector")
    target: Vector | None = Field(None, description="Point looked at, mm")
    distance: Annotated[float, Field(gt=0, le=1e7, allow_inf_nan=False)] | None = Field(
        None,
        description="mm from target to camera, for a square frame with a 75 degree field of "
        "view. Leave out to fit everything the action shows",
    )

    @field_validator("direction", "up")
    @classmethod
    def _normalise(cls, value: list[float] | None) -> list[float] | None:
        return None if value is None else _direction(value)


_PLACE_ID = "Your own id; no other place or component has it"
_SEAT = (
    "Seat of each piece in assembly mm: a hole's 'at' from get_assembly_holes. Into the part: "
    "screw (under the head; countersunk and set screws: the top face), insert, magnet, bearing "
    "(outer face). On the part: nut, washer, standoff (the face that touches)"
)


class GuidePlace(_In):
    """``id: "s1", item: "m3x8", at: [[10, 20, 4.5]], axis: [0, 0, 1]``: a screw
    in a hole that opens upwards."""

    id: ItemId = Field(description=_PLACE_ID)
    item: ItemId = Field(
        description='id of a catalogue item in items, e.g. {"id": "s1", "item": "m3x8", '
        '"at": [[10, 20, 4.5]], "axis": [0, 0, 1]}'
    )
    at: list[Vector] = Field(min_length=1, max_length=MAX_PLACEMENTS, description=_SEAT)
    axis: Vector = Field(
        description="Out of the hole, towards where the piece comes from: the hole's 'axis'"
    )
    turn: Annotated[float, Field(ge=-360, le=360, allow_inf_nan=False)] | None = Field(
        None, description="Degrees about the axis"
    )
    path: list[Vector] | None = Field(
        None,
        min_length=2,
        max_length=10,
        description="Offsets in mm from the seat, start first, [0,0,0] last; absent: "
        "slides in along axis",
    )

    @field_validator("axis")
    @classmethod
    def _normalise(cls, value: list[float]) -> list[float]:
        # A zero stays: the service refuses it as ``bad_axis``.
        return _direction(value) if math.hypot(*value) >= 1e-9 else value

    @field_validator("path")
    @classmethod
    def _ends_at_the_seat(cls, value: list | None) -> list | None:
        if value is not None and any(value[-1]):
            raise ValueError("the last point of a place's path is [0,0,0]")
        return value


class GuideAction(_In):
    id: ItemId = Field(description="Your own id, unique in the whole guide")
    text: _text(5000, 1) = Field(description="One instruction")
    adds: list[GuideAdd] = Field(
        default_factory=list, max_length=100, description="Components that appear"
    )
    moves: list[GuideMove] = Field(
        default_factory=list,
        max_length=100,
        description="Components that slide into place. A part stays at its path's last "
        "offset in later actions, until moved again",
    )
    places: list[GuidePlace] = Field(
        default_factory=list,
        description="Screws, nuts, inserts and other hardware that appears, at its holes; "
        "later actions move one with moves, component = its id",
    )
    camera: GuideCamera | None = Field(
        None, description="View for this action; absent: three-quarter view"
    )

    @model_validator(mode="before")
    @classmethod
    def _between(cls, data):
        return data  # Python code: a long save lets other threads run


class GuideStep(_In):
    id: ItemId = Field(description="Your own id, unique in the whole guide")
    title: ItemName = Field(description="Step heading")
    text: _text(10000) | None = Field(None, description="Markdown")
    minutes: Annotated[int, Field(ge=0, le=10000)] | None = Field(
        None, description="Estimated time"
    )
    difficulty: Literal["easy", "medium", "hard"] | None = Field(None, description="How hard")
    warnings: list[_text(1000, 1)] = Field(
        default_factory=list, max_length=20, description="Cautions shown before the step"
    )
    photos: list[GuidePhoto] = Field(
        default_factory=list, max_length=20, description="Pictures of the step"
    )
    hardware: list[GuideHardwareUse] = Field(
        default_factory=list, max_length=100, description="Bought parts used here"
    )
    parts: list[GuidePartUse] = Field(
        default_factory=list, max_length=100, description="Printed parts used here"
    )
    actions: list[GuideAction] = Field(
        default_factory=list, description="Animated sub-steps, in order"
    )

    @model_validator(mode="before")
    @classmethod
    def _read_only(cls, data):
        return _without(data, "section", "version")


class GuideSection(_In):
    id: ItemId = Field(description="Your own id, unique among sections")
    title: ItemName = Field(description="Section heading")
    steps: list[GuideStep] = Field(default_factory=list)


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
    sections: list[GuideSection] = Field(default_factory=list)
    accept_changed: bool = False


class StepHardware(BaseModel):
    item: str
    quantity: float


class StepPlaced(BaseModel):
    item: str
    count: int


class GuidePartOut(GuidePart):
    status: Literal["ok", "changed", "missing", "pending"]
    file_id: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _read_only(cls, data):
        return data  # a read carries them


class GuideItemOut(GuideItem):
    # Write only: a read gives source_id and source.
    spec: str | None = Field(None, exclude=True)
    brand: str | None = Field(None, exclude=True)
    part_number: str | None = Field(None, exclude=True)
    source: HardwareSourceOut | None = None
    hardware: HardwareOut | None = None

    @model_validator(mode="before")
    @classmethod
    def _read_only(cls, data):
        return data  # a read carries them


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
        "places_moved",
        "place_count",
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
    open_comments: int | None = Field(default=None, description="Web app only")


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


# -- reading in parts -----------------------------------------------------


class StepSummary(BaseModel):
    """A step without its texts and movements."""

    id: str
    title: str
    version: int  # the guide version that last changed the step
    minutes: int | None = None
    difficulty: Literal["easy", "medium", "hard"] | None = None
    action_count: int
    actions: list[str]  # action ids, in order
    parts: list[GuidePartUse]
    hardware: list[StepHardware]
    photos: list[str]
    components: dict[str, list[int] | None]  # placements named; null: all
    placed: list[StepPlaced] = Field(default_factory=list)  # pieces placed here
    open_comments: int | None = Field(default=None, description="Web app only")


class OutlineSection(BaseModel):
    id: str
    title: str
    steps: list[StepSummary]


class GuideOutlineOut(BaseModel):
    version: int
    revision_id: int
    notes: list[GuideNote]
    parts: list[GuidePartOut]
    items: list[GuideItemOut]
    tools: list[GuideTool]
    sections: list[OutlineSection]
    warning_count: int | None  # null while being worked out
    can_edit: bool
    open_comments: int | None = Field(default=None, description="Web app only")


class GuideStepOut(GuideStep):
    section: str
    version: int

    @model_validator(mode="before")
    @classmethod
    def _read_only(cls, data):
        return data  # a read carries them


class GuideStepsOut(BaseModel):
    version: int
    revision_id: int
    steps: list[GuideStepOut]
    next_cursor: str | None = None


class MotionAction(BaseModel):
    id: str
    step: str
    adds: list[GuideAdd]
    moves: list[GuideMove]
    places: list[GuidePlace] = Field(default_factory=list)
    camera: GuideCamera | None = None


class GuideMotionOut(BaseModel):
    version: int
    revision_id: int
    actions: list[MotionAction]
    next_cursor: str | None = None


class GuideWarningsOut(BaseModel):
    version: int
    revision_id: int
    warnings: list[GuideWarning]
    next_cursor: str | None = None


# -- changes to part of a guide -------------------------------------------

Position = Annotated[int, Field(ge=0, description="0-based place; absent: the end, or unchanged")]
SectionId = Annotated[ItemId, Field(description="id of a section")]
StepId = Annotated[ItemId, Field(description="id of a step")]


class ReplaceNotes(_In):
    op: Literal["replace_notes"]
    notes: list[GuideNote] = Field(max_length=30, description="All notes of the guide")


class ReplaceParts(_In):
    op: Literal["replace_parts"]
    parts: list[GuidePart] = Field(max_length=500, description="The whole printed parts list")


class ReplaceItems(_In):
    op: Literal["replace_items"]
    items: list[GuideItem] = Field(max_length=500, description="The whole bought parts list")


class ReplaceTools(_In):
    op: Literal["replace_tools"]
    tools: list[GuideTool] = Field(max_length=100, description="All tools needed")


class SectionHead(_In):
    id: ItemId = Field(description="Your own id")
    title: ItemName = Field(description="Heading")


class PutSection(_In):
    op: Literal["put_section"]
    section: SectionHead
    position: Position | None = None


class MoveSection(_In):
    op: Literal["move_section"]
    section: SectionId
    position: Position


class DeleteSection(_In):
    op: Literal["delete_section"]
    section: SectionId


class PutStep(_In):
    op: Literal["put_step"]
    section: SectionId
    step: GuideStep = Field(description="The whole step: fields left out are cleared")
    position: Position | None = None


class MoveStep(_In):
    op: Literal["move_step"]
    step: StepId
    section: SectionId
    position: Position | None = None


class DeleteStep(_In):
    op: Literal["delete_step"]
    step: StepId


class Clear(_In):
    op: Literal["clear"]  # empties the guide, to write it anew


GuideOperation = Annotated[
    ReplaceNotes
    | ReplaceParts
    | ReplaceItems
    | ReplaceTools
    | PutSection
    | MoveSection
    | DeleteSection
    | PutStep
    | MoveStep
    | DeleteStep
    | Clear,
    Field(discriminator="op"),
]


class GuidePatchIn(_In):
    field_docs: ClassVar[dict[str, str]] = {
        "operations": "Changes, applied in order: all or nothing.",
        "accept_changed": "Accept referenced files that changed.",
    }
    operations: list[GuideOperation] = Field(
        min_length=1, description="Applied in order, all or nothing"
    )
    accept_changed: bool = Field(
        False, description="Accept referenced files that changed; clears those warnings"
    )


class ChangedStep(StepSummary):
    section: str


class GuidePatchOut(BaseModel):
    version: int
    revision_id: int
    steps: list[ChangedStep]  # written by this change
    removed: list[str]  # step ids
    warnings: list[GuideWarning]  # about what the change touched


# -- comments -------------------------------------------------------------

_Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class CommentIn(_In):
    body: _Body
    step_id: ItemId | None = None


class CommentPatch(_In):
    body: _Body | None = None
    resolved: bool | None = None

    @model_validator(mode="after")
    def _something(self):
        if self.body is None and self.resolved is None:
            raise ValueError("send body or resolved")
        return self


class CommentAuthor(BaseModel):
    id: int
    name: str


class CommentOut(BaseModel):
    id: int
    step_id: str | None
    body: str
    author: CommentAuthor | None
    created_at: datetime
    resolved_at: datetime | None
    resolved_by: CommentAuthor | None
    can_edit: bool
    can_resolve: bool
    can_delete: bool


class CommentPage(BaseModel):
    items: list[CommentOut]
    next_cursor: str | None


class OpenComment(BaseModel):
    """What a key reads: open comments, without ids of people."""

    id: int
    step_id: str | None
    body: str
    author: str | None = Field(description="Display name of the person who wrote it")
    created_at: datetime


class OpenCommentPage(BaseModel):
    note: str
    items: list[OpenComment]
    next_cursor: str | None

"""Shapes of the hardware pack imports."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from app.schemas.assemblies import _In, _text
from app.schemas.hardware import Category

ImportState = Literal[
    "reading", "ready", "applying", "undoing", "done", "failed", "cancelled", "undone"
]
RowStatus = Literal["new", "adds", "differs", "same", "refused"]
Head = _text(200, 1)


class MappingIn(_In):
    """How to read the columns of a plain list; what is not named is guessed."""

    columns: dict[Head, Head | None] = Field(
        default_factory=dict,
        description="Heading: a field or common column, 'text' for words to read, null to keep",
    )
    set: dict[Head, _text(100)] = Field(
        default_factory=dict, description="Same in every row, such as kind or head"
    )
    units: dict[Head, Literal["mm", "cm", "m", "in", "ft"]] = Field(
        default_factory=dict, description="Heading: the unit of its numbers"
    )


_N = Annotated[int, Field(ge=1, lt=2**31)]  # a row's n
_Id = Annotated[int, Field(ge=1, lt=2**63)]


class ImportSelectIn(_In):
    """Picked: the rows the filters name and are not excluded, and those in
    include or take."""

    rows: list[_N] | None = Field(None, description="Only these (rows[].n); none: all")
    exclude: list[_N] = Field(default_factory=list, description="But not these")
    status: list[RowStatus] | None = Field(None, description="Only rows of these statuses")
    kind: str | None = Field(None, description="Only this kind, as in rows[].kind")
    q: str | None = Field(None, description="Only rows whose name holds this")
    include: list[_N] = Field(default_factory=list, description="Also these rows")
    take: list[_N] = Field(
        default_factory=list, description="Take the differences of these rows (also picked)"
    )
    take_all: bool = Field(False, description="Take the differences of every picked row")
    confirm_guesses: bool = Field(
        False, description="The columns guessed from their values are right"
    )
    dry_run: bool = Field(False, description="Only say what picked and changes would be")
    stock: bool = Field(
        False, description="Also take quantity as your stock, where you have none of the part"
    )


ExportFiles = Literal["none", "cad", "all"]
_Narrow = _text(200)


class ExportMatch(_In):
    """What a search and its filters match, as the list does."""

    q: _Narrow | None = Field(None, description="The search")
    category: Category | None = None
    kind: _Narrow | None = Field(None, description="Of a custom one")
    thread: _Narrow | None = None
    head: _text(40) | None = Field(None, description="Head or style")
    length_from: float | None = Field(None, allow_inf_nan=False)
    length_to: float | None = Field(None, allow_inf_nan=False)
    mine: bool = Field(False, description="Only what you have in stock")


class ExportGroup(ExportMatch):
    """One group, narrowed by the search and filters it was picked under."""

    category: Category
    key: Annotated[str, Field(max_length=200, pattern=r"^[^\x00|]*\|[^\x00]*$")] = Field(
        description="A group's key"
    )


class _Chosen(_In):
    """Parts named by ids, groups or match together."""

    ids: list[_Id] | None = Field(None, description="Only these entries")
    groups: list[ExportGroup] | None = Field(None, description="Whole groups")
    match: ExportMatch | None = Field(None, description="All that a search matches")
    exclude: list[_Id] = Field(default_factory=list, description="Left out of groups and match")


class ExportIn(_Chosen):
    """None of ids, groups and match: the whole catalogue."""

    files: bool | ExportFiles = Field(True, description="none, cad or all; true is all")
    count: bool = Field(False, description="Answer what it would hold, not the pack")


class DeleteIn(_Chosen):
    """Unlike an export, something must be named."""

    count: bool = Field(False, description="Answer what it would do, and change nothing")
    start: int = Field(0, ge=0, lt=2**31, description="With count: `next` of the page before")
    digest: str | None = Field(
        None, max_length=64, description="Of the preview; required to delete"
    )


class DeleteKept(BaseModel):
    not_yours: int = 0
    in_guide: int = 0
    in_stock: int = 0


class DeleteItem(BaseModel):
    id: int
    name: str
    why: Literal["not_yours", "in_guide", "in_stock"] | None = Field(
        None, description="Why it is kept; null: it is deleted"
    )


class DeleteOut(BaseModel):
    deleted: int
    kept: DeleteKept
    digest: str | None = Field(None, description="Of the ids that would be deleted")
    items: list[DeleteItem] = Field(default_factory=list, description="A page, of a preview")
    next: int | None = None
    on_parts_lists: int = Field(
        0, description="Of a preview: parts to be deleted that a project's parts list names"
    )


# A choice of many thousand groups is more than the usual request.
CHOICE_MAX_BODY = 16 * 1024 * 1024


class ExportCount(BaseModel):
    parts: int
    files: int
    bytes: int
    sourced: int = Field(description="How many of the files came from another site")


class LibraryImportIn(_In):
    pack: _text(200, 1) = Field(description="name from the library's list")


class MappingSaveIn(_In):
    name: _text(100, 1, strip=True)
    mapping: MappingIn


class MappingOut(BaseModel):
    id: int
    name: str
    mapping: dict[str, Any]


class UndoCounts(BaseModel):
    entries: int = 0
    makers: int = 0
    stock: int = 0


class UndoOut(BaseModel):
    removed: UndoCounts
    kept: UndoCounts


class KeptOut(BaseModel):
    what: Literal["entry", "maker"]
    why: str
    hardware_id: int
    name: str


class ImportOut(BaseModel):
    id: int
    state: ImportState
    filename: str
    pack: dict[str, Any] | None = Field(None, description="name, version, licenses, sources, ...")
    counts: dict[str, int] = Field(
        description="Rows: new, adds (only adds), differs, same, refused"
    )
    changes: int = Field(0, description="Rows an apply would write something for")
    stock_only: int = Field(0, description="Rows that would change nothing but your stock")
    guessed: dict[str, str] | None = Field(
        None, description="Heading: field, told by the values; to be confirmed"
    )
    samples: dict[str, list[str]] | None = Field(None, description="Heading: first values")
    picked: int = Field(0, description="Rows the last apply took")
    total: int | None = None
    done: int
    error: str | None = None
    notes: list[str] = []
    columns: dict[str, str | None] | None = Field(None, description="How each column was read")
    mapping: dict[str, Any] | None = None
    kinds: dict[str, int] = {}
    by_ai: bool = False
    created_at: datetime
    phase: Literal["reading", "applying", "undoing"] | None = Field(
        None, description="What runs, or was stopped and resume goes on with"
    )
    applied: int = Field(0, description="Rows that have been applied")
    undoable_parts: int = Field(
        0, description="Catalogue entries this import added that an undo would try to remove"
    )
    undo: UndoOut | None = Field(None, description="What an undo removed and kept")


class ImportRowOut(BaseModel):
    n: int
    table: str
    line: int
    status: RowStatus
    reason: str | None = None
    kind: str
    name: str
    spec: dict[str, Any] | None = None
    maker: dict[str, Any] | None = None
    notes: str | None = None
    quantity: float | None = None
    files: list[str] = Field(default_factory=list, description="Files the row names and are fine")
    adds: list[str] = Field(default_factory=list, description="maker, empty fields, files")
    differences: dict[str, list] = Field(
        default_factory=dict, description="Kept as they are: field: [have, pack]"
    )
    blocked: dict[str, str] = Field(
        default_factory=dict, description="Differences that cannot be taken: why"
    )
    taken: list[str] = Field(default_factory=list, description="Differences taken")
    picked: bool = False
    applied: bool = False
    stocks: bool = Field(False, description="Changes nothing but your stock")
    hardware_id: int | None = None
    kept: list[KeptOut] = Field(default_factory=list, description="Left by an undo")


class ImportRowPage(BaseModel):
    items: list[ImportRowOut]
    total: int
    next_cursor: int | None = None


class LibraryPack(BaseModel):
    name: str
    title: str | None = None
    version: str | None = None
    parts: int | None = None
    bytes: int | None = None
    license: str | None = None
    installed: str | None = Field(None, description="Version applied here")


class LibraryOut(BaseModel):
    enabled: bool
    packs: list[LibraryPack] = []

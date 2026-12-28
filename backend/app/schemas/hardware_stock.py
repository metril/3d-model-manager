"""One's stock of catalogue entries, counted per maker."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.assemblies import _In, _text
from app.schemas.hardware import Brand, HardwareOut, HardwareSourceOut, PartNumber, Spec

MAX_AMOUNT = 1_000_000_000

_Amount = Annotated[Decimal, Field(ge=0, le=MAX_AMOUNT, allow_inf_nan=False, strict=False)]
_Change = Annotated[
    Decimal, Field(ge=-MAX_AMOUNT, le=MAX_AMOUNT, allow_inf_nan=False, strict=False)
]
_Price = Annotated[Decimal, Field(ge=0, le=1_000_000, allow_inf_nan=False, strict=False)]
_Id = Annotated[int, Field(ge=1, lt=2**63)]


class StockFields(_In):
    """Fields left out stay; ``null`` clears."""

    quantity: _Amount | None = Field(None, description="Sets the amount, as after a count")
    add: _Change | None = Field(
        None, description="Changes the amount, as after buying; may be negative"
    )
    unit_cost: _Price | None = Field(None, description="Price of one")
    location_id: _Id | None = Field(None, description="Storage place")
    notes: _text(500) | None = Field(None, description="Anything else")

    @model_validator(mode="after")
    def _one_amount(self) -> StockFields:
        if self.quantity is not None and self.add is not None:
            raise ValueError("send quantity or add, not both")
        return self


class StockEntryIn(StockFields):
    hardware_id: _Id | None = Field(None, description="Catalogue entry; this, spec or text")
    spec: Spec | None = Field(
        None, description="A part by its sizes; its catalogue entry is added if there is none"
    )
    text: _text(200) | None = Field(
        None,
        description="A part by its size as written, such as 'M3x8 socket head' or "
        "'608 bearing'; its entry is added if there is none",
    )
    source_id: _Id | None = Field(
        None, description="Maker, from the entry's sources; none: maker not known"
    )
    brand: Brand | None = Field(None, description="Maker, in place of source_id; added if new")
    part_number: PartNumber | None = Field(None, description="The maker's number, with brand")

    @model_validator(mode="after")
    def _what(self) -> StockEntryIn:
        if sum(v is not None for v in (self.hardware_id, self.spec, self.text)) != 1:
            raise ValueError("send one of hardware_id, spec and text")
        if self.quantity is None and self.add is None:
            raise ValueError("send quantity or add")
        if self.source_id is not None and (self.brand or self.part_number):
            raise ValueError("send source_id, or brand and part_number")
        if self.source_id is not None and self.hardware_id is None:
            raise ValueError("source_id goes with hardware_id")
        return self


class StockSaveIn(_In):
    field_docs: ClassVar[dict[str, str]] = {
        "entries": "One per part and maker: hardware_id, spec or text, and quantity or add.",
    }
    entries: list[StockEntryIn] = Field(min_length=1, description="Amounts to save")


class StockSaveBatch(_In):
    """``StockSaveIn`` with the entries unchecked: each is judged alone."""

    entries: list[Any] = Field(min_length=1)


class PlaceRef(BaseModel):
    id: int
    name: str


class OwnerRef(BaseModel):
    id: int
    name: str


class StockPart(BaseModel):
    """One maker's share of a person's stock of an entry."""

    id: int
    source: HardwareSourceOut | None = Field(description="None: maker not known")
    quantity: float
    unit_cost: float | None
    location: PlaceRef | None
    notes: str | None
    updated_at: datetime


class StockOut(BaseModel):
    """A person's stock of one entry."""

    hardware: HardwareOut
    base_key: str = Field(description="The size: the same in every material and finish")
    owner: OwnerRef
    can_edit: bool
    total: float = Field(description="Of the parts listed: with a place filter, that place's")
    total_everywhere: float = Field(description="In all places")
    size_total: float = Field(description="Of the size, in all materials and finishes")
    parts: list[StockPart]


class StockPage(BaseModel):
    items: list[StockOut]
    next_cursor: str | None
    total: int


class StockError(BaseModel):
    code: Literal[
        "invalid",
        "unknown_hardware",
        "unknown_source",
        "unknown_location",
        "below_zero",
        "duplicate",
    ]
    message: str


class StockResult(BaseModel):
    index: int
    status: Literal["saved", "invalid"]
    stock_id: int | None = None
    stock: StockOut | None = None
    error: StockError | None = None


class StockSaveOut(BaseModel):
    results: list[StockResult]

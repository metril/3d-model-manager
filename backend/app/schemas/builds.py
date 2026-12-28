"""One's own build of a guide: what is printed, what is missing and what it costs."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.hardware import HardwareHave, HardwareSourceOut


class BuildPrint(BaseModel):
    """What to print for the missing ones: a sliced file and one of its plates."""

    file_id: int
    plate: int
    gives: int = Field(description="How many of this part one run gives")
    runs: int = Field(description="Runs that cover what is missing")


class BuildPart(BaseModel):
    id: str
    needed: int
    done: int = Field(description="Not cut at needed")
    printing: int
    queued: int
    missing: int
    ticked: bool
    print: BuildPrint | None = Field(None, description="None: nothing sliced yet")


class BuildStock(BaseModel):
    """Own stock kept for a line: what Finish would take."""

    stock_id: int
    name: str
    source: HardwareSourceOut | None = Field(description="None: maker not known")
    material: str | None
    quantity: float


class BuildItem(BaseModel):
    id: str
    needed: float
    ticked: bool
    cost: float | None = None
    hardware_id: int | None = None
    source: HardwareSourceOut | None = Field(None, description="The maker the line names")
    unknown_maker: float = Field(
        0, description="Named maker only: stock of an unknown maker, which does not count"
    )
    have: list[HardwareHave] = Field(
        default_factory=list, description="All own stock that fits, by maker and material"
    )
    have_total: float | None = Field(None, description="Sum of have; None: a custom item")
    assigned: float | None = Field(
        None, description="This line's share of it: lines do not count the same part twice"
    )
    to_buy: float = Field(description="needed less assigned; 0 when ticked")
    assigned_stock: list[BuildStock] = Field(
        default_factory=list, description="The stock rows assigned: what Finish would take"
    )


class BuildUnpriced(BaseModel):
    kind: Literal["part", "item"]
    id: str
    name: str
    reason: Literal["not_sliced", "no_cost", "no_price"]


class BuildCost(BaseModel):
    print: float
    bought: float
    total: float
    complete: bool
    currency: str
    unpriced: list[BuildUnpriced] = Field(default_factory=list)


class BuildLast(BaseModel):
    """The newest finished build."""

    id: int
    finished_at: datetime
    can_undo: bool = Field(description="False while another build is open")


class BuildOut(BaseModel):
    id: int | None
    copies: int
    started_at: datetime | None
    reading: bool = Field(description="Older plates are still being read; counts may rise")
    parts: list[BuildPart]
    items: list[BuildItem]
    cost: BuildCost
    last_finished: BuildLast | None = None


class BuildPutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copies: int = Field(ge=1, le=999)


class BuildTake(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str | None = Field(None, max_length=64, description="The bought line it was for")
    stock_id: int = Field(ge=1, lt=2**63)
    quantity: Decimal = Field(gt=0, le=1_000_000_000, decimal_places=2, allow_inf_nan=False)


class BuildFinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    build: int | None
    started_at: datetime | None = Field(description="As the build was read")
    copies: int = Field(ge=1, le=999)
    take: list[BuildTake] = Field(default_factory=list, description="Stock to lower")


class BuildUsed(BaseModel):
    """What a finished build took from stock."""

    item_id: str | None
    hardware_id: int
    name: str
    maker: str = Field(description="Empty: not known")
    quantity: float


class BuildFinishOut(BaseModel):
    id: int
    finished_at: datetime
    used: list[BuildUsed] = Field(default_factory=list)


class FinishedBuild(BuildFinishOut):
    copies: int


class FinishedBuilds(BaseModel):
    items: list[FinishedBuild]
    next_cursor: int | None

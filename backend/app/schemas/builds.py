"""One's own build of a guide: what is printed, what is missing and what it costs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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


class BuildItem(BaseModel):
    id: str
    needed: float
    ticked: bool
    cost: float | None = None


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


class BuildOut(BaseModel):
    id: int | None
    copies: int
    started_at: datetime | None
    reading: bool = Field(description="Older plates are still being read; counts may rise")
    parts: list[BuildPart]
    items: list[BuildItem]
    cost: BuildCost


class BuildPutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copies: int = Field(ge=1, le=999)


class BuildFinishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    build: int | None
    started_at: datetime | None = Field(description="As the build was read")
    copies: int = Field(ge=1, le=999)
    take: list[dict] = Field(default_factory=list, max_length=0)


class BuildFinishOut(BaseModel):
    id: int
    finished_at: datetime

"""What every reader gives, and all the rest knows: a ``Package``."""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import IO, Any


@dataclass
class Column:
    name: str  # as the file heads it
    field: str | None = None  # ours it fills; "text": words to read; None: an extra
    unit: str | None = None
    values: dict[str, Any] = dc_field(default_factory=dict)
    of: str | None = None  # "maker": of the row's maker, not the entry
    custom: str | None = None  # the name it has as a free part's field
    constraints: dict[str, Any] = dc_field(default_factory=dict)


@dataclass
class Table:
    name: str
    columns: list[Column]
    rows: Callable[[], Iterator[dict[str, Any]]]  # from the start, every time
    set: dict[str, Any] = dc_field(default_factory=dict)
    key: list[str] = dc_field(default_factory=list)  # primaryKey
    licenses: list | None = None
    sources: list | None = None
    missing: list[str] = dc_field(default_factory=lambda: [""])
    guess: bool = False  # headings are read as words, not names


@dataclass
class Package:
    meta: dict[str, Any]  # the descriptor without its resources
    tables: list[Table]
    profile: bool = False  # a hardware pack: columns mean what the schema says
    kinds: list[dict] = dc_field(default_factory=list)
    kind_tables: dict[str, Any] = dc_field(default_factory=dict)
    files: dict[str, dict] = dc_field(default_factory=dict)  # path: its resource
    other: list[dict] = dc_field(default_factory=list)  # resources not read: kept
    notes: list[str] = dc_field(default_factory=list)
    # size of a file of the pack (``None``: not there), and its bytes
    open_file: Callable[[str], IO[bytes] | None] = lambda path: None
    close: Callable[[], None] = lambda: None


def text_lines(stream: IO[bytes], limit: int) -> Iterator[str]:
    """Lines of at most ``limit`` characters, so that one cannot fill memory."""
    reader = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace", newline="")
    while line := reader.readline(limit):
        if len(line) >= limit:
            from app.services.hardware_import.safety import PackError

            raise PackError("a line of a table is longer than 1 MB")
        yield line.replace("\x00", "")

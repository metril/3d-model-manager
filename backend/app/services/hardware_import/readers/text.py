"""CSV, TSV, a JSON list, or one part per line."""

from __future__ import annotations

import csv
import functools
import itertools
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.services.hardware_import import safety
from app.services.hardware_import.package import Package, Table, text_lines
from app.services.hardware_import.safety import PackError

_COLUMNS = 16_384  # as many as a sheet has


def detect(head: bytes, path: Path, filename: str) -> int:
    if head.startswith(b"PK\x03\x04") or b"\x00" in head:
        return 0
    return 7 if head.lstrip().startswith(b"[") else 1


def records(data: Any) -> Iterator[dict]:
    """A list of objects, or of lists under a first row of headings."""
    if isinstance(data, dict):
        data = next((data[k] for k in ("entries", "items", "parts") if k in data), None)
    if not isinstance(data, list):
        raise PackError("a JSON table is a list of objects, or of rows under a row of headings")
    header: list[str] | None = None
    for row in data:
        if isinstance(row, dict):
            yield row
        elif isinstance(row, list) and header is None:
            header = [str(h) for h in row]
        elif isinstance(row, list):
            yield dict(zip(header, row, strict=False))
        else:
            yield {"item": row}


def _delimiter(line: str) -> str:
    return max(("\t", ";", ","), key=lambda d: (line.count(d), d == ","))


def csv_records(lines: Iterator[str], delimiter: str | None, header: list[str] | None):
    """Yields a dict per row; returns the header."""
    if header is None:
        first = next(lines, "")
        delimiter = delimiter or _delimiter(first)
        lines = itertools.chain([first], lines)
    reader = csv.reader(lines, delimiter=delimiter or ",")
    for row in reader:
        if not any(cell.strip() for cell in row):
            continue
        if header is None:
            header = _unique([h.strip() for h in row])
            continue
        out = dict(zip(header, row, strict=False))
        if len(row) > len(header):
            out |= {f"column {i + 1}": v for i, v in enumerate(row) if i >= len(header) and v}
        yield out
    return header


def _check_width(header: list[str]) -> None:
    if len(header) > _COLUMNS:
        raise PackError(f"the headings name more than {_COLUMNS:,} columns")


def _unique(header: list[str]) -> list[str]:
    _check_width(header)
    out: list[str] = []
    seen: set[str] = set()
    for i, name in enumerate(header):
        name = name or f"column {i + 1}"
        while name in seen:  # a set: a line can hold very many headings
            name += " (2)"
        seen.add(name)
        out.append(name)
    return out


def read(path: Path, filename: str) -> Package:
    from app.services.hardware_import import rows as reading

    with path.open("rb") as fh:
        head = fh.read(4096)
    notes: list[str] = []
    if head.lstrip(b"\xef\xbb\xbf \r\n\t").startswith((b"[", b"{")):
        with path.open("rb") as fh:
            data = safety.load_json(fh.read(safety.MAX_JSON + 1), "the file")
        make = functools.partial(records, data)
    else:
        with path.open("rb") as fh:
            lines = text_lines(fh, safety.MAX_LINE)
            first = next((line for line in lines if line.strip()), "")
        if not first:
            raise PackError("the file is empty")
        sep = "\t" if filename.lower().endswith(".tsv") else _delimiter(first)
        try:
            header = next(csv.reader([first], delimiter=sep), [])
        except csv.Error as exc:
            raise PackError(f"the list cannot be read: {exc}") from None
        _check_width(header)  # before each is looked up
        listed = not reading.is_header(header) and not _headed(path, sep, header)
        make = functools.partial(_list_rows if listed else _sheet_rows, path, sep)
    table = Table(name="list", columns=[], rows=make, guess=True)
    return Package(meta={}, tables=[table], notes=notes)


def _headed(path: Path, sep: str, first: list[str]) -> bool:
    """A row of headings in no words known: several cells without a digit, over a
    column of sizes or of numbers."""
    from app.services.hardware_import import guess

    cells = [c.strip() for c in first]
    if len(cells) < 2 or any(not c or re.search(r"\d", c) for c in cells):
        return False
    rows = list(itertools.islice(_sheet_rows(path, sep), 20))
    columns: dict[str, list[str]] = {}
    for row in rows:
        for name, value in row.items():
            if value.strip():
                columns.setdefault(name, []).append(value.strip())
    return any(
        sum(v.isdigit() or guess.is_size(v) for v in found) >= 0.8 * len(found)
        for found in columns.values()
    )


def _sheet_rows(path: Path, sep: str) -> Iterator[dict]:
    with path.open("rb") as fh:
        try:
            yield from csv_records(text_lines(fh, safety.MAX_LINE), sep, None)
        except csv.Error as exc:
            raise PackError(f"the list cannot be read: {exc}") from None


def _quantity(line: str) -> tuple[str, str] | None:
    """``(part, how many)`` of "M3x8 socket head, 100". By hand: a pattern for it
    takes minutes over a long run of spaces."""
    rest = line.rstrip()
    low = rest.lower()
    unit = next((u for u in ("pcs", "pc", "x") if low.endswith(u)), "")
    rest = rest[: len(rest) - len(unit)].rstrip()
    head = rest.rstrip("0123456789")
    number, body = rest[len(head) :], head.rstrip()
    gap = head[len(body) :]
    if not number or not body:
        return None
    if "\t" in gap:
        return body, number
    if body[-1] not in ",;":
        return None
    # "10x2,5" is a decimal comma, not 5 pieces
    tight = body[-1] == "," and not gap and not unit and body[-2:-1].isdigit()
    if tight and len(number) <= 2:
        return None
    return body[:-1].rstrip(), number


def _list_rows(path: Path, sep: str) -> Iterator[dict]:
    """One part per line, "M3x8 socket head, 100"."""
    with path.open("rb") as fh:
        for line in text_lines(fh, safety.MAX_LINE):
            if not (line := line.strip()):
                continue
            if found := _quantity(line):
                yield {"item": found[0], "quantity": found[1]}
            else:
                yield {"item": line}

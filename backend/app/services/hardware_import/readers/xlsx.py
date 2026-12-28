"""The first sheet of an XLSX workbook: its values, no formulas are run."""

from __future__ import annotations

import functools
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import IO
from xml.etree import ElementTree

from app.services.hardware_import import safety
from app.services.hardware_import.package import Package, Table
from app.services.hardware_import.safety import PackError

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_SHEET = re.compile(r"xl/worksheets/sheet(\d+)\.xml")


def detect(head: bytes, path: Path, filename: str) -> int:
    if not head.startswith(b"PK\x03\x04"):
        return 0
    try:
        with zipfile.ZipFile(path) as zf:
            return 10 if "xl/workbook.xml" in zf.namelist() else 0
    except (zipfile.BadZipFile, OSError, ValueError):
        return 0


def read(path: Path, filename: str) -> Package:
    table = Table(name="list", columns=[], rows=functools.partial(_file_rows, path), guess=True)
    return Package(meta={}, tables=[table])


def _file_rows(path: Path) -> Iterator[dict]:
    with path.open("rb") as fh:
        yield from records(fh)


def _column(ref: str) -> int:
    n = 0
    for c in ref:
        if not c.isalpha():
            break
        n = n * 26 + ord(c.upper()) - 64
    return n - 1


def _elements(stream: IO[bytes], tag: str) -> Iterator[ElementTree.Element]:
    """Each ``tag`` as it ends, dropped from the tree afterwards."""
    root = None
    for event, element in ElementTree.iterparse(stream, events=("start", "end")):
        root = element if root is None else root
        if event == "end" and element.tag == tag:
            yield element
            element.clear()
            if len(root) > 1000:
                del root[:-1]


def records(stream: IO[bytes]) -> Iterator[dict]:
    try:
        with zipfile.ZipFile(stream) as zf:
            infos = zf.infolist()
            total = sum(i.file_size for i in infos)
            if total > safety.FLOOR:
                raise PackError(f"the workbook unpacks to more than {safety.FLOOR // 1024**2} MB")
            names = {i.filename for i in infos}
            sheets = sorted((int(m[1]), n) for n in names if (m := _SHEET.fullmatch(n)))
            if not sheets:
                raise PackError("the workbook has no sheet")
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                with zf.open("xl/sharedStrings.xml") as fh:
                    for item in _elements(fh, f"{_NS}si"):
                        shared.append("".join(t.text or "" for t in item.iter(f"{_NS}t")))
            header: dict[int, str] | None = None
            with zf.open(sheets[0][1]) as fh:
                for row in _elements(fh, f"{_NS}row"):
                    cells = _cells(row, shared)
                    if not cells:
                        continue
                    if header is None:
                        header = {}
                        for at, name in cells.items():
                            while name in header.values():
                                name += " (2)"
                            header[at] = name
                        continue
                    yield {header.get(at, f"column {at + 1}"): v for at, v in cells.items()}
    except (zipfile.BadZipFile, ElementTree.ParseError, ValueError, IndexError, KeyError) as exc:
        raise PackError(f"the workbook cannot be read: {str(exc)[:200]}") from None


def _cells(row: ElementTree.Element, shared: list[str]) -> dict[int, str]:
    out = {}
    for i, cell in enumerate(row.iter(f"{_NS}c")):
        at = _column(cell.get("r", "")) if cell.get("r") else i
        kind = cell.get("t")
        if kind == "inlineStr":
            value = "".join(t.text or "" for t in cell.iter(f"{_NS}t"))
        else:
            value = cell.findtext(f"{_NS}v") or ""
            if kind == "s" and value:
                value = shared[int(value)]
            elif kind == "b":
                value = "true" if value == "1" else "false"
        if value.strip():
            out[at] = value.strip().replace("\x00", "")
    return out

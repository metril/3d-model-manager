"""Readers: ``detect(head, filename) -> score`` and ``read(path, filename) -> Package``.
A new format is one module here and its name in ``READERS``."""

from __future__ import annotations

from pathlib import Path

from app.services.hardware_import.package import Package
from app.services.hardware_import.readers import datapackage, text, xlsx
from app.services.hardware_import.safety import PackError

READERS = (datapackage, xlsx, text)


def read(path: Path, filename: str) -> Package:
    with path.open("rb") as fh:
        head = fh.read(4096)
    score, reader = max(((r.detect(head, path, filename), r) for r in READERS), key=lambda x: x[0])
    if not score:
        raise PackError("not a zip, JSON, CSV, TSV, XLSX or text list")
    return reader.read(path, filename)

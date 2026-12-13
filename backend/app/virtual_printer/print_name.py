"""Name an OrcaSlicer print after the objects really on the printed plate.

Orca names an upload after the first object of the project (plus ``_plate_N`` with several
plates), even when that object is not on the printed plate. ``print_name`` is pure;
``plate_objects`` reads the objects out of the sliced 3MF.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Iterable
from pathlib import Path
from xml.etree import ElementTree as ET

from app.pipeline import slicedmeta
from app.services.slicer_naming import strip_known_ext

SUFFIX = ".gcode.3mf"
MAX_STEM = 100
_PLATE_SUFFIX = re.compile(r"_plate_\d+$", re.I)
_UNSAFE = re.compile(r"[\x00-\x1f\x7f/\\]+")


def _clean(name: str) -> str:
    return _UNSAFE.sub("_", strip_known_ext(name)).strip(" ._")


def print_name(
    name: str, objects: Iterable[str], known: Iterable[str], opened: Iterable[str] = ()
) -> str:
    """``name`` (the upload's file name) or, when it is only Orca's default, one built from
    ``objects`` (the printed plate's, in order). Default = the stem minus ``_plate_<N>``
    equals (case-insensitive) the stem of a ``known`` object or of an ``opened`` file. An
    opened ``.3mf`` is a project with a name of its own, which is kept."""
    base = _PLATE_SUFFIX.sub("", strip_known_ext(name)).lower()
    opened = list(opened)
    if base in {strip_known_ext(o).lower() for o in opened if o.lower().endswith(".3mf")}:
        return name
    if base not in {strip_known_ext(k).lower() for k in (*known, *opened)}:
        return name
    parts: dict[str, str] = {}
    for obj in objects:
        if part := _clean(obj):
            parts.setdefault(part.casefold(), part)
    names = list(parts.values())
    if not names:
        return name
    stem = (
        names[0]
        if len(names) == 1
        else " + ".join(names)
        if len(names) == 2
        else f"{names[0]} + {len(names) - 1} more"
    )
    stem = stem[:MAX_STEM].strip(" ._")
    return stem + SUFFIX if stem else name


def part_counts(objects: Iterable[str], limit: int = 100) -> list[tuple[str, int]]:
    """``objects`` (one entry per copy) as ``(name, copies)``, in order of first appearance."""
    counts: dict[str, int] = {}
    for obj in objects:
        if obj := obj.strip()[:255]:
            counts[obj] = counts.get(obj, 0) + 1
    return list(counts.items())[:limit]


def plate_objects(path: Path, plate: int | None) -> tuple[list[str], list[str]] | None:
    """``(objects on the printed plate, every object name in the project)`` of a sliced
    3MF, skipped objects ignored; ``None`` when the file cannot be read."""
    try:
        with zipfile.ZipFile(path) as zf:
            info = slicedmeta.read_zip_member(zf, slicedmeta.SLICE_INFO_PATH)
            settings = slicedmeta.read_zip_member(zf, slicedmeta.MODEL_SETTINGS_PATH)
        root = ET.fromstring(info or b"")  # noqa: S314 - same trust level as slicedmeta
        known = [
            m.get("value") or ""
            for obj in (ET.fromstring(settings).iter("object") if settings else [])  # noqa: S314
            for m in obj.findall("metadata")
            if m.get("key") == "name"
        ]
    except (zipfile.BadZipFile, OSError, ET.ParseError):
        return None
    plates = root.findall("plate")
    if not plates:
        return None
    chosen = [
        p
        for p in plates
        if slicedmeta._parse_int(slicedmeta._plate_metadata(p).get("index")) == plate
    ]
    if not chosen:
        chosen = plates[:1] if plate is None or len(plates) == 1 else []
    if not chosen:
        return None
    live = [
        o.get("name") or ""
        for o in chosen[0].findall("object")
        if (o.get("skipped") or "").lower() != "true"
    ]
    every = [o.get("name") or "" for p in plates for o in p.findall("object")]
    return live, every + known

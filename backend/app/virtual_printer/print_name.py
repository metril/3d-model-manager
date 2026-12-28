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
from app.pipeline.sanitize3mf import MAX_ENTRIES, MAX_SETTINGS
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


type Plates = list[tuple[int, list[tuple[str, int | None]]]]  # plate, (name, identify_id)


def read_plates(path: Path) -> tuple[Plates, list[str]]:
    """``((plate, its objects) for every plate, every object name in the project)``
    of a sliced 3MF, skipped objects ignored; the file is parsed once. Raises when it
    cannot be read, or holds more than is accepted."""
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        read = (slicedmeta.SLICE_INFO_PATH, slicedmeta.MODEL_SETTINGS_PATH)
        if len(infos) > MAX_ENTRIES or any(
            i.file_size > MAX_SETTINGS for i in infos if i.filename in read
        ):
            raise ValueError("the sliced file holds more than is accepted")
        info, settings = (slicedmeta.read_zip_member(zf, name) for name in read)
    if info is None:
        return [], []
    root = ET.fromstring(info)  # noqa: S314 - same trust level as slicedmeta
    known = [
        m.get("value") or ""
        for obj in (ET.fromstring(settings).iter("object") if settings else [])  # noqa: S314
        for m in obj.findall("metadata")
        if m.get("key") == "name"
    ]
    plates, every = [], []
    for position, plate in enumerate(root.findall("plate"), start=1):
        index = slicedmeta._parse_int(slicedmeta._plate_metadata(plate).get("index"))
        objects = plate.findall("object")
        every += [o.get("name") or "" for o in objects]
        live = [
            (o.get("name") or "", slicedmeta._parse_int(o.get("identify_id")))
            for o in objects
            if (o.get("skipped") or "").lower() != "true"
        ]
        plates.append((position if index is None else index, live))
    return plates, every + known


def object_ids(live: list[tuple[str, int | None]]) -> dict[str, list[int]]:
    """The ids of each name, keyed as ``part_counts`` names them."""
    out: dict[str, list[int]] = {}
    for name, ident in live:
        if ident is not None:
            out.setdefault(name.strip()[:255], []).append(ident)
    return out


def names(live: list[tuple[str, int | None]]) -> list[str]:
    return [name for name, _ in live]


def pick_plate(plates: Plates, plate: int | None) -> list[tuple[str, int | None]] | None:
    """The objects of ``plate``; of the only or first one when none is named."""
    for index, live in plates:
        if index == plate:
            return live
    return plates[0][1] if plates and (plate is None or len(plates) == 1) else None


def plate_objects(path: Path, plate: int | None) -> tuple[list[str], list[str]] | None:
    """``(objects on the printed plate, every object name in the project)``; ``None``
    when the file cannot be read."""
    try:
        plates, every = read_plates(path)
    except (zipfile.BadZipFile, OSError, ValueError, ET.ParseError):
        return None
    live = pick_plate(plates, plate)
    return None if live is None else (names(live), every)

"""A Data Package v2: a zip with ``datapackage.json``, or that file alone. A zip
without one is a spreadsheet with its files."""

from __future__ import annotations

import csv
import functools
import re
import stat
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

from app.services.hardware_import import safety
from app.services.hardware_import.package import Column, Package, Table, text_lines
from app.services.hardware_import.readers import text, xlsx
from app.services.hardware_import.safety import PackError

_PROFILE = re.compile(r"/hardware-pack/(\d+)\.(\d+)/profile\.json$")
_ROLES = ("parts", "kinds", "file")


def detect(head: bytes, path: Path, filename: str) -> int:
    if head.startswith(b"PK\x03\x04"):
        with _zip(path) as zf:
            return 0 if "xl/workbook.xml" in zf.namelist() else 9
    start = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if start.startswith(b"{"):
        return 9 if b'"resources"' in head or filename.endswith("datapackage.json") else 6
    return 0


def _zip(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, NotImplementedError, OSError, ValueError) as exc:
        raise PackError(f"the zip cannot be read: {str(exc)[:200]}") from None


def _members(zf: zipfile.ZipFile, size: int) -> tuple[dict[str, zipfile.ZipInfo], list[str]]:
    infos = [i for i in zf.infolist() if not i.is_dir()]
    total = sum(i.file_size for i in infos)
    limit = max(size * safety.RATIO, safety.FLOOR)
    if total > limit:
        raise PackError(
            f"the zip unpacks to more than {safety.RATIO} times its size "
            f"({total // 1024**2} MB): refused as a zip bomb"
        )
    out: dict[str, zipfile.ZipInfo] = {}
    folded: set[str] = set()
    notes = []
    for info in infos:
        name = info.filename
        if stat.S_ISLNK(info.external_attr >> 16):
            notes.append(f"{name[:200]!r} is a link and is not read")
        elif problem := safety.path_problem(name):
            notes.append(f"{name[:200]!r} {problem} and is not read")
        elif info.flag_bits & 1:
            notes.append(f"{name[:200]!r} is encrypted and is not read")
        elif name.casefold() in folded:
            raise PackError(f"two files of the zip differ only in case: {name[:200]!r}")
        else:
            out[name] = info
            folded.add(name.casefold())
    return out, notes[:100]


def read(path: Path, filename: str) -> Package:
    with path.open("rb") as fh:
        zipped = fh.read(4) == b"PK\x03\x04"
    if not zipped:
        data = safety.load_json(_bounded(path.open("rb")))
        if not isinstance(data, dict) or "resources" not in data:
            return text.read(path, filename)
        return _package(data, {}, None, [])
    zf = _zip(path)
    try:
        members, notes = _members(zf, path.stat().st_size)
        if "datapackage.json" in members:
            data = safety.load_json(_bounded(zf.open(members["datapackage.json"])))
        else:
            data = _guessed(members)
        if not isinstance(data, dict):
            raise PackError("datapackage.json is not an object")
        return _package(data, members, zf, notes)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        zf.close()
        raise PackError(f"the zip cannot be read: {str(exc)[:200]}") from None
    except BaseException:
        zf.close()
        raise


def _bounded(stream: IO[bytes]) -> bytes:
    with stream:
        return stream.read(safety.MAX_JSON + 1)


def _guessed(members: dict) -> dict:
    """A spreadsheet zipped with its files."""
    sheets = [n for n in members if "/" not in n and n.lower().endswith((".csv", ".tsv", ".xlsx"))]
    if not sheets:
        raise PackError("the zip has no datapackage.json and no CSV, TSV or XLSX file at its top")
    return {"resources": [{"name": "list", "path": n} for n in sorted(sheets)]}


def _version(data: dict, notes: list[str]) -> bool:
    """Whether this is a hardware pack, by the end of ``$schema`` (never fetched)."""
    found = _PROFILE.search(str(data.get("$schema", "")))
    if not found:
        return False
    major, minor = int(found[1]), int(found[2])
    if major != 1:
        raise PackError(f"the pack is of format {major}.{minor}: needs a newer version of the app")
    if minor:
        notes.append(
            f"the pack is of format 1.{minor}, newer than this app: some of it is kept only"
        )
    return True


def _package(data: dict, members: dict, zf, notes: list[str]) -> Package:
    profile = _version(data, notes)
    resources = data.get("resources")
    if not isinstance(resources, list) or not all(isinstance(r, dict) for r in resources):
        raise PackError("datapackage.json needs a list of resources")

    def open_file(name: str) -> IO[bytes] | None:
        info = members.get(name)
        return None if info is None else zf.open(info)

    meta = {k: v for k, v in data.items() if k != "resources"}
    for key in ("licenses", "sources", "contributors"):
        if key in meta:
            if found := safety.credits(meta[key]):
                meta[key] = found
            else:
                del meta[key]
    package = Package(
        meta=meta,
        tables=[],
        profile=profile,
        notes=notes,
        open_file=open_file,
        close=(lambda: None) if zf is None else zf.close,
    )
    for number, resource in enumerate(resources, 1):
        role = resource.get("part:role")
        paths = resource.get("path")
        paths = [paths] if isinstance(paths, str) else paths if isinstance(paths, list) else []
        name = str(resource.get("name") or f"resource-{number}")
        if not profile and role is None:
            tabular = resource.get("type") == "table" or isinstance(resource.get("data"), list)
            tabular = tabular or any(
                str(p).lower().endswith((".csv", ".tsv", ".xlsx")) for p in paths
            )
            role = "parts" if tabular else None
        if role == "kinds":
            _kinds(package, resource, paths)
        elif role == "parts":
            if table := _table(package, resource, name, paths, members, profile):
                package.tables.append(table)
        elif role == "file" and len(paths) == 1:
            package.files[str(paths[0])] = resource
        else:
            if role not in (None, *_ROLES):
                notes.append(f"Not used: {name[:100]}")
            package.other.append(resource)
    if not package.tables:
        raise PackError("the pack has no table of parts")
    return package


def _kinds(package: Package, resource: dict, paths: list) -> None:
    found = resource.get("data")
    if found is None:
        for path in paths:
            if (stream := package.open_file(str(path))) is None:
                package.notes.append(f"the kinds file {str(path)[:200]!r} is not in the pack")
                continue
            _add_kinds(package, safety.load_json(_bounded(stream), "the kinds file"))
    else:
        _add_kinds(package, found)


def _add_kinds(package: Package, data: Any) -> None:
    if isinstance(data, list):
        data = {"kinds": data}
    if not isinstance(data, dict) or not isinstance(data.get("kinds"), list):
        package.notes.append("a kinds resource holds no list of kinds and is not read")
        return
    package.kinds += data["kinds"]
    if isinstance(data.get("tables"), dict):
        package.kind_tables |= data["tables"]


def _table(package, resource, name, paths, members, profile: bool) -> Table | None:
    schema = resource.get("schema")
    if schema is not None and not isinstance(schema, dict):
        package.notes.append(
            f"the schema of {name!r} is not an object (never fetched) and is not used"
        )
        schema = None
    schema = schema or {}
    columns = []
    for f in schema.get("fields", []) if isinstance(schema.get("fields"), list) else []:
        if not isinstance(f, dict) or not isinstance(f.get("name"), str):
            continue
        constraints = f.get("constraints") if isinstance(f.get("constraints"), dict) else {}
        if "pattern" in constraints:
            package.notes.append(f"{name!r}: the pattern of {f['name']!r} is not checked")
        target = f["part:field"] if "part:field" in f else f["name"]
        values = f.get("part:values")
        columns.append(
            Column(
                name=f["name"],
                field=target if isinstance(target, str) else None,
                unit=f.get("part:unit") or f.get("unit"),
                values=values if isinstance(values, dict) else {},
                of=f.get("part:of"),
                custom=f.get("part:custom"),
                constraints=constraints,
            )
        )
    primary = schema.get("primaryKey") or []
    missing = schema.get("missingValues")
    inline = resource.get("data")
    if isinstance(inline, list):
        rows = functools.partial(text.records, inline)
    else:
        found = [str(p) for p in paths if str(p) in members]
        for p in paths:
            if str(p) not in members:
                problem = safety.path_problem(str(p)) or "is not in the pack"
                package.notes.append(f"the table {str(p)[:200]!r} {problem}")
        if not found:
            return None
        rows = functools.partial(_rows, package, found, resource)
    set_ = resource.get("part:set")
    return Table(
        name=name,
        columns=columns,
        rows=rows,
        set=set_ if isinstance(set_, dict) else {},
        key=[primary] if isinstance(primary, str) else [str(k) for k in primary],
        licenses=safety.credits(resource.get("licenses")),
        sources=safety.credits(resource.get("sources")),
        missing=[str(v) for v in missing] if isinstance(missing, list) else [""],
        guess=not profile and not columns,
    )


def _rows(package: Package, paths: list[str], resource: dict) -> Iterator[dict]:
    dialect = resource.get("dialect") if isinstance(resource.get("dialect"), dict) else {}
    delimiter = dialect.get("delimiter")
    header = None
    for path in paths:
        with package.open_file(path) as stream:
            lower = path.lower()
            try:
                if lower.endswith(".xlsx"):
                    yield from xlsx.records(stream)
                elif lower.endswith(".json"):
                    yield from text.records(
                        safety.load_json(stream.read(safety.MAX_JSON + 1), path)
                    )
                else:
                    sep = delimiter if isinstance(delimiter, str) and len(delimiter) == 1 else None
                    sep = sep or ("\t" if lower.endswith(".tsv") else None)
                    lines = text_lines(stream, safety.MAX_LINE)
                    # Later files of one resource have no header of their own.
                    header = yield from text.csv_records(lines, sep, header)
            except (csv.Error, zipfile.BadZipFile, EOFError) as exc:
                raise PackError(f"{path}: {str(exc)[:200]}") from None

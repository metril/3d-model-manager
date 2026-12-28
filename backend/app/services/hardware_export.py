"""The catalogue (or some of it) as a hardware pack that imports again with the
same result. Written row by row to disk, any number of entries."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import BigInteger, and_, func, literal, or_, select, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    Blob,
    HardwareFile,
    HardwareItem,
    HardwareKindDef,
    HardwarePack,
    HardwarePackEntry,
    HardwarePackFile,
)
from app.pipeline import hardware_cad as cad
from app.schemas.hardware_import import DeleteIn, ExportCount, ExportIn, ExportMatch
from app.services import hardware, hardware_search
from app.services.hardware_import.compare import any_of
from app.tasks import base

SCHEMA = (
    "https://raw.githubusercontent.com/metril/3d-model-manager-hardware/main/"
    "profiles/hardware-pack/1.0/profile.json"
)
_BATCH = 500
_COMMON = (
    "kind", "brand", "part_number", "standard", "hole", "notes", "maker_notes", "url",
    "quantity", "cad", "files", "maker_cad", "maker_files",
)  # fmt: skip
_TARGETS = {
    "maker_notes": ("notes", "maker"),
    "maker_cad": ("cad", "maker"),
    "maker_files": ("files", "maker"),
}
_FREE_OWN = ("label", "size", "material", "finish")
_FORMULA = ("=", "+", "-", "@")
# Written where a file has no licence of its own, so that it is not read as under the pack's.
UNSTATED = [{"name": "unstated", "title": "Licence not stated"}]


def licence_name(text: str) -> str:
    """A name the Data Package standard takes, for a licence said in words."""
    name = re.sub(r"[^a-zA-Z0-9._-]+", "-", text).strip("-") or "other"
    return "other" if name.lower() == "unstated" and name != text else name


def _licence(text: str) -> dict:
    name = licence_name(text)
    return {"name": name} if name == text else {"name": name, "title": text}


def _cell(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return hardware_search.num(value)
    if isinstance(value, dict | list):
        value = json.dumps(value)
    value = str(value)
    # A spreadsheet would run it: the import takes the mark off again.
    if value.lstrip("'")[:1] in _FORMULA and not re.fullmatch(r"[-+]?\d+(\.\d+)?", value):
        return "'" + value
    return value


class _Group:
    """The rows of one table: one licence, and free parts apart."""

    def __init__(self, folder: Path, number: int, licenses, sources, free: bool):
        self.name = "parts" if number == 1 else f"parts-{number}"
        self.licenses, self.sources, self.free = licenses, sources, free
        self.path = folder / f"{self.name}.jsonl"
        self.columns: dict[str, dict] = {}

    def add(self, row: dict[str, tuple[Any, dict]]) -> None:
        for name, (_, schema) in row.items():
            self.columns.setdefault(name, schema)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({n: _cell(v) for n, (v, _) in row.items()}) + "\n")


def _schema(name: str, free: bool) -> dict:
    out: dict[str, Any] = {"name": name, "type": "string"}
    if name in _TARGETS:
        out["part:field"], out["part:of"] = _TARGETS[name]
    if name == "kind" and free:
        out["part:custom"] = "free"
    return out


def _spec_row(row: HardwareItem) -> tuple[dict[str, tuple[Any, dict]], bool]:
    out: dict[str, tuple[Any, dict]] = {}
    spec = row.spec

    def put(name: str, value: Any, **schema: Any) -> None:
        out[name] = value, {**_schema(name, False), **schema}

    if row.pack_kind:
        put("kind", row.pack_kind["id"])
        for name, value in row.pack_kind["values"].items():
            put(name, value)
        return out, False
    if row.category != "custom":
        put("kind", row.category)
        for name, value in spec.items():
            if name != "category":
                put(name, value)
        return out, False
    out["kind"] = spec["kind"], _schema("kind", True)
    for name in _FREE_OWN:
        if name in spec:
            value = spec[name]
            put(name, " x ".join(map(hardware_search.num, value)) if name == "size" else value)
    for name, value in (spec.get("fields") or {}).items():
        if name in _COMMON or name in (*_FREE_OWN, "fields"):
            put(f"field {name}", value, **{"part:custom": name})
        else:
            put(name, value, **{"part:field": name})
    return out, True


class _Export:
    def __init__(self, session: Session, settings: Settings, folder: Path, zf, files: str):
        self.session, self.settings, self.folder, self.zf = session, settings, folder, zf
        self.files_wanted = files
        self.groups: dict[str, _Group] = {}
        self.files: list[dict] = []
        self.kinds: set[str] = set()
        self.packs: set[str] = set()
        self.plain = False  # an entry of no pack
        self.meta: dict[str, dict] = {}  # pack: its descriptor
        self.by_pack: dict[tuple, list | None] = {}  # (entry, maker, pack): its licences

    def batch(self, items: list[HardwareItem]) -> None:
        ids = [i.id for i in items]
        links: dict[tuple[int, int | None], HardwarePackEntry] = {}
        stmt = select(HardwarePackEntry).where(any_of(HardwarePackEntry.hardware_id, ids))
        self.by_pack = {}
        for link in self.session.scalars(stmt.order_by(HardwarePackEntry.id)):
            links.setdefault((link.hardware_id, link.source_id), link)
            self.by_pack[link.hardware_id, link.source_id, link.pack] = link.licenses
        packs = {x.pack for x in links.values()}
        files: dict[tuple[int, int | None], list] = {}
        if self.files_wanted != "none":
            stmt = (
                select(HardwareFile, Blob.format, HardwarePackFile)
                .join(Blob, Blob.hash == HardwareFile.blob_hash)
                .outerjoin(HardwarePackFile, HardwarePackFile.file_id == HardwareFile.id)
                .where(any_of(HardwareFile.hardware_id, ids), *_of(self.files_wanted))
                .order_by(HardwareFile.id)
            )
            for file, fmt, packed in self.session.execute(stmt):
                files.setdefault((file.hardware_id, file.source_id), []).append((file, fmt, packed))
                if packed:
                    packs.add(packed.pack)
        if new := packs - self.meta.keys():
            stmt = select(HardwarePack).where(HardwarePack.name.in_(new))
            found = {p.name: p.descriptor for p in self.session.scalars(stmt)}
            self.meta |= {name: found.get(name) or {} for name in new}
        meta = self.meta
        for item in items:
            self.entry(item, links, meta, files)

    def entry(self, item: HardwareItem, links: dict, meta: dict, files: dict) -> None:
        if item.pack_kind:
            self.kinds.add(item.pack_kind["id"])
        if item.standard:
            standard = {"standard": (item.standard, _schema("standard", False))}
        else:
            standard = {}
        for index, source in enumerate(item.sources or [None]):
            link = links.get((item.id, source.id if source else None))
            row, free = _spec_row(item)
            row |= standard
            values = {"notes": item.notes}
            if source is not None:
                values |= {
                    "brand": source.brand,
                    "part_number": source.part_number,
                    "hole": source.hole_mm,
                    "url": source.url,
                    "maker_notes": source.notes,
                }
                values |= self.named("maker_", item, source, files.get((item.id, source.id)))
            if index == 0:  # the entry's own files, once
                values |= self.named("", item, item, files.get((item.id, None)))
            for name, value in values.items():
                if value not in (None, ""):
                    row[name] = value, _schema(name, free)
            licenses = sources = None
            if link is None:
                self.plain = True
            else:
                self.packs.add(link.pack)
                of = meta.get(link.pack, {})
                licenses = link.licenses or of.get("licenses")
                sources = link.sources or of.get("sources")
                for name, value in (link.extra or {}).items():
                    column = name if name not in row else f"{name} (extra)"
                    row[column] = (
                        value,
                        {
                            "name": column,
                            "type": "string",
                            "part:field": None,
                            "part:custom": name,
                        },
                    )
            key = json.dumps([licenses, sources, free], sort_keys=True)
            group = self.groups.get(key)
            if group is None:
                number = len(self.groups) + 1
                group = self.groups[key] = _Group(self.folder, number, licenses, sources, free)
            group.add(row)

    def licences(self, item, holder, file, packed) -> list:
        """The file's own; else, for a pack's file, what that pack said of it."""
        if packed and packed.licenses:
            return packed.licenses
        if file.license:
            return [_licence(file.license)]
        if packed:
            source_id = None if holder is item else holder.id
            found = self.by_pack.get((item.id, source_id, packed.pack))
            if found := found or self.meta[packed.pack].get("licenses"):
                return found
        return UNSTATED

    def named(self, prefix: str, item: HardwareItem, holder, found: list | None) -> dict:
        drawn, others = None, []
        for file, fmt, packed in found or []:
            stored = cad.source_path(self.settings, file.blob_hash, fmt.value)
            if not stored.is_file():
                continue
            owner = f"{item.id}" if holder is item else f"{item.id}/{holder.id}"
            path = f"files/{owner}/{file.name}"
            sha = hashlib.sha256()
            with stored.open("rb") as fh:
                while chunk := fh.read(1024 * 1024):
                    sha.update(chunk)
            resource = {
                "name": f"file-{file.id}",
                "path": path,
                "part:role": "file",
                "bytes": file.size,
                "hash": f"sha256:{sha.hexdigest()}",
            }
            resource["licenses"] = self.licences(item, holder, file, packed)
            if file.source_url:
                host = urlsplit(file.source_url).hostname
                resource["sources"] = [{"title": host, "path": file.source_url}]
            pose = holder.cad_pose if holder.cad_file_id == file.id else None
            if pose and pose.get("by") in ("person", "pack"):
                resource["part:pose"] = {k: pose[k] for k in ("unit", "rotation", "seat")}
            elif packed and packed.pose:
                resource["part:pose"] = packed.pose
            self.zf.write(stored, path)
            self.files.append(resource)
            if holder.cad_file_id == file.id:
                drawn = path
            else:
                others.append(path)
        out = {}
        if drawn:
            out[f"{prefix}cad"] = drawn
        if others:
            out[f"{prefix}files"] = ";".join(others)
        return out

    def finish(self) -> None:
        resources = []
        for group in self.groups.values():
            table = self.folder / f"{group.name}.csv"
            columns = sorted(group.columns, key=_order)
            with table.open("w", encoding="utf-8", newline="") as fh, group.path.open() as rows:
                writer = csv.DictWriter(fh, columns, restval="")
                # a heading is a cell too: a spreadsheet would run it
                writer.writerow({c: _cell(c) for c in columns})
                for line in rows:
                    writer.writerow(json.loads(line))
            self.zf.write(table, table.name)
            resource = {
                "name": group.name,
                "path": table.name,
                "type": "table",
                "part:role": "parts",
                "schema": {"fields": [group.columns[c] for c in columns]},
            }
            for name in ("licenses", "sources"):
                if getattr(group, name):
                    resource[name] = getattr(group, name)
            resources.append(resource)
        if self.kinds:
            stmt = select(HardwareKindDef).where(HardwareKindDef.id.in_(self.kinds))
            defs = list(self.session.scalars(stmt.order_by(HardwareKindDef.id)))
            data = {"kinds": [d.definition for d in defs], "tables": {}}
            for d in defs:
                data["tables"] |= d.tables or {}
            self.zf.writestr("kinds.json", json.dumps(data, indent=1))
            resources.append({"name": "kinds", "path": "kinds.json", "part:role": "kinds"})
        descriptor = self.descriptor()
        resources += self.files + self.kept(resources)
        descriptor["resources"] = resources
        self.zf.writestr("datapackage.json", json.dumps(descriptor, indent=1))

    def _descriptors(self) -> list[dict]:
        stmt = select(HardwarePack).where(HardwarePack.name.in_(self.packs))
        return [p.descriptor for p in self.session.scalars(stmt.order_by(HardwarePack.name))]

    def descriptor(self) -> dict:
        """One pack's own, when all comes from it; else one that credits them all."""
        found = self._descriptors()
        if len(found) == 1 and len(self.packs) == 1 and not self.plain:
            out = {k: v for k, v in found[0].items() if k != "resources"}
        else:
            out = {"name": "hardware-export", "title": "Hardware export", "version": "1.0.0"}
            for name in ("licenses", "sources", "contributors"):
                items = [x for d in found if isinstance(d.get(name), list) for x in d[name]]
                if items:
                    out[name] = list({json.dumps(x, sort_keys=True): x for x in items}.values())
        out["$schema"] = SCHEMA
        out.setdefault("version", "1.0.0")
        return out

    def kept(self, resources: list[dict]) -> list[dict]:
        """Resources the app does not read, written out again."""
        names = {r["name"] for r in [*resources, *self.files]}
        out = []
        packs = self._descriptors()
        taken = set(self.zf.namelist()) | {"datapackage.json"}
        for descriptor in packs:
            # two packs may both have a README.md: a folder for each
            of = re.sub(r"[^\w.-]+", "-", str(descriptor.get("name"))).strip(".-")[:100] or "pack"
            for resource in descriptor.get("resources", []):
                resource = dict(resource)
                data = resource.pop("part:kept", None)
                if data is not None:
                    path = resource["path"]
                    if len(packs) > 1 and not path.startswith("packs/"):
                        path = f"packs/{of}/{path}"
                    while path in taken:
                        path = f"packs/{of}/{path}"
                    taken.add(path)
                    resource["path"] = path
                    self.zf.writestr(path, base64.b64decode(data))
                name = str(resource.get("name"))
                while name in names:
                    name += "-2"
                names.add(name)
                out.append({**resource, "name": name})
        return out


def _order(column: str) -> int:
    first = ("kind", "brand", "part_number")
    return first.index(column) if column in first else len(first)


# -- which entries and files ----------------------------------------------


def files_of(files: bool | str) -> str:
    """``none``, ``cad`` or ``all``; true and false as before."""
    return files if isinstance(files, str) else "all" if files else "none"


def _of(files: str) -> list:
    return [HardwareFile.kind == "cad"] if files == "cad" else []


def _matching(of: ExportMatch, user_id: int) -> list:
    stock_of = user_id if of.mine else None
    filters = hardware.Filters(
        of.thread, of.head, of.length_from, of.length_to, in_stock_of=stock_of
    )
    return hardware.matching(of.q, of.category, of.kind, filters)[0]


def names_nothing(wanted: DeleteIn) -> bool:
    """Nothing named, or a search that does not narrow: it adds every part to
    whatever else is named."""
    of = wanted.match
    if of is None:
        return not (wanted.ids or wanted.groups)
    words = hardware_search.words(of.q or "")
    return not (words or _matching(of.model_copy(update={"q": None}), 0))


def selection(wanted: ExportIn | DeleteIn, user_id: int) -> list:
    """What narrows the catalogue to the parts asked for; nothing: all of it."""
    # not ``~any_of``: that reads "differs from any of them", true of every row
    out = literal(wanted.exclude, ARRAY(BigInteger))
    left_out = [HardwareItem.id != func.all(out)] if wanted.exclude else []
    if wanted.ids is None and wanted.groups is None and wanted.match is None:
        return left_out
    # Groups of one kind picked under one search go into one list, however many.
    together: dict[tuple, tuple[ExportMatch, list[str]]] = {}
    for group in wanted.groups or ():
        of = ExportMatch(**group.model_dump(exclude={"key", "category", "kind"}))
        kind = group.kind if group.category == "custom" else None
        where = (of.model_dump_json(), group.category, kind)
        together.setdefault(where, (of, []))[1].append(group.key)
    found = [
        and_(hardware.in_groups(category, kind, keys), *_matching(of, user_id))
        for (_, category, kind), (of, keys) in together.items()
    ]
    if wanted.match is not None:
        found.append(and_(true(), *_matching(wanted.match, user_id)))
    either = [any_of(HardwareItem.id, wanted.ids or [])]
    if found:
        either.append(and_(or_(*found), *left_out))
    return [or_(*either)]


async def count(db: AsyncSession, where: list, files: str) -> ExportCount:
    parts = await db.scalar(select(func.count()).select_from(HardwareItem).where(*where))
    number, size, sourced = 0, 0, 0
    if files != "none":
        ids = select(HardwareItem.id).where(*where)
        stmt = select(
            func.count(),
            func.coalesce(func.sum(HardwareFile.size), 0),
            func.count(HardwareFile.source_url),
        )
        stmt = stmt.where(HardwareFile.hardware_id.in_(ids), *_of(files))
        number, size, sourced = (await db.execute(stmt)).one()
    return ExportCount(parts=parts, files=number, bytes=size, sourced=sourced)


def build(settings: Settings, where: list, files: str = "all") -> Path:
    """A temporary zip; the caller removes it."""
    fd, name = tempfile.mkstemp(prefix="tdmm-hardware-", suffix=".zip")
    os.close(fd)
    try:
        with (
            base.sync_session() as session,
            tempfile.TemporaryDirectory(prefix="tdmm-export-") as tmp,
            zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf,
        ):
            export = _Export(session, settings, Path(tmp), zf, files)
            after = 0
            while True:
                stmt = select(HardwareItem).where(HardwareItem.id > after, *where)
                items = list(session.scalars(stmt.order_by(HardwareItem.id).limit(_BATCH)))
                if not items:
                    break
                after = items[-1].id
                export.batch(items)
                session.expunge_all()
            export.finish()
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)

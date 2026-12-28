"""The worker's side of an import: read and compare, apply, undo. Each works in
batches with short locks and commits what it did with the mark that it did it,
so a killed worker is resumed where it was."""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import shutil
import tempfile
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    Blob,
    HardwareFile,
    HardwareImport,
    HardwareImportRow,
    HardwareItem,
    HardwareKindDef,
    HardwarePack,
    HardwarePackEntry,
    HardwarePackFile,
    HardwareSource,
    HardwareStock,
    ProjectItem,
    RevisionGuide,
)
from app.pipeline import hardware_cad as cad
from app.services import events, hardware, hardware_search, layout
from app.services.hardware_import import compare, files, readers, safety
from app.services.hardware_import.compare import Who, any_of
from app.services.hardware_import.kinds import Kind, app_kinds, change_problem, definition_problem
from app.services.hardware_import.package import Package
from app.services.hardware_import.rows import Reader
from app.services.server_config import current_sync

logger = logging.getLogger(__name__)

READ_BATCH = 500
APPLY_BATCH = 100
STATES = ("reading", "applying", "undoing")  # the worker has something to do


def folder(settings: Settings) -> Path:
    return settings.data_dir / "hardware_imports"


def upload_path(settings: Settings, import_id: int) -> Path:
    return folder(settings) / str(import_id)


def announce(settings: Settings, row: HardwareImport) -> None:
    payload = {"type": "hardware_import.updated", "id": row.id, "user_id": row.user_id}
    payload |= {"state": row.state, "done": row.done, "total": row.total}
    with contextlib.suppress(Exception):
        events.publish_event_sync(settings.redis_url, payload)


def _progress(session: Session, settings: Settings, row: HardwareImport, done: int) -> None:
    row.done, row.updated_at = done, func.now()
    session.commit()
    announce(settings, row)


def pack_name(meta: dict | None, filename: str) -> str:
    name = (meta or {}).get("name")
    return name[:200] if isinstance(name, str) and name else f"file:{filename}"[:200]


def _version(meta: dict | None) -> str | None:
    version = (meta or {}).get("version")
    return version[:40] if isinstance(version, str) else None


# -- kinds ----------------------------------------------------------------


def pack_kinds(
    session: Session, package: Package
) -> tuple[dict[str, Kind], list[tuple[dict, dict]], list[str]]:
    """``(every kind rows may name, definitions to install, notes)``."""
    kinds = dict(app_kinds())
    notes: list[str] = []
    installed = {k.id: k for k in session.scalars(select(HardwareKindDef))}
    for row in installed.values():
        kinds[row.id] = Kind(row.definition, row.tables)
    install = []
    for data in package.kinds:
        data = safety.clean(data)
        if problem := definition_problem(data):
            name = data.get("id") if isinstance(data, dict) else None
            notes.append(f"kind {str(name)[:60]!r} {problem}: not used")
            continue
        have = installed.get(data["id"])
        if have is not None:
            if data == have.definition:
                continue
            if have.pack != pack_name(package.meta, ""):
                notes.append(f"kind {data['id']} is another pack's ({have.pack}): that one stays")
                continue
            if data.get("version", 1) <= have.version:
                notes.append(
                    f"kind {data['id']} differs without a newer version: the old one stays"
                )
                continue
            if problem := change_problem(have.definition, data):
                notes.append(f"the newer kind {data['id']} {problem}: the old one stays")
                continue
        kinds[data["id"]] = Kind(data, package.kind_tables)
        install.append((data, package.kind_tables))
    return kinds, install, notes


# -- read -----------------------------------------------------------------


def _rows(package: Package) -> Iterator[tuple]:
    for table in package.tables:
        known = {c.name: c for c in table.columns}
        for line, raw in enumerate(table.rows(), 1):
            yield table, known, line, safety.clean(raw)


def _row_key(table, raw: dict) -> str | None:
    values = [raw.get(k) for k in table.key]
    if not values or any(v in (None, "") for v in values):
        return None
    return json.dumps([str(v) for v in values])[:1000]


def read(session: Session, settings: Settings, row: HardwareImport, who: Who) -> None:
    package = readers.read(upload_path(settings, row.id), row.filename)
    try:
        kinds, _, notes = pack_kinds(session, package)
        reader = Reader(kinds, row.mapping, package.profile)
        cache = files.Cache(package, current_sync(settings).max_upload_bytes)
        pack = pack_name(package.meta, row.filename)
        stored = select(func.coalesce(func.max(HardwareImportRow.n), 0)).where(
            HardwareImportRow.import_id == row.id
        )
        done = session.scalar(stored)
        source = _rows(package)
        # The rows of a killed run are read past, which also tells the columns.
        for table, known, _, raw in islice(source, done):
            reader.read(table, known, raw)
        while batch := list(islice(source, READ_BATCH)):
            _compare_batch(session, row, who, reader, cache, pack, batch, done)
            done += len(batch)
            _progress(session, settings, row, done)
            session.refresh(row)
            if row.state != "reading":
                return
        row.pack = safety.clean(package.meta) | {"name": pack}
        row.notes = [*package.notes, *notes][:200]
        row.columns = reader.read_as
        row.state, row.total = "ready", done
        _progress(session, settings, row, done)
    finally:
        package.close()


def _compare_batch(session, row, who, reader, cache, pack, batch, done) -> None:
    reads = []
    for table, known, line, raw in batch:
        found = reader.read(table, known, raw)
        if candidate := found.candidate:
            candidate["files"], notes = cache.of_row(candidate["files"])
            found.notes += notes
            candidate["resource"] = table.name[:200]
            candidate["row_key"] = _row_key(table, raw)
            candidate["licenses"] = table.licenses if isinstance(table.licenses, list) else None
            candidate["sources"] = table.sources if isinstance(table.sources, list) else None
        reads.append((table, line, found))
    candidates = [r.candidate for _, _, r in reads if r.candidate]
    existing = compare.lookup(session, pack, candidates)
    stmt = select(HardwareImportRow.part_key, HardwareImportRow.maker_key).where(
        HardwareImportRow.import_id == row.id,
        any_of(
            HardwareImportRow.part_key,
            {c["key"] for c in candidates},
            HardwareImportRow.part_key.type,
        ),
    )
    seen = set(session.execute(stmt).tuples())
    parts = {key for key, _ in seen}
    for n, (table, line, found) in enumerate(reads, done + 1):
        entry = HardwareImportRow(
            import_id=row.id,
            n=n,
            resource=table.name[:200],
            line=line,
            kind=found.kind[:60],
            name=found.label[:300],
        )
        candidate = found.candidate
        if candidate is None:
            entry.status, entry.reason = "refused", found.reason
            session.add(entry)
            continue
        wanted = candidate["source"]
        maker = hardware.maker_key(wanted["brand"], wanted["part_number"]) if wanted else ""
        planned = compare.plan(existing, who, candidate)
        item, _ = compare.target(existing, candidate)
        entry.part_key, entry.maker_key = candidate["key"], maker
        entry.reason = "; ".join(found.notes)[:500] or None
        if item is None and candidate["key"] not in parts:
            entry.status = "new"
        elif item is None and (candidate["key"], maker) in seen:
            entry.status = "same"
            entry.reason = entry.reason or "the same part as an earlier row"
        elif item is None:
            entry.status = "changed"  # another maker of a part an earlier row adds
        else:
            entry.status = "changed" if compare.changes(planned) else "same"
        parts.add(candidate["key"])
        seen.add((candidate["key"], maker))
        entry.data = {"candidate": candidate, "plan": planned}
        session.add(entry)


# -- apply ----------------------------------------------------------------


def _install(session: Session, settings: Settings, row: HardwareImport, package: Package) -> None:
    """The pack's kinds, its descriptor, and what of it is only kept."""
    pack = row.pack["name"]
    for data, tables in pack_kinds(session, package)[1]:
        values = {"version": data.get("version", 1), "pack": pack}
        values |= {"definition": data, "tables": safety.clean(tables) or None}
        stmt = insert(HardwareKindDef).values(id=data["id"], **values)
        session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=values))
    kept, used = [], 0
    for resource in package.other:
        resource = safety.clean(resource)
        path = resource.get("path")
        if isinstance(path, str) and safety.path_problem(path) is None:
            stream = package.open_file(path)
            if stream is None:
                continue
            with stream:
                data = stream.read(safety.MAX_JSON + 1)
            used += len(data)
            if len(data) > safety.MAX_JSON or used > 4 * safety.MAX_JSON:
                continue  # too large to keep
            resource = {**resource, "part:kept": base64.b64encode(data).decode()}
        elif path is not None:
            continue
        kept.append(resource)
    descriptor = {**row.pack, "resources": kept}
    values = {"version": _version(row.pack), "descriptor": descriptor, "updated_at": func.now()}
    stmt = insert(HardwarePack).values(name=pack, **values)
    session.execute(stmt.on_conflict_do_update(index_elements=["name"], set_=values))


def apply(session: Session, settings: Settings, row: HardwareImport, who: Who) -> None:
    package = readers.read(upload_path(settings, row.id), row.filename)
    options = row.options or {}
    try:
        _install(session, settings, row, package)
        session.commit()
        _convert_pending(session, row)
        waiting = (
            HardwareImportRow.import_id == row.id,
            HardwareImportRow.picked,
            ~HardwareImportRow.applied,
        )
        done = row.done
        while True:
            stmt = select(HardwareImportRow).where(*waiting).order_by(HardwareImportRow.n)
            batch = list(session.scalars(stmt.limit(APPLY_BATCH)))
            if not batch:
                break
            with tempfile.TemporaryDirectory(dir=folder(settings)) as tmp:
                spooled = _extract(session, settings, package, batch, Path(tmp))
                changed, convert = _apply_batch(
                    session, settings, row, who, batch, spooled, options
                )
                done += len(batch)
                _progress(session, settings, row, done)
            if changed:
                payload = {"type": "hardware.updated", "ids": sorted(changed)}
                events.publish_event_sync(settings.redis_url, payload)
            if options.get("stock"):
                payload = {"type": "hardware_stock.updated", "user_id": who.user_id}
                events.publish_event_sync(settings.redis_url, payload)
            _convert(convert)
            session.refresh(row)
            if row.state != "applying":
                return
        row.state = "done"
        _progress(session, settings, row, done)
    finally:
        package.close()


def _convert(jobs: list[tuple[int, int, str]]) -> None:
    from app.tasks.assembly_views import convert_hardware_cad

    for args in jobs:
        try:
            convert_hardware_cad.apply_async(args=list(args))
        except Exception:
            logger.warning("could not queue a CAD conversion", exc_info=True)


def _convert_pending(session: Session, row: HardwareImport) -> None:
    """Conversions a killed run committed but may not have queued."""
    stmt = select(HardwareImportRow.made).where(
        HardwareImportRow.import_id == row.id, HardwareImportRow.applied
    )
    ids = [i for made in session.scalars(stmt) if made for i in made.get("files", ())]
    if ids:
        stmt = select(HardwareFile).where(
            any_of(HardwareFile.id, ids), HardwareFile.cad_state == "pending"
        )
        _convert([(f.hardware_id, f.id, f.blob_hash) for f in session.scalars(stmt)])


def _extract(session, settings, package, batch, tmp: Path) -> dict[str, Path]:
    """The files the batch adds, unpacked outside any lock: ``{hash: path}``."""
    out: dict[str, Path] = {}
    limit = current_sync(settings).max_upload_bytes
    for row in batch:
        if not row.data:
            continue
        names = set(row.data["plan"]["files"])
        for f in row.data["candidate"]["files"]:
            if f["name"] not in names or f["hash"] in out:
                continue
            dest = tmp / f["hash"]
            with dest.open("wb") as sink:
                found = files.read(package, f["path"], limit, sink)
            if found.get("hash") == f["hash"]:
                out[f["hash"]] = dest
    return out


def _apply_batch(session, settings, job, who, batch, spooled, options):
    pack = job.pack["name"]
    candidates = [r.data["candidate"] for r in batch if r.data]
    found = compare.lookup(session, pack, candidates, lock=True)
    changed: set[int] = set()
    touched: dict[int, HardwareItem] = {}
    convert: list[tuple[int, int, str]] = []
    for row in batch:
        row.applied = True
        if not row.data:
            continue
        try:
            with session.begin_nested():
                made, item = _apply_row(session, settings, job, who, found, row, spooled, options)
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("could not apply row %s of import %s", row.n, job.id, exc_info=True)
            row.status, row.reason = "refused", f"could not be saved ({type(exc).__name__})"
            found = compare.lookup(session, pack, candidates, lock=True)
            continue
        row.made = made
        if made.get("entry") or made.get("source") or made.get("files") or made.get("filled"):
            changed.add(item.id)
        touched[item.id] = item
        convert += made.pop("convert", [])
    session.flush()
    if changed:
        stmt = select(HardwareSource).where(any_of(HardwareSource.hardware_id, changed))
        makers: dict[int, list[str]] = {}
        for s in session.scalars(stmt.order_by(HardwareSource.id)):
            makers.setdefault(s.hardware_id, []).extend((s.brand, s.part_number))
        for i in changed:
            item = touched[i]
            columns = hardware_search.columns(
                item.category, item.spec, item.name, item.standard, makers.get(i, [])
            )
            for name, value in columns.items():
                setattr(item, name, value)
            item.updated_at = func.now()
    return changed, convert


def _apply_row(session, settings, job, who, found, row, spooled, options):
    """Only what the preview planned, and only where it still holds."""
    candidate, planned = row.data["candidate"], row.data["plan"]
    made: dict = {"files": [], "convert": []}
    item, source = compare.target(found, candidate)
    if item is None:
        item = HardwareItem(
            **{k: candidate[k] for k in ("category", "spec", "key", "name", "standard")},
            pack_kind=candidate["pack_kind"],
            notes=candidate["notes"],
            created_by_user_id=who.user_id,
            added_by_ai=job.by_ai,
            sources=[],
            **hardware_search.columns(
                candidate["category"], candidate["spec"], candidate["name"], candidate["standard"]
            ),
        )
        session.add(item)
        session.flush()
        made["entry"] = item.id
    wanted = candidate["source"]
    if wanted and source is None:
        source = HardwareSource(
            hardware_id=item.id,
            maker_key=hardware.maker_key(wanted["brand"], wanted["part_number"]),
            created_by_user_id=who.user_id,
            **wanted,
        )
        session.add(source)
        item.sources.append(source)
        session.flush()
        made["source"] = source.id
    fill = [("notes", item, candidate["notes"])]
    if source is not None and wanted:
        fill += [
            ("maker_notes" if n == "notes" else n, source, wanted[n])
            for n in ("part_number", "hole_mm", "url", "notes")
        ]
    for name, holder, value in fill:
        attribute = "notes" if name == "maker_notes" else name
        empty = name in planned["fill"] and getattr(holder, attribute) in (None, "")
        if empty and who.may_edit(holder):
            setattr(holder, attribute, value)
            made["filled"] = True
    pack = job.pack["name"]
    for f in candidate["files"]:
        if f["name"] in planned["files"] and f["hash"] in spooled:
            _add_file(session, settings, who, pack, item, source, f, spooled[f["hash"]], made)
    values = {
        "version": _version(job.pack),
        "resource": candidate["resource"],
        "row_key": candidate["row_key"],
        "licenses": candidate["licenses"],
        "sources": candidate["sources"],
        "extra": candidate["extra"] or None,
    }
    stmt = insert(HardwarePackEntry).values(
        hardware_id=item.id, source_id=source.id if source else None, pack=pack, **values
    )
    # Only packs: a plain list is nobody's to credit.
    if not pack.startswith("file:") or candidate["extra"]:
        session.execute(
            stmt.on_conflict_do_update(constraint="uq_hardware_pack_entries", set_=values)
        )
    if options.get("stock") and candidate["quantity"]:
        _add_stock(session, who, item.id, source.id if source else None, candidate["quantity"])
    made["hardware_id"] = item.id
    found.by_key.setdefault(item.key, item)
    if address := compare.address(candidate):
        found.by_address.setdefault(address, (item, source.id if source else None))
    return made, item


def _add_stock(session, who, hardware_id, source_id, quantity) -> None:
    """Only where the person has none yet: an amount is never changed."""
    have = select(HardwareStock.id).where(
        HardwareStock.user_id == who.user_id,
        HardwareStock.hardware_id == hardware_id,
        HardwareStock.source_id.is_not_distinct_from(source_id),
    )
    if session.scalar(have.limit(1)) is None:
        session.add(
            HardwareStock(
                user_id=who.user_id,
                hardware_id=hardware_id,
                source_id=source_id,
                quantity=quantity,
            )
        )
        session.flush()


def _add_file(session, settings, who, pack, item, source, f, spooled: Path, made) -> None:
    holder = compare.holder_of(f, item, source, item.cad_file_id is not None)
    if holder is None or not who.may_edit(holder):
        return
    source_id = None if holder is item else holder.id
    where = select(HardwareFile.id).where(
        HardwareFile.hardware_id == item.id,
        HardwareFile.source_id.is_not_distinct_from(source_id),
        (HardwareFile.name == f["name"]) | (HardwareFile.blob_hash == f["hash"]),
    )
    if session.scalar(where.limit(1)) is not None:
        return
    kind, fmt = layout.infer_blob_kind_format(f["name"])
    values = {"hash": f["hash"], "size": f["size"], "kind": kind, "format": fmt}
    session.execute(insert(Blob).values(**values).on_conflict_do_nothing())
    # held until the commit, so that the sweep cannot take it
    kept_as = session.scalar(
        select(Blob.format).where(Blob.hash == f["hash"]).with_for_update(read=True, key_share=True)
    )
    dest = cad.source_path(settings, f["hash"], kept_as.value)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.import")
    shutil.copyfile(spooled, tmp)
    tmp.replace(dest)
    file = HardwareFile(
        hardware_id=item.id,
        source_id=source_id,
        name=f["name"],
        blob_hash=f["hash"],
        size=f["size"],
        kind=f["kind"],
        added_by_user_id=who.user_id,
    )
    session.add(file)
    session.flush()
    session.add(
        HardwarePackFile(file_id=file.id, pack=pack, licenses=f["licenses"], pose=f["pose"])
    )
    made["files"].append(file.id)
    if f["draw"] and holder.cad_file_id is None:
        holder.cad_file_id, holder.cad_name = file.id, file.name
        holder.cad_by_user_id, holder.cad_state = who.user_id, "pending"
        file.cad_state = "pending"
        made["convert"].append((item.id, file.id, f["hash"]))


# -- undo -----------------------------------------------------------------


def _used(session: Session, hardware_id: int, source_id: int | None = None) -> bool:
    of = {"hardware_id": hardware_id} if source_id is None else {"source_id": source_id}
    stock = HardwareStock.hardware_id == hardware_id
    if source_id is not None:
        stock = HardwareStock.source_id == source_id
    tests = [
        select(HardwareStock.id).where(stock),
        select(RevisionGuide.id).where(RevisionGuide.doc["items"].contains([of])),
    ]
    if source_id is None:
        tests.append(select(ProjectItem.id).where(ProjectItem.hardware_id == hardware_id))
    return any(session.scalar(t.limit(1)) is not None for t in tests)


def undo(session: Session, settings: Settings, row: HardwareImport, who: Who) -> None:
    """Takes away the entries and makers this import added that nothing uses."""
    waiting = (
        HardwareImportRow.import_id == row.id,
        HardwareImportRow.applied,
        HardwareImportRow.made.is_not(None),
    )
    done = row.done
    while True:
        stmt = select(HardwareImportRow).where(*waiting).order_by(HardwareImportRow.n.desc())
        batch = list(session.scalars(stmt.limit(APPLY_BATCH)))
        if not batch:
            break
        changed: set[int] = set()
        for one in batch:
            made, one.made = one.made or {}, None
            for key, model in (("entry", HardwareItem), ("source", HardwareSource)):
                if not (made_id := made.get(key)):
                    continue
                target = session.get(model, made_id, with_for_update=True, populate_existing=True)
                if target is None:
                    continue
                if key == "source" and _used(session, target.hardware_id, target.id):
                    continue
                if key == "entry" and _used(session, target.id):
                    continue
                hardware_id = target.id if key == "entry" else target.hardware_id
                session.delete(target)
                session.flush()
                changed.add(hardware_id)
        done += len(batch)
        _progress(session, settings, row, done)
        if changed:
            payload = {"type": "hardware.updated", "ids": sorted(changed)}
            events.publish_event_sync(settings.redis_url, payload)
        session.refresh(row)
        if row.state != "undoing":
            return
    row.state = "undone"
    _progress(session, settings, row, done)


def forget(session: Session, settings: Settings, import_id: int) -> None:
    session.execute(delete(HardwareImport).where(HardwareImport.id == import_id))
    upload_path(settings, import_id).unlink(missing_ok=True)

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
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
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
from app.services.hardware_import import compare, files, guess, readers, safety
from app.services.hardware_import.compare import Who, any_of
from app.services.hardware_import.differences import take as _take
from app.services.hardware_import.differences import untake
from app.services.hardware_import.kinds import Kind, app_kinds, change_problem, definition_problem
from app.services.hardware_import.package import Package
from app.services.hardware_import.rows import Reader
from app.services.server_config import current_sync

logger = logging.getLogger(__name__)

READ_BATCH = 500
APPLY_BATCH = 100
_BATCH_LOCK = 0x4857504B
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
        guessed: dict[str, str] = {}
        said = set((row.mapping or {}).get("columns") or ())
        for table in package.tables:
            if table.guess:
                first = (safety.clean(r) for r in islice(table.rows(), guess.SAMPLE))
                guessed |= guess.columns(first, kinds, said)
        reader = Reader(kinds, row.mapping, package.profile, guessed)
        cache = files.Cache(package, current_sync(settings).max_upload_bytes)
        pack = pack_name(package.meta, row.filename)
        stored = select(func.coalesce(func.max(HardwareImportRow.n), 0)).where(
            HardwareImportRow.import_id == row.id
        )
        done = session.scalar(stored)
        source = _rows(package)
        # The rows of a killed run are read past, which also tells the columns.
        samples: dict[str, list[str]] = {}
        for table, known, _, raw in islice(source, done):
            _sample(samples, raw)
            reader.read(table, known, raw)
        while batch := list(islice(source, READ_BATCH)):
            for *_, raw in batch:
                _sample(samples, raw)
            _compare_batch(session, row, who, reader, cache, pack, batch, done)
            done += len(batch)
            _progress(session, settings, row, done)
            session.refresh(row)
            if row.state != "reading":
                return
        row.pack = safety.clean(package.meta) | {"name": pack}
        row.notes = [*package.notes, *notes][:200]
        row.columns, row.samples, row.guessed = reader.read_as, samples, guessed or None
        row.state, row.total = "ready", done
        _progress(session, settings, row, done)
    finally:
        package.close()


def _sample(samples: dict[str, list[str]], raw: dict) -> None:
    """The first values of each column, to match it by."""
    for name, value in raw.items():
        if value not in (None, ""):
            have = samples.setdefault(name, [])
            if len(have) < 3:
                have.append(str(value)[:200])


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
    existing = compare.lookup(session, pack, candidates, who.user_id)
    stmt = select(HardwareImportRow.part_key, HardwareImportRow.maker_key).where(
        HardwareImportRow.import_id == row.id,
        any_of(
            HardwareImportRow.part_key,
            {c["key"] for c in candidates},
            HardwareImportRow.part_key.type,
        ),
    )
    seen = set(session.execute(stmt).tuples())
    ids = {i.id for i in existing.by_key.values()} | {i.id for i, _ in existing.by_address.values()}
    mine = select(HardwareStock.hardware_id, HardwareStock.source_id).where(
        HardwareStock.user_id == who.user_id, any_of(HardwareStock.hardware_id, ids)
    )
    stocked = set(session.execute(mine).tuples())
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
        item, source = compare.target(existing, candidate)
        adds = bool(planned["source"] or planned["fill"] or planned["files"])
        first = (candidate["key"], maker) not in seen
        entry.part_key, entry.maker_key = candidate["key"], maker
        entry.reason = "; ".join(found.notes)[:500] or None
        if item is None and candidate["key"] not in parts:
            entry.status = "new"
        elif item is None and not first:
            entry.status = "same"
            entry.reason = entry.reason or "the same part as an earlier row"
        elif item is None:
            entry.status, entry.adds = "adds", True  # a maker of a part an earlier row adds
        else:
            entry.adds = adds
            entry.status = "differs" if planned["differences"] else "adds" if adds else "same"
            if entry.status == "same" and candidate["quantity"] and first:
                new_maker = candidate["source"] and source is None
                have = (item.id, source.id if source else None)
                entry.stocks = not new_maker and have not in stocked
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
        _batch_lock(session)
        _install(session, settings, row, package)
        session.commit()
        _convert_pending(session, row)
        waiting = (
            HardwareImportRow.import_id == row.id,
            HardwareImportRow.picked,
            ~HardwareImportRow.applied | HardwareImportRow.take,
        )
        done, last = row.done, 0
        while True:
            # from the last one on: rows already applied are not looked through again
            stmt = select(HardwareImportRow).where(*waiting, HardwareImportRow.n > last)
            batch = list(session.scalars(stmt.order_by(HardwareImportRow.n).limit(APPLY_BATCH)))
            if not batch:
                break
            last = batch[-1].n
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


def _batch_lock(session: Session) -> None:
    """One batch writes to the catalogue at a time, until it commits: two imports
    of the same parts then neither deadlock nor add one twice."""
    session.execute(select(func.pg_advisory_xact_lock(_BATCH_LOCK)))


def _convert(jobs: list[tuple[int, int, str]]) -> None:
    from app.tasks.assembly_views import convert_hardware_cad

    for args in jobs:
        try:
            convert_hardware_cad.apply_async(args=list(args))
        except Exception:
            logger.warning("could not queue a CAD conversion", exc_info=True)


def _convert_pending(session: Session, row: HardwareImport) -> None:
    """Conversions a killed run committed but may not have queued."""
    stmt = select(HardwareImportRow.made["files"]).where(
        HardwareImportRow.import_id == row.id, HardwareImportRow.applied
    )
    ids = [i for files_ in session.scalars(stmt) if files_ for i in files_]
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
        if row.take:
            names |= {k[5:] for k in row.data["plan"]["differences"] if k.startswith("file ")}
        for f in row.data["candidate"]["files"]:
            if f["name"] not in names or f.get("hash") is None or f["hash"] in out:
                continue
            dest = tmp / f["hash"]
            with dest.open("wb") as sink:
                found = files.read(package, f["path"], limit, sink)
            if found.get("hash") == f["hash"]:
                out[f["hash"]] = dest
    return out


def _apply_batch(session, settings, job, who, batch, spooled, options):
    """All rows together; if one of them cannot be saved, one by one."""
    _batch_lock(session)
    pack = job.pack["name"]
    candidates = [r.data["candidate"] for r in batch if r.data]
    rows = [r for r in batch if r.data]

    def attempt(some):
        found = compare.lookup(session, pack, candidates, who.user_id, lock=True)
        with session.begin_nested():
            return _apply_rows(session, settings, job, who, found, some, spooled, options)

    changed: set[int] = set()
    convert: list[tuple[int, int, str]] = []
    try:
        changed, convert = attempt(rows) if rows else (changed, convert)
    except (SQLAlchemyError, OSError):
        logger.warning("applying a batch of import %s row by row", job.id, exc_info=True)
        for row in rows:
            for left in (2, 1, 0):
                try:
                    more, jobs = attempt([row])
                except IntegrityError:  # added by hand meanwhile: look again
                    if left:
                        continue
                    _not_saved(row, "IntegrityError")
                except (SQLAlchemyError, OSError) as exc:
                    logger.warning("row %s of import %s", row.n, job.id, exc_info=True)
                    _not_saved(row, type(exc).__name__)
                else:
                    changed |= more
                    convert += jobs
                break
    for row in batch:
        row.applied, row.take = True, False
    session.flush()
    return changed, convert


def _not_saved(row: HardwareImportRow, why: str) -> None:
    if not row.applied:
        row.status = "refused"
    row.reason = f"could not be saved ({why})"


def _apply_rows(session, settings, job, who, found, rows, spooled, options):
    """Only what the preview planned, and only where it still holds. In steps over
    all the rows, so that the database is written to in bulk."""
    pack = job.pack["name"]
    made: dict[int, dict] = {r.n: {"files": [], "convert": []} for r in rows}
    of: dict[int, list] = {}  # n: [item, source]
    fresh: list[tuple[int, HardwareItem]] = []
    changed: set[int] = set()
    touched: dict[int, HardwareItem] = {}
    reindex: set[int] = set()

    for row in rows:
        candidate = row.data["candidate"]
        item, _ = compare.target(found, candidate)
        if item is None:
            # the search words with the row's maker, so that it is written once
            maker = candidate["source"] or {}
            item = HardwareItem(
                **{k: candidate[k] for k in ("category", "spec", "key", "name", "standard")},
                pack_kind=candidate["pack_kind"],
                notes=candidate["notes"],
                created_by_user_id=who.user_id,
                added_by_ai=job.by_ai,
                sources=[],
                **hardware_search.columns(
                    candidate["category"],
                    candidate["spec"],
                    candidate["name"],
                    candidate["standard"],
                    [maker.get("brand"), maker.get("part_number")] if maker else [],
                ),
            )
            session.add(item)
            found.by_key[item.key] = item
            fresh.append((row.n, item))
        of[row.n] = [item, None]
        if address := compare.address(candidate):
            found.by_address.setdefault(address, (item, None))
    session.flush()
    new_ids = set()
    for n, item in fresh:
        made[n]["entry"] = item.id
        new_ids.add(item.id)
        changed.add(item.id)
        touched[item.id] = item

    added: list[tuple[int, HardwareSource]] = []
    for row in rows:
        candidate = row.data["candidate"]
        item = of[row.n][0]
        _, source = compare.target(found, candidate)
        wanted = candidate["source"]
        if wanted and source is None:
            source = HardwareSource(
                hardware_id=item.id,
                maker_key=hardware.maker_key(wanted["brand"], wanted["part_number"]),
                created_by_user_id=who.user_id,
                **wanted,
            )
            item.sources.append(source)
            added.append((row.n, source))
        of[row.n][1] = source
    session.flush()
    for n, source in added:
        made[n]["source"] = source.id
        item = of[n][0]
        if item.id not in new_ids or len(item.sources) > 1:
            reindex.add(item.id)
        touched[item.id] = item

    entries: dict[tuple, dict] = {}
    for row in rows:
        candidate, planned = row.data["candidate"], row.data["plan"]
        item, source = of[row.n]
        this, wanted = made[row.n], candidate["source"]
        if row.take:
            _take(session, settings, who, pack, found, row, item, source, spooled, this)
            if this.get("taken"):
                reindex.add(item.id)
                touched[item.id] = item
        fill = [("notes", item, candidate["notes"])]
        if source is not None and wanted:
            fill += [
                ("maker_notes" if f == "notes" else f, source, wanted[f])
                for f in ("part_number", "hole_mm", "url", "notes")
            ]
        for name, holder, value in fill:
            attribute = "notes" if name == "maker_notes" else name
            empty = name in planned["fill"] and getattr(holder, attribute) in (None, "")
            if empty and who.may_edit(holder):
                setattr(holder, attribute, value)
                reindex.add(item.id)
                touched[item.id] = item
        for f in candidate["files"]:
            if f["name"] in planned["files"] and f.get("hash") in spooled:
                holder = compare.holder_of(f, item, source, item.cad_file_id is not None)
                if holder is not None and who.may_edit(holder):
                    _add_file(session, settings, who, pack, item, holder, f, spooled, this)
                    changed.add(item.id)
                    touched[item.id] = item
        # Only packs: a plain list is nobody's to credit.
        if not pack.startswith("file:") or candidate["extra"]:
            source_id = source.id if source else None
            entries[item.id, source_id] = {
                "hardware_id": item.id,
                "source_id": source_id,
                "pack": pack,
                "version": _version(job.pack),
                "resource": candidate["resource"],
                "row_key": candidate["row_key"],
                "licenses": candidate["licenses"],
                "sources": candidate["sources"],
                "extra": candidate["extra"] or None,
            }
    if entries:
        stmt = insert(HardwarePackEntry)
        named = ("version", "resource", "row_key", "licenses", "sources", "extra")
        stmt = stmt.on_conflict_do_update(
            constraint="uq_hardware_pack_entries",
            set_={k: stmt.excluded[k] for k in named},
        )
        session.execute(stmt, list(entries.values()))
    if options.get("stock"):
        _add_stock(session, who, rows, of)

    changed |= reindex
    if reindex:
        stmt = select(HardwareSource).where(any_of(HardwareSource.hardware_id, reindex))
        makers: dict[int, list[str]] = {}
        for s in session.scalars(stmt.order_by(HardwareSource.id)):
            makers.setdefault(s.hardware_id, []).extend((s.brand, s.part_number))
        for i in reindex:
            item = touched[i]
            columns = hardware_search.columns(
                item.category, item.spec, item.name, item.standard, makers.get(i, [])
            )
            for name, value in columns.items():
                setattr(item, name, value)
    now = datetime.now(UTC)  # a value, not an expression: written in one go
    for i in reindex - new_ids:
        touched[i].updated_at = now

    convert = []
    for row in rows:
        this = made[row.n]
        convert += this.pop("convert")
        this["hardware_id"] = of[row.n][0].id
        row.made = _merged(row.made, this)
        row.applied, row.take = True, False  # written in one go with what was made
    session.flush()
    return changed, convert


def _merged(before: dict | None, more: dict) -> dict:
    """A row applied again (differences ticked later) keeps what it did first."""
    if not before:
        return more
    out = {**more, **before}
    for key in ("files", "taken"):
        out[key] = [*before.get(key, ()), *more.get(key, ())]
    return out


def _add_stock(session, who, rows, of) -> None:
    """Only where the person has none yet: an amount is never changed."""
    wanted: dict[tuple, int] = {}
    for row in rows:
        if quantity := row.data["candidate"]["quantity"]:
            item, source = of[row.n]
            wanted.setdefault((item.id, source.id if source else None), quantity)
    if not wanted:
        return
    have = select(HardwareStock.hardware_id, HardwareStock.source_id).where(
        HardwareStock.user_id == who.user_id,
        any_of(HardwareStock.hardware_id, {i for i, _ in wanted}),
    )
    have = set(session.execute(have).tuples())
    session.add_all(
        HardwareStock(user_id=who.user_id, hardware_id=i, source_id=source_id, quantity=quantity)
        for (i, source_id), quantity in wanted.items()
        if (i, source_id) not in have
    )


# -- files ----------------------------------------------------------------


def _keep_blob(session, settings, f, spooled: Path) -> None:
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


def _add_file(session, settings, who, pack, item, holder, f, spooled, made) -> None:
    source_id = None if holder is item else holder.id
    where = select(HardwareFile.id).where(
        HardwareFile.hardware_id == item.id,
        HardwareFile.source_id.is_not_distinct_from(source_id),
        (HardwareFile.name == f["name"]) | (HardwareFile.blob_hash == f["hash"]),
    )
    if session.scalar(where.limit(1)) is not None:
        return
    _keep_blob(session, settings, f, spooled[f["hash"]])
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
    done, last = row.done, None
    while True:
        stmt = select(HardwareImportRow).where(*waiting).order_by(HardwareImportRow.n.desc())
        if last is not None:
            stmt = stmt.where(HardwareImportRow.n < last)
        batch = list(session.scalars(stmt.limit(APPLY_BATCH)))
        if not batch:
            break
        last = batch[-1].n
        _batch_lock(session)
        changed: set[int] = set()
        for one in batch:
            made, one.made = one.made or {}, None
            if taken := made.get("taken"):
                kept = untake(session, taken, one.data)
                changed.add(made["hardware_id"])
                one.data = {**one.data, "taken": [], "blocked": kept}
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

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
from decimal import Decimal
from itertools import islice
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import array, insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    Blob,
    Group,
    GroupMember,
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
    User,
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
from app.services.hardware_import.safety import PackError
from app.services.permissions import effective_perms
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
    session: Session, package: Package, pack: str
) -> tuple[dict[str, Kind], list[tuple[dict, dict]], list[str], set[str]]:
    """``(every kind rows may name, definitions to install, notes, the pack's
    own)``: only those of its own are told by their words in free text."""
    kinds = dict(app_kinds())
    notes: list[str] = []
    own: set[str] = set()
    installed = {}
    for row in session.scalars(select(HardwareKindDef).order_by(HardwareKindDef.id)):
        if problem := definition_problem(row.definition, row.tables):
            notes.append(f"the installed kind {row.id} {problem}: not used")
            continue
        installed[row.id] = row
        kinds[row.id] = Kind(row.definition, row.tables)
        if row.pack == pack:
            own.add(row.id)
    install = []
    for data in package.kinds:
        data = safety.clean(data)
        if problem := definition_problem(data, package.kind_tables):
            name = data.get("id") if isinstance(data, dict) else None
            notes.append(f"kind {str(name)[:60]!r} {problem}: not used")
            continue
        own.add(data["id"])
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
    return kinds, install, notes, own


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
        pack = pack_name(package.meta, row.filename)
        kinds, _, notes, own = pack_kinds(session, package, pack)
        usable = {k: v for k, v in kinds.items() if ":" not in k or k in own}
        guessed: dict[str, str] = {}
        said = set((row.mapping or {}).get("columns") or ())
        for table in package.tables:
            if table.guess:
                first = (safety.clean(r) for r in islice(table.rows(), guess.SAMPLE))
                guessed |= guess.columns(first, usable, said)
        reader = Reader(kinds, row.mapping, package.profile, guessed, own)
        cache = files.Cache(package, current_sync(settings).max_upload_bytes)
        stored = select(func.coalesce(func.max(HardwareImportRow.n), 0)).where(
            HardwareImportRow.import_id == row.id
        )
        done = session.scalar(stored)
        source = _rows(package)
        # The rows of a killed run are read past, which also tells the columns.
        samples: dict[str, list[str]] = {}
        keys: set[tuple] = set()  # the primary keys seen: each names one row
        for table, known, _, raw in islice(source, done):
            _sample(samples, raw)
            _repeats(keys, table, raw)
            reader.read(table, known, raw)
        while batch := list(islice(source, READ_BATCH)):
            for *_, raw in batch:
                _sample(samples, raw)
            _compare_batch(session, row, who, reader, cache, pack, batch, done, keys)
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


def _repeats(keys: set, table, raw: dict) -> str | None:
    """The row's primary key, when an earlier row of the table has it."""
    if (key := _row_key(table, raw)) is None:
        return None
    if (table.name, key) in keys:
        return key
    keys.add((table.name, key))
    return None


def _compare_batch(session, row, who, reader, cache, pack, batch, done, keys) -> None:
    reads = []
    for table, known, line, raw in batch:
        repeated = _repeats(keys, table, raw)
        found = reader.read(table, known, raw)
        if repeated and found.candidate:
            said = ", ".join(json.loads(repeated))[:80]
            found.candidate, found.reason = None, f"an earlier row has the key {said!r} too"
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
    stmt = select(
        HardwareImportRow.part_key,
        HardwareImportRow.maker_key,
        HardwareImportRow.data[("candidate", "standard")].astext,
    ).where(
        HardwareImportRow.import_id == row.id,
        any_of(
            HardwareImportRow.part_key,
            {c["key"] for c in candidates},
            HardwareImportRow.part_key.type,
        ),
    )
    seen: set[tuple] = set()
    standard_of: dict[str, str | None] = {}  # part: what its first row has
    for key, maker, standard in session.execute(stmt.order_by(HardwareImportRow.n)):
        seen.add((key, maker))
        standard_of.setdefault(key, standard)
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
        found.notes += planned.get("notes", [])
        item, source = compare.target(existing, candidate)
        adds = bool(planned["source"] or planned["fill"] or planned["files"])
        first = (candidate["key"], maker) not in seen
        entry.part_key, entry.maker_key = candidate["key"], maker
        if candidate["quantity"] and not first:
            found.notes.append("the same part as an earlier row: their amounts add up")
        earlier = standard_of.setdefault(candidate["key"], candidate["standard"])
        said = candidate["stated_standard"]
        if said and not compare.same_standard(earlier, said):
            found.notes.append(
                f"an earlier row of this part has standard {earlier or 'none'}, not {said}"
            )
        entry.reason = "; ".join(found.notes)[:500] or None
        if item is None and candidate["key"] not in parts:
            entry.status = "new"
        elif item is None and not first:
            entry.status = "same"
            entry.reason = entry.reason or "the same part as an earlier row"
            entry.stocks = False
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
    for data, tables in pack_kinds(session, package, pack)[1]:
        values = {"version": data.get("version", 1), "pack": pack}
        values |= {"definition": data, "tables": safety.clean(tables) or None}
        stmt = insert(HardwareKindDef).values(id=data["id"], **values)
        session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=values))
    kept, used = [], 0
    for resource in package.other:
        resource = safety.clean(resource)
        resource.pop("part:kept", None)  # the app's own note of what it keeps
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
    now = datetime.now(UTC)
    before = session.get(HardwarePack, pack, with_for_update=True, populate_existing=True)
    session.refresh(row, with_for_update=True)
    options = dict(row.options or {})
    # for undo: the note as the first apply found it, and when this one wrote it
    options.setdefault("pack_before", _note(before))
    row.options = options | {"pack_wrote": now.isoformat()}
    values = {"version": _version(row.pack), "descriptor": descriptor, "updated_at": now}
    stmt = insert(HardwarePack).values(name=pack, **values)
    session.execute(stmt.on_conflict_do_update(index_elements=["name"], set_=values))


def _note(pack: HardwarePack | None) -> dict | None:
    if pack is None:
        return None
    fields = {"version": pack.version, "descriptor": pack.descriptor}
    return fields | {"updated_at": pack.updated_at.astimezone(UTC).isoformat()}


def _take_back_note(session: Session, row: HardwareImport) -> None:
    """The pack's note as it was before this import. Where a later one has
    written it since, that one goes back to what this one found."""
    options = row.options or {}
    wrote = options.get("pack_wrote")
    if wrote is None or any(_report(row)["kept"][k] for k in ("entries", "makers")):
        return
    name, before = row.pack["name"], options.get("pack_before")
    note = session.get(HardwarePack, name, with_for_update=True, populate_existing=True)
    if note is not None and note.updated_at == datetime.fromisoformat(wrote):
        if before is None:
            session.delete(note)
        else:
            note.version, note.descriptor = before["version"], before["descriptor"]
            note.updated_at = datetime.fromisoformat(before["updated_at"])
        return
    later = select(HardwareImport).where(
        HardwareImport.pack["name"].astext == name,
        HardwareImport.options[("pack_before", "updated_at")].astext == wrote,
    )
    for other in session.scalars(later.with_for_update()):
        other.options = {**other.options, "pack_before": before}


def check_allowed(session: Session, user_id: int) -> None:
    """The worker writes for a person only while they may still do it themselves."""
    user = session.get(User, user_id, populate_existing=True)
    stmt = select(Group).join(GroupMember).where(GroupMember.user_id == user_id)
    groups = list(session.scalars(stmt))
    if user is None or not user.is_active or "inventory:write" not in effective_perms(user, groups):
        raise PackError("your account may no longer add hardware")


def _run_of(row: HardwareImport) -> int:
    return (row.options or {}).get("run", 0)


def apply(session: Session, settings: Settings, row: HardwareImport, who: Who) -> None:
    package = readers.read(upload_path(settings, row.id), row.filename)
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
        options, number = row.options or {}, _run_of(row)
        done, last = row.done, 0
        while True:
            # from the last one on: rows already applied are not looked through again
            stmt = select(HardwareImportRow).where(*waiting, HardwareImportRow.n > last)
            batch = list(session.scalars(stmt.order_by(HardwareImportRow.n).limit(APPLY_BATCH)))
            if not batch:
                _batch_lock(session)
                session.refresh(row, with_for_update=True)
                if row.state != "applying":
                    return
                if _run_of(row) == number:
                    break
            else:
                check_allowed(session, who.user_id)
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
                if convert:
                    _convert(row.id)
                session.refresh(row)
                if row.state != "applying":
                    return
            if _run_of(row) != number:  # other rows are ticked now: from the first
                options, number, last = row.options or {}, _run_of(row), 0
                counted = (
                    select(func.count())
                    .select_from(HardwareImportRow)
                    .where(
                        HardwareImportRow.import_id == row.id,
                        HardwareImportRow.picked,
                        HardwareImportRow.applied,
                        ~HardwareImportRow.take,
                    )
                )
                done = session.scalar(counted)
        row.state = "done"
        _progress(session, settings, row, done)
    finally:
        package.close()


def _batch_lock(session: Session) -> None:
    """One batch writes to the catalogue at a time, until it commits: two imports
    of the same parts then neither deadlock nor add one twice."""
    session.execute(select(func.pg_advisory_xact_lock(_BATCH_LOCK)))


def _convert(import_id: int) -> None:
    from app.tasks.assembly_views import queue_import_cad

    queue_import_cad(import_id)


def _convert_pending(session: Session, row: HardwareImport) -> None:
    """Conversions a killed run committed but may not have queued."""
    stmt = (
        select(HardwareFile.id)
        .join(HardwarePackFile, HardwarePackFile.file_id == HardwareFile.id)
        .where(HardwarePackFile.import_id == row.id, HardwareFile.cad_state == "pending")
    )
    if session.scalar(stmt.limit(1)) is not None:
        _convert(row.id)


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
                import_id=job.id,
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
                import_id=job.id,
                **wanted,
            )
            item.sources.append(source)
            added.append((row.n, source))
        of[row.n][1] = source
    # someone else's import names what an import made: theirs to rely on too
    for item, source in of.values():
        for holder in (item, source):
            if holder is None or holder.import_id in (None, job.id):
                continue
            if holder.created_by_user_id != who.user_id:
                holder.changed = True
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
            if _fill_credit(who, found, item, source, f, planned, this):
                changed.add(item.id)
                touched[item.id] = item
            if f["name"] in planned["files"] and f.get("hash") in spooled:
                holder = compare.holder_of(f, item, source, item.cad_file_id is not None)
                if holder is not None and who.may_edit(holder):
                    _add_file(session, settings, who, job, item, holder, f, spooled, this)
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
        _add_stock(session, who, job, [r for r in rows if not r.applied], of)

    changed |= reindex
    _reindex(session, [touched[i] for i in reindex])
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


def _reindex(session: Session, items: list[HardwareItem]) -> None:
    """The search words of entries whose makers or texts changed."""
    stmt = select(HardwareSource).where(any_of(HardwareSource.hardware_id, {i.id for i in items}))
    makers: dict[int, list[str]] = {}
    for s in session.scalars(stmt.order_by(HardwareSource.id)):
        makers.setdefault(s.hardware_id, []).extend((s.brand, s.part_number))
    for item in items:
        columns = hardware_search.columns(
            item.category, item.spec, item.name, item.standard, makers.get(item.id, [])
        )
        for name, value in columns.items():
            setattr(item, name, value)


def _merged(before: dict | None, more: dict) -> dict:
    """A row applied again (differences ticked later) keeps what it did first."""
    if not before:
        return more
    out = {**more, **before}
    for key in ("files", "taken"):
        out[key] = [*before.get(key, ()), *more.get(key, ())]
    return out


def _add_stock(session, who, job, rows, of) -> None:
    """Only where the person has none yet: an amount of theirs is never changed.
    Two rows of one part add up, to what this import itself put there."""
    wanted: dict[tuple, Decimal] = {}
    for row in rows:
        if quantity := row.data["candidate"]["quantity"]:
            item, source = of[row.n]
            key = item.id, source.id if source else None
            wanted[key] = wanted.get(key, 0) + Decimal(str(quantity))
    if not wanted:
        return
    stmt = select(HardwareStock).where(
        HardwareStock.user_id == who.user_id,
        any_of(HardwareStock.hardware_id, {i for i, _ in wanted}),
    )
    have = {(s.hardware_id, s.source_id): s for s in session.scalars(stmt.with_for_update())}
    for (item_id, source_id), quantity in wanted.items():
        stock = have.get((item_id, source_id))
        if stock is None:
            stock = HardwareStock(user_id=who.user_id, hardware_id=item_id, source_id=source_id)
            stock.import_id, stock.quantity = job.id, quantity
            stock.import_quantity = quantity
            session.add(stock)
        elif stock.import_id == job.id and stock.quantity == stock.import_quantity:
            stock.quantity = stock.import_quantity = stock.quantity + quantity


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


def _add_file(session, settings, who, job, item, holder, f, spooled, made) -> None:
    pack = job.pack["name"]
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
        source_url=f.get("source_url"),
        license=f.get("license"),
        added_by_user_id=who.user_id,
    )
    session.add(file)
    session.flush()
    credit = {"pack": pack, "licenses": f["licenses"], "pose": f["pose"], "import_id": job.id}
    session.add(HardwarePackFile(file_id=file.id, **credit))
    made["files"].append(file.id)
    if f["draw"] and holder.cad_file_id is None:
        holder.cad_file_id, holder.cad_name = file.id, file.name
        holder.cad_by_user_id, holder.cad_state = who.user_id, "pending"
        file.cad_state = "pending"
        made["convert"].append((item.id, file.id, f["hash"]))


def _fill_credit(who, found, item, source, f, planned, made) -> bool:
    """Source and licence for bytes already held, where the preview said so and
    there is still none."""
    stored = found.files.get(item.id, [])
    if all(s.blob_hash != f.get("hash") for s in stored):
        return False
    have = compare.held(stored, f, item, source, item.cad_file_id is not None)
    if not who.may_edit(compare.owner(have, item)):
        return False
    before = {}
    for name, value in compare.unsaid(have, f, have.id in found.packed).items():
        if f"{compare.SAID[name]} of {have.name}" in planned["fill"]:
            before[name] = [getattr(have, name), value]
            setattr(have, name, value)
    if before:
        made.setdefault("taken", []).append(["credit", have.id, before])
    return bool(before)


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


_USED = "stock, a project or a guide uses it"


def _stays(session: Session, row: HardwareImport, target, source: bool) -> str | None:
    """Why an entry or maker this import made is not taken away."""
    item_id = target.hardware_id if source else target.id
    if not source:
        maker = select(HardwareSource.id).where(HardwareSource.hardware_id == item_id)
        if session.scalar(maker.limit(1)) is not None:
            return "has a maker that stays"
    if target.changed:
        return "changed since the import, or named by someone else"
    if _used(session, item_id, target.id if source else None):
        return _USED
    files = select(HardwareFile.id).outerjoin(
        HardwarePackFile, HardwarePackFile.file_id == HardwareFile.id
    )
    files = files.where(
        HardwareFile.hardware_id == item_id,
        HardwarePackFile.import_id.is_distinct_from(row.id),
    )
    links = select(HardwarePackEntry.id).where(
        HardwarePackEntry.hardware_id == item_id, HardwarePackEntry.pack != row.pack["name"]
    )
    if source:
        files = files.where(HardwareFile.source_id == target.id)
        links = links.where(HardwarePackEntry.source_id == target.id)
    if session.scalar(files.limit(1)) is not None:
        return "has a file this import did not add"
    if session.scalar(links.limit(1)) is not None:
        return "another pack names it"
    return None


def _report(row: HardwareImport) -> dict:
    report = (row.options or {}).get("undo")
    if report:
        return {k: dict(v) for k, v in report.items()}
    none = {"entries": 0, "makers": 0, "stock": 0}
    return {"removed": dict(none), "kept": dict(none)}


def _take_back_stock(session: Session, settings: Settings, row: HardwareImport, who: Who) -> None:
    """The amounts the import put there, while they are still as it left them."""
    mine = (HardwareStock.import_id == row.id, HardwareStock.user_id == who.user_id)
    gone = delete(HardwareStock).where(
        *mine, HardwareStock.quantity == HardwareStock.import_quantity
    )
    removed = session.execute(gone).rowcount
    report = _report(row)
    report["removed"]["stock"] += removed
    report["kept"]["stock"] = session.scalar(
        select(func.count()).select_from(HardwareStock).where(*mine)
    )
    row.options = {**(row.options or {}), "undo": report}
    session.commit()
    if removed:
        payload = {"type": "hardware_stock.updated", "user_id": who.user_id}
        events.publish_event_sync(settings.redis_url, payload)


def undo(session: Session, settings: Settings, row: HardwareImport, who: Who) -> None:
    """Takes back the stock, then the makers and then the entries this import
    added that nobody has changed, added to or relies on."""
    _take_back_stock(session, settings, row, who)
    mine = (HardwareImportRow.import_id == row.id, HardwareImportRow.made.is_not(None))
    # every maker goes before any entry: a later apply may have added one to it
    for entries in (False, True):
        last = None
        while True:
            stmt = select(HardwareImportRow).where(*mine, HardwareImportRow.applied)
            if not entries:
                stmt = stmt.where(HardwareImportRow.made.has_any(array(["source", "taken"])))
            if last is not None:
                stmt = stmt.where(HardwareImportRow.n < last)
            stmt = stmt.order_by(HardwareImportRow.n.desc()).limit(APPLY_BATCH)
            batch = list(session.scalars(stmt))
            if not batch:
                break
            check_allowed(session, who.user_id)
            last = batch[-1].n
            _batch_lock(session)
            changed, reindex = _undo_batch(session, row, batch, entries)
            _reindex(session, reindex)
            _progress(session, settings, row, row.done + len(batch))
            if changed:
                payload = {"type": "hardware.updated", "ids": sorted(changed)}
                events.publish_event_sync(settings.redis_url, payload)
            session.refresh(row)
            if row.state != "undoing":
                return
    _take_back_note(session, row)
    row.state = "undone"
    _progress(session, settings, row, row.total or row.done)


def _undo_batch(session: Session, row: HardwareImport, batch: list, entries: bool):
    changed: set[int] = set()
    reindex: dict[int, HardwareItem] = {}
    report = _report(row)
    what = ("entry", HardwareItem, "entries") if entries else ("source", HardwareSource, "makers")
    key, model, counted = what
    for one in batch:
        made = dict(one.made)
        if not entries and (taken := made.pop("taken", None)):
            kept = untake(session, taken, one.data)
            changed.add(made["hardware_id"])
            one.data = {**one.data, "taken": [], "blocked": kept}
        if made_id := made.pop(key, None):
            target = session.get(model, made_id, with_for_update=True, populate_existing=True)
            if target is not None:
                hardware_id = target.id if entries else target.hardware_id
                if why := _stays(session, row, target, not entries):
                    report["kept"][counted] += 1
                    said = {"what": "entry" if entries else "maker", "why": why}
                    said |= {"hardware_id": hardware_id}
                    one.data = {**one.data, "kept": [*one.data.get("kept", ()), said]}
                else:
                    session.delete(target)
                    session.flush()
                    report["removed"][counted] += 1
                    changed.add(hardware_id)
                    if not entries and (item := session.get(HardwareItem, hardware_id)):
                        session.expire(item, ["sources"])
                        reindex[hardware_id] = item
        one.made = None if entries else made
    row.options = {**(row.options or {}), "undo": report}
    session.flush()
    return changed, list(reindex.values())


def forget(session: Session, settings: Settings, import_id: int) -> None:
    session.execute(delete(HardwareImport).where(HardwareImport.id == import_id))
    upload_path(settings, import_id).unlink(missing_ok=True)

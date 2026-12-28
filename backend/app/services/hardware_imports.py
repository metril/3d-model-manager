"""Imports of hardware packs as the APIs see them. The work is the worker's
(``hardware_import.run``)."""

from __future__ import annotations

import csv
import functools
import hashlib
import io
import json
import logging
import shutil
from urllib.parse import urljoin

import anyio
from fastapi import HTTPException, Request, status
from sqlalchemy import (
    ColumnElement,
    and_,
    delete,
    false,
    func,
    or_,
    select,
    text,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.importers import download
from app.models import (
    HardwareImport,
    HardwareImportRow,
    HardwareItem,
    HardwareKindDef,
    HardwareMapping,
    HardwarePack,
)
from app.schemas.hardware_import import (
    ImportOut,
    ImportRowOut,
    ImportRowPage,
    ImportSelectIn,
    LibraryImportIn,
    LibraryOut,
    LibraryPack,
    MappingIn,
    MappingOut,
    MappingSaveIn,
)
from app.services import events, spool
from app.services.assemblies import parse_body
from app.services.hardware_import import run, safety
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp
from app.services.redis_pool import get_async_redis
from app.services.server_config import get_server_config

logger = logging.getLogger(__name__)

Viewer = tuple[int, bool]  # user id, is admin
_OPEN = 20  # imports of one person not yet forgotten, to bound the disk used
_INDEX_TTL_S = 3600


async def _queue(import_id: int) -> None:
    from app.tasks.hardware_import import queue

    await anyio.to_thread.run_sync(queue, import_id)


async def _own(db: AsyncSession, viewer: Viewer, import_id: int, lock: bool = False):
    row = None
    if 0 < import_id < 2**63:
        row = await db.get(HardwareImport, import_id, with_for_update=lock, populate_existing=True)
    user_id, is_admin = viewer
    if row is None or (row.user_id != user_id and not is_admin):
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such import")
    return row


def _changing(stock: bool, take) -> ColumnElement:
    """Rows an apply would write something for."""
    R = HardwareImportRow
    more = [R.status == "new", R.adds, *([R.stocks] if stock else [])]
    takable = text(
        "exists (select 1 from jsonb_object_keys(hardware_import_rows.data->'plan'->'differences') "
        "k where not coalesce(hardware_import_rows.data->'plan'->'blocked' ? k, false))"
    )
    return or_(and_(~R.applied, or_(*more)), and_(take, takable))


async def _count_rows(db: AsyncSession, *where) -> int:
    return await db.scalar(select(func.count()).select_from(HardwareImportRow).where(*where))


async def _out(db: AsyncSession, row: HardwareImport, **said: int) -> ImportOut:
    mine = HardwareImportRow.import_id == row.id
    counts = dict.fromkeys(("new", "adds", "differs", "same", "refused"), 0)
    stmt = (
        select(HardwareImportRow.status, func.count())
        .where(mine)
        .group_by(HardwareImportRow.status)
    )
    counts |= dict((await db.execute(stmt)).tuples().all())
    stmt = (
        select(HardwareImportRow.kind, func.count())
        .where(mine, HardwareImportRow.status != "refused")
        .group_by(HardwareImportRow.kind)
        .order_by(func.count().desc())
        .limit(200)
    )
    kinds = dict((await db.execute(stmt)).tuples().all())
    totals = {
        "picked": await _count_rows(db, mine, HardwareImportRow.picked),
        "changes": await _count_rows(db, mine, _changing(False, false())),
        "stock_only": await _count_rows(
            db, mine, HardwareImportRow.stocks, ~HardwareImportRow.applied
        ),
    } | said
    pack = row.pack and {k: v for k, v in row.pack.items() if k != "$schema"}
    undone = (row.options or {}).get("undo")
    fields = ("id", "state", "filename", "total", "done", "error", "columns", "samples")
    fields += ("mapping",)
    return ImportOut(
        **{f: getattr(row, f) for f in fields},
        pack=pack,
        notes=row.notes or [],
        by_ai=row.by_ai,
        created_at=row.created_at,
        counts=counts,
        kinds=kinds,
        guessed=row.guessed,
        phase=_phase(row),
        applied=await _count_rows(db, mine, HardwareImportRow.applied),
        undoable_parts=await _count_rows(
            db, mine, HardwareImportRow.applied, HardwareImportRow.made.has_key("entry")
        ),
        undo=undone,
        **totals,
    )


async def get(db: AsyncSession, viewer: Viewer, import_id: int) -> ImportOut:
    return await _out(db, await _own(db, viewer, import_id))


async def listed(db: AsyncSession, user_id: int) -> list[ImportOut]:
    stmt = (
        select(HardwareImport)
        .where(HardwareImport.user_id == user_id)
        .order_by(HardwareImport.id.desc())
        .limit(_OPEN)
    )
    return [await _out(db, r) for r in await db.scalars(stmt)]


async def rows(
    db: AsyncSession,
    viewer: Viewer,
    import_id: int,
    *,
    status_: str | None = None,
    kind: str | None = None,
    q: str | None = None,
    kept: bool = False,
    cursor: int = 0,
    limit: int = 100,
) -> ImportRowPage:
    await _own(db, viewer, import_id)
    if not (1 <= limit <= 500 and 0 <= cursor < 2**31):
        raise OpError(422, "invalid", "limit must be 1-500 and cursor a next_cursor")
    where = [
        HardwareImportRow.import_id == import_id,
        *_filters([status_] if status_ else None, kind, q),
    ]
    if kept:  # written only for what an undo left, never empty
        where.append(HardwareImportRow.data.has_key("kept"))
    total = await db.scalar(select(func.count()).select_from(HardwareImportRow).where(*where))
    stmt = (
        select(HardwareImportRow)
        .where(*where, HardwareImportRow.n > cursor)
        .order_by(HardwareImportRow.n)
        .limit(limit + 1)
    )
    found = list(await db.scalars(stmt))
    more = len(found) > limit
    found = found[:limit]
    ids = {k["hardware_id"] for r in found for k in (r.data or {}).get("kept", ())}
    named = select(HardwareItem.id, HardwareItem.name).where(HardwareItem.id.in_(ids))
    names = dict((await db.execute(named)).tuples().all()) if ids else {}
    return ImportRowPage(
        items=[_row(r, names) for r in found],
        total=total,
        next_cursor=found[-1].n if more else None,
    )


def _filters(statuses: list[str] | None, kind: str | None, q: str | None) -> list:
    if any("\x00" in v or len(v) > 200 for v in (*(statuses or ()), kind, q) if v):
        raise OpError(422, "invalid", "filters must be plain text of at most 200")
    out = []
    if statuses:
        out.append(HardwareImportRow.status.in_(statuses))
    if kind:
        out.append(HardwareImportRow.kind == kind)
    if q:
        out.append(HardwareImportRow.name.icontains(q, autoescape=True))
    return out


def _row(r: HardwareImportRow, names: dict[int, str]) -> ImportRowOut:
    data = r.data or {}
    candidate, plan = data.get("candidate") or {}, data.get("plan") or {}
    adds = ["maker"] * bool(plan.get("source")) + plan.get("fill", []) + plan.get("files", [])
    return ImportRowOut(
        n=r.n,
        table=r.resource,
        line=r.line,
        status=r.status,
        reason=r.reason,
        kind=r.kind,
        name=r.name,
        spec=candidate.get("spec"),
        maker=candidate.get("source"),
        notes=candidate.get("notes"),
        quantity=candidate.get("quantity"),
        files=[f["name"] for f in candidate.get("files", [])],
        adds=adds if r.status != "new" else [],
        stocks=r.stocks,
        differences=plan.get("differences", {}),
        blocked=data.get("blocked", plan.get("blocked", {})),
        taken=data.get("taken", []),
        picked=r.picked,
        applied=r.applied,
        hardware_id=(r.made or {}).get("hardware_id"),
        kept=[{**k, "name": names.get(k["hardware_id"], "")} for k in data.get("kept", ())],
    )


# -- write ----------------------------------------------------------------


async def saved_mapping(db: AsyncSession, user_id: int, mapping_id: int | None) -> dict | None:
    if mapping_id is None:
        return None
    row = await db.get(HardwareMapping, mapping_id) if 0 < mapping_id < 2**63 else None
    if row is None or row.user_id != user_id:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such mapping")
    return row.mapping


async def _new(
    db: AsyncSession,
    settings: Settings,
    viewer: Viewer,
    filename: str,
    mapping: dict | None,
    by_ai: bool,
) -> HardwareImport:
    user_id, is_admin = viewer
    open_ = select(HardwareImport.id).where(HardwareImport.user_id == user_id)
    ids = list(await db.scalars(open_.order_by(HardwareImport.id.desc())))
    for old in ids[_OPEN - 1 :]:  # the oldest finished ones make room
        row = await db.get(HardwareImport, old)
        if row.state not in run.STATES:
            run.upload_path(settings, old).unlink(missing_ok=True)
            await db.delete(row)
    running = (
        select(func.count())
        .select_from(HardwareImport)
        .where(HardwareImport.user_id == user_id, HardwareImport.state.in_(run.STATES))
    )
    if await db.scalar(running) >= 5:
        raise OpError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate_limited",
            "5 imports of yours are still running: wait for one, so the workers stay free",
        )
    row = HardwareImport(
        user_id=user_id,
        by_ai=by_ai,
        state="reading",
        filename=filename,
        mapping=mapping,
        options={"admin": is_admin},
    )
    db.add(row)
    await db.flush()
    return row


def _check_name(filename: str) -> str:
    name = (filename or "pack").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or len(name) > 255 or any(ord(c) < 32 for c in name):
        raise OpError(422, "invalid_name", "filename must be a file name")
    return name


async def _store(settings: Settings, spooled, import_id: int) -> None:
    def keep() -> None:
        run.folder(settings).mkdir(parents=True, exist_ok=True)
        spooled.replace(run.upload_path(settings, import_id))

    try:
        await anyio.to_thread.run_sync(keep)
    except OSError:  # the spool is on another disk
        await anyio.to_thread.run_sync(shutil.move, spooled, run.upload_path(settings, import_id))


async def _start(db, settings, viewer, row: HardwareImport, spooled) -> ImportOut:
    await _store(settings, spooled, row.id)
    import_id = row.id
    await db.commit()
    await _queue(import_id)
    return await get(db, viewer, import_id)


async def create(
    db: AsyncSession,
    settings: Settings,
    viewer: Viewer,
    filename: str,
    request: Request,
    *,
    mapping_id: int | None = None,
    by_ai: bool = False,
) -> ImportOut:
    """The raw body is a pack or a list; the worker reads it."""
    filename = _check_name(filename)
    mapping = await saved_mapping(db, viewer[0], mapping_id)
    limit = (await get_server_config(db, settings)).max_upload_bytes
    await db.commit()
    try:
        _, spooled, _, size = await spool.stream_to_spool(request, settings, max_size=limit)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_413_CONTENT_TOO_LARGE:
            raise
        detail = f"the file is too large: at most {round(limit / 2**20, 1):.10g} MB"
        raise OpError(exc.status_code, "too_large", detail) from None
    try:
        if not size:
            raise OpError(status.HTTP_400_BAD_REQUEST, "bad_request", "the body is empty")
        row = await _new(db, settings, viewer, filename, mapping, by_ai)
        return await _start(db, settings, viewer, row, spooled)
    finally:
        await anyio.to_thread.run_sync(functools.partial(spooled.unlink, missing_ok=True))


async def create_from_text(
    db: AsyncSession, settings: Settings, viewer: Viewer, text: str, *, mapping: dict | None = None
) -> ImportOut:
    """A list or Package JSON written out (over MCP)."""
    if not text.strip() or len(text.encode()) > safety.MAX_JSON:
        raise OpError(422, "invalid", "text must hold a list of at most 16 MB")
    name = "datapackage.json" if text.lstrip().startswith("{") else "list.csv"
    row = await _new(db, settings, viewer, name, mapping, True)
    run.folder(settings).mkdir(parents=True, exist_ok=True)
    path = run.upload_path(settings, row.id)
    await anyio.to_thread.run_sync(path.write_bytes, text.encode())
    import_id = row.id
    await db.commit()
    await _queue(import_id)
    return await get(db, viewer, import_id)


def _phase(row: HardwareImport) -> str | None:
    """What runs, or what was stopped and "resume" goes on with."""
    if row.state in run.STATES:
        return row.state
    if row.state in ("cancelled", "failed"):
        return (row.options or {}).get("phase") or ("reading" if row.columns is None else None)
    return None


async def _announce(row: HardwareImport, state: str | None = None) -> None:
    payload = {"type": "hardware_import.updated", "id": row.id, "user_id": row.user_id}
    payload |= {"state": state or row.state, "done": row.done, "total": row.total}
    await events.publish_event(get_settings().redis_url, payload)


async def _change(db, viewer, import_id: int, allowed: tuple[str, ...]) -> HardwareImport:
    row = await _own(db, viewer, import_id, lock=True)
    if row.state not in allowed:
        raise OpError(status.HTTP_409_CONFLICT, "conflict", f"the import is {row.state}")
    row.updated_at, row.error = func.now(), None
    return row


async def _run(db, viewer, row: HardwareImport) -> ImportOut:
    import_id = row.id
    await db.commit()
    await _announce(row)
    await _queue(import_id)
    return await get(db, viewer, import_id)


async def _reread(db: AsyncSession, row: HardwareImport) -> None:
    await db.execute(delete(HardwareImportRow).where(HardwareImportRow.import_id == row.id))
    row.state, row.done, row.total, row.columns = "reading", 0, None, None
    row.samples = row.guessed = None


async def set_mapping(
    db: AsyncSession, viewer: Viewer, import_id: int, body: bytes | dict
) -> ImportOut:
    """Reads the file again with the person's say on its columns."""
    mapping = parse_body(MappingIn, body).model_dump()
    row = await _change(db, viewer, import_id, ("ready", "failed", "cancelled"))
    applied = select(HardwareImportRow.n).where(
        HardwareImportRow.import_id == import_id, HardwareImportRow.applied
    )
    if await db.scalar(applied.limit(1)) is not None:
        raise OpError(
            status.HTTP_409_CONFLICT,
            "applied",
            "rows of this import are applied: reading it again would lose its undo",
        )
    row.mapping = mapping
    await _reread(db, row)
    return await _run(db, viewer, row)


async def apply(db: AsyncSession, viewer: Viewer, import_id: int, body: bytes | dict) -> ImportOut:
    wanted = parse_body(ImportSelectIn, body or {})
    row = await _change(db, viewer, import_id, ("ready", "done", "cancelled", "failed"))
    if _phase(row) == "undoing":
        raise OpError(
            status.HTTP_409_CONFLICT, "undoing", "its undo was stopped: resume that first"
        )
    if row.columns is None:
        raise OpError(status.HTTP_409_CONFLICT, "conflict", "the file was not read to its end")
    if row.guessed and not (wanted.confirm_guesses or wanted.dry_run):
        named = ", ".join(f"{k!r} as {v}" for k, v in row.guessed.items())[:500]
        raise OpError(
            status.HTTP_409_CONFLICT,
            "confirm_guesses",
            f"columns were guessed from their values ({named}): confirm_guesses, or a mapping",
        )
    R = HardwareImportRow
    mine = R.import_id == import_id
    chosen = _filters(None, wanted.kind, wanted.q)
    if wanted.status:
        among = R.status.in_(wanted.status)
        # "adds" takes what a row with differences adds, too
        chosen.append(or_(among, R.adds) if "adds" in wanted.status else among)
    if wanted.rows is not None:
        chosen.append(R.n == func.any(wanted.rows))
    kept = [R.n != func.all(wanted.exclude)] if wanted.exclude else []
    ticked = R.n == func.any(wanted.take)
    picked = and_(
        R.status != "refused",
        or_(and_(true(), *chosen, *kept), R.n == func.any(wanted.include), ticked),
    )
    if wanted.stock:
        picked = or_(picked, and_(R.stocks, *kept))
    differs = func.coalesce(R.data[("plan", "differences")].astext != "{}", false())
    take = and_(picked, differs, true() if wanted.take_all else ticked)
    counted = {
        "picked": await _count_rows(db, mine, picked),
        "changes": await _count_rows(db, mine, picked, _changing(wanted.stock, take)),
    }
    if wanted.dry_run:
        return await _out(db, row, **counted)
    await db.execute(update(R).where(mine).values(picked=picked, take=take))
    row.total = counted["picked"]
    row.done = await _count_rows(db, mine, R.picked, R.applied, ~R.take)
    admin = viewer[1] and row.user_id == viewer[0]
    number = (row.options or {}).get("run", 0) + 1  # a worker at it starts over
    note = {k: v for k, v in (row.options or {}).items() if k in ("pack_before", "pack_wrote")}
    row.options = note | {"admin": admin, "stock": wanted.stock, "run": number}
    row.state = "applying"
    await db.commit()
    await _announce(row)
    await _queue(import_id)
    return await _out(db, await _own(db, viewer, import_id), changes=counted["changes"])


async def cancel(db: AsyncSession, viewer: Viewer, import_id: int) -> ImportOut:
    """Stops after the batch at hand; what was added stays."""
    row = await _change(db, viewer, import_id, run.STATES)
    row.options = {**(row.options or {}), "phase": row.state}
    row.state = "cancelled"
    await db.commit()
    await _announce(row)
    return await get(db, viewer, import_id)


async def resume(db: AsyncSession, viewer: Viewer, import_id: int) -> ImportOut:
    row = await _change(db, viewer, import_id, ("cancelled", "failed", *run.STATES))
    if row.state not in run.STATES:
        if _phase(row) == "undoing":
            row.state = "undoing"
        elif row.columns is None:
            row.state = "reading"
        else:
            left = select(HardwareImportRow.n).where(
                HardwareImportRow.import_id == import_id,
                HardwareImportRow.picked,
                ~HardwareImportRow.applied | HardwareImportRow.take,
            )
            row.state = "applying" if await db.scalar(left.limit(1)) else "ready"
    return await _run(db, viewer, row)


async def undo(db: AsyncSession, viewer: Viewer, import_id: int) -> ImportOut:
    deny_over_mcp()
    row = await _change(db, viewer, import_id, ("done", "cancelled", "failed"))
    options = row.options or {}
    if _phase(row) != "undoing":
        options = {k: v for k, v in options.items() if k != "undo"}
    row.options = {**options, "phase": "undoing"}
    row.state, row.done = "undoing", 0
    R = HardwareImportRow
    mine = (R.import_id == import_id, R.applied, R.made.is_not(None))
    makers = R.made.has_any(array(["source", "taken"]))
    # makers are gone through first, then every row for its entry
    row.total = await _count_rows(db, *mine) + await _count_rows(db, *mine, makers)
    return await _run(db, viewer, row)


async def remove(db: AsyncSession, settings: Settings, viewer: Viewer, import_id: int) -> None:
    """Forgets the import and its file; the catalogue keeps what it added."""
    deny_over_mcp()
    row = await _own(db, viewer, import_id, lock=True)
    if row.state in run.STATES:
        raise OpError(status.HTTP_409_CONFLICT, "conflict", "cancel it first")
    await db.delete(row)
    await db.commit()
    await _announce(row, "deleted")
    run.upload_path(settings, import_id).unlink(missing_ok=True)


async def remove_kind(db: AsyncSession, kind_id: str) -> None:
    """Takes a pack's kind away, when no entry is of it."""
    deny_over_mcp()
    kind = await db.get(HardwareKindDef, kind_id, with_for_update=True)
    if kind is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no pack brought that kind")
    of_it = select(HardwareItem.id).where(HardwareItem.pack_kind["id"].astext == kind_id)
    if await db.scalar(of_it.limit(1)) is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "entries are of this kind")
    await db.delete(kind)
    await db.commit()


# -- saved mappings -------------------------------------------------------


async def mappings(db: AsyncSession, user_id: int) -> list[MappingOut]:
    stmt = select(HardwareMapping).where(HardwareMapping.user_id == user_id)
    return [
        MappingOut(id=m.id, name=m.name, mapping=m.mapping)
        for m in await db.scalars(stmt.order_by(HardwareMapping.name))
    ]


async def save_mapping(db: AsyncSession, user_id: int, body: bytes | dict) -> MappingOut:
    """One of the same name is replaced."""
    wanted = parse_body(MappingSaveIn, body)
    stmt = select(HardwareMapping).where(
        HardwareMapping.user_id == user_id, HardwareMapping.name == wanted.name
    )
    row = await db.scalar(stmt)
    if row is None:
        row = HardwareMapping(user_id=user_id, name=wanted.name)
        db.add(row)
    row.mapping = wanted.mapping.model_dump()
    try:
        await db.flush()
    except IntegrityError:
        raise OpError(status.HTTP_409_CONFLICT, "conflict", "saved at the same time") from None
    out = MappingOut(id=row.id, name=row.name, mapping=row.mapping)
    await db.commit()
    return out


async def delete_mapping(db: AsyncSession, user_id: int, mapping_id: int) -> None:
    deny_over_mcp()
    await saved_mapping(db, user_id, mapping_id)
    await db.execute(delete(HardwareMapping).where(HardwareMapping.id == mapping_id))
    await db.commit()


# -- the library of packs -------------------------------------------------


def _fetch(settings: Settings, url: str) -> bytes:
    """Through the guarded client: https, no private addresses, every redirect."""
    staged = download.stream_remote_to_spool(settings, url=url, rel_path="index.json")
    try:
        if staged.size > safety.MAX_JSON:
            raise ValueError("too large")
        return staged.spool_path.read_bytes()
    finally:
        staged.spool_path.unlink(missing_ok=True)


def _index(settings: Settings, url: str) -> list[dict]:
    """The library's list: a Data Package with one table ``packs``."""
    data = safety.load_json(_fetch(settings, url), "the library's list")
    table = next((r for r in data.get("resources", []) if r.get("name") == "packs"), None)
    if table is None:
        raise ValueError("no table packs")
    found = table.get("data")
    if found is None:
        raw = _fetch(settings, urljoin(url, table["path"]))
        if table["path"].lower().endswith(".csv"):
            found = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        else:
            found = safety.load_json(raw, "the library's list")
    return [p for p in found if isinstance(p, dict) and p.get("name") and p.get("path")]


async def _packs(db: AsyncSession, settings: Settings, refresh: bool) -> tuple[str, list[dict]]:
    url = (await get_server_config(db, settings)).hardware_library_url
    await db.commit()
    if not url:
        return url, []
    client = get_async_redis(settings.redis_url)
    key = f"hardware_library:{hashlib.sha256(url.encode()).hexdigest()}"
    try:
        if not refresh and (cached := await client.get(key)):
            return url, json.loads(cached)
        try:
            found = await anyio.to_thread.run_sync(_index, settings, url)
        except Exception as exc:  # the network, and whatever the address serves
            logger.warning("could not read the hardware library", exc_info=True)
            raise OpError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "unavailable",
                f"the hardware library could not be read ({type(exc).__name__}); "
                "a file can be imported all the same",
            ) from None
        await client.set(key, json.dumps(found), ex=_INDEX_TTL_S)
        return url, found
    finally:
        await client.aclose()


def _count(value) -> int | None:
    return int(value) if str(value).isdecimal() else None


async def library(db: AsyncSession, settings: Settings, refresh: bool = False) -> LibraryOut:
    url, found = await _packs(db, settings, refresh)
    installed = dict((await db.execute(select(HardwarePack.name, HardwarePack.version))).all())
    text = lambda v: None if v in (None, "") else str(v)[:200]  # noqa: E731
    return LibraryOut(
        enabled=bool(url),
        packs=[
            LibraryPack(
                name=str(p["name"])[:200],
                title=text(p.get("title")),
                version=text(p.get("version")),
                license=text(p.get("license")),
                parts=_count(p.get("parts")),
                bytes=_count(p.get("bytes")),
                installed=installed.get(str(p["name"])[:200]),
            )
            for p in found
        ],
    )


async def create_from_library(
    db: AsyncSession,
    settings: Settings,
    viewer: Viewer,
    body: bytes | dict,
    *,
    by_ai: bool = False,
) -> ImportOut:
    """Only a pack the set library lists, checked against its size and hash."""
    name = parse_body(LibraryImportIn, body).pack
    url, found = await _packs(db, settings, False)
    entry = next((p for p in found if p["name"] == name), None)
    if entry is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "the library lists no such pack")

    def fetch():
        staged = download.stream_remote_to_spool(
            settings, url=urljoin(url, str(entry["path"])), rel_path="pack.zip"
        )
        sha = hashlib.sha256()
        with staged.spool_path.open("rb") as fh:
            while chunk := fh.read(1024 * 1024):
                sha.update(chunk)
        wanted = str(entry.get("hash", "")).removeprefix("sha256:").lower()
        if sha.hexdigest() != wanted or _count(entry.get("bytes")) not in (None, staged.size):
            staged.spool_path.unlink(missing_ok=True)
            raise OpError(502, "bad_download", "the pack does not match its hash in the library")
        return staged.spool_path

    try:
        spooled = await anyio.to_thread.run_sync(fetch)
    except OpError:
        raise
    except Exception as exc:
        logger.warning("could not download a hardware pack", exc_info=True)
        raise OpError(
            503, "unavailable", f"the pack could not be downloaded ({type(exc).__name__})"
        ) from None
    try:
        row = await _new(db, settings, viewer, f"{name}.zip"[:255], None, by_ai)
        return await _start(db, settings, viewer, row, spooled)
    finally:
        spooled.unlink(missing_ok=True)

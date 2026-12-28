"""Assembly guides: validation, references into a version's files, its assembly
and the hardware catalogue, and warnings. Every function takes an ``Actor`` and
raises ``OpError``; the routes and MCP hold no rules.

A guide is a head (``revision_guides``) and one row per step, so that reading or
changing part of it costs what the part costs (``services.guide_store``)."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import functools
import gc
import hashlib
import io
import json
import logging
import weakref
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

import anyio
from fastapi import status
from sqlalchemy import (
    Integer,
    Text,
    any_,
    bindparam,
    cast,
    delete,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import (
    GuideStep,
    GuideUse,
    HardwareItem,
    Model,
    RevisionAssembly,
    RevisionGuide,
)
from app.schemas.guides import (
    GUIDE_MAX_BODY,
    GuideIn,
    GuideItemOut,
    GuideOut,
    GuidePartOut,
    GuidePatchIn,
    GuideWarning,
)
from app.services import assemblies, hardware, hardware_shapes, library
from app.services import guide_store as store
from app.services.assemblies import ValidationOpError, parse_body
from app.services.guide_store import BATCH, dumps
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version, writable_version
from app.services.redis_pool import get_async_redis
from app.text import csv_safe

logger = logging.getLogger(__name__)

MAX_WARNINGS = 200
_MAX_ERRORS = 20
_MAX_REMOVED = 1000  # ids of deleted steps kept to tell an editor about them
_PAGE_STEPS, _MAX_PAGE_STEPS = 20, 200
_PAGE_ACTIONS, _MAX_PAGE_ACTIONS = 200, 1000
_PAGE_WARNINGS = 100
_LARGE = 1024 * 1024
_LARGE_AT_ONCE = 2  # documents above ``_LARGE`` handled at a time, per process
_slots: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # per event loop
_LISTS = ("notes", "parts", "items", "tools")


@contextlib.asynccontextmanager
async def large(size: int) -> AsyncIterator[None]:
    """Bounds the memory that big documents take: the others wait here."""
    if size <= _LARGE:
        yield
        return
    loop = asyncio.get_running_loop()
    slots = _slots.get(loop)
    if slots is None:
        slots = _slots[loop] = asyncio.Semaphore(_LARGE_AT_ONCE)
    async with slots:
        with _no_full_gc():
            yield


_deferred = [0]  # large documents in memory
_thresholds: list[tuple[int, int, int]] = []


@contextlib.contextmanager
def _no_full_gc():
    """A big document is millions of objects. A full collection walks them all
    holding the GIL, so that the event loop stops for half a second, and finds
    nothing: they hold no cycles. Young generations are collected as ever."""
    if not _deferred[0]:
        _thresholds[:] = [gc.get_threshold()]
        gc.set_threshold(*_thresholds[0][:2], 1 << 30)
    _deferred[0] += 1
    try:
        yield
    finally:
        _deferred[0] -= 1
        if not _deferred[0]:
            gc.set_threshold(*_thresholds[0])


def _steps(doc: dict) -> Iterable[tuple[tuple, dict, dict]]:
    """``(location, section, step)`` of a whole document."""
    for i, section in enumerate(doc["sections"]):
        for j, step in enumerate(section["steps"]):
            yield ("sections", i, "steps", j), section, step


def _named(action: dict) -> Iterable[tuple[str, int, dict]]:
    """``(adds|moves, index, entry)`` of every component an action names."""
    for kind in ("adds", "moves"):
        for n, entry in enumerate(action[kind]):
            yield kind, n, entry


def _exact(value: float) -> Decimal:
    """The number as written, so that sums carry no float noise."""
    return Decimal(repr(value))


def _plain(value: Decimal) -> str:
    """Unrounded, never in exponent form."""
    return format(value.normalize(), "f")


def _ref(ref: dict) -> tuple[str, str | None]:
    return ref["path"], ref["part"]


def _too_large() -> ValidationOpError:
    message = f"the guide is larger than {GUIDE_MAX_BODY >> 20} MiB"
    return ValidationOpError("invalid", [((), message)])


# -- the head -------------------------------------------------------------


@contextlib.asynccontextmanager
async def snapshot(db: AsyncSession) -> AsyncIterator[None]:
    """Reads in here see the database as it was at the first of them, so a
    head and its steps are of one version. Enter a ``large`` slot first."""
    await db.commit()
    await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    try:
        yield
    finally:
        await db.commit()


def _consistent(read):
    """A read whose answer is all of one version of the guide."""

    @functools.wraps(read)
    async def wrapped(db: AsyncSession, *args, **kwargs):
        async with snapshot(db):
            return await read(db, *args, **kwargs)

    return wrapped


async def head_row(db: AsyncSession, revision_id: int, *, lock: bool = False):
    """The guide without its steps. ``lock`` holds saves of it apart."""
    stmt = select(
        RevisionGuide.version,
        RevisionGuide.updated_at,
        RevisionGuide.doc,
        RevisionGuide.size,
        RevisionGuide.warning_count,
        RevisionGuide.warning_inputs,
        RevisionGuide.places_layout,
    ).where(RevisionGuide.revision_id == revision_id)
    if lock:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).first()


async def has_action(db: AsyncSession, revision_id: int, action_id: str) -> bool:
    stmt = select(GuideUse.step_id).where(
        GuideUse.revision_id == revision_id,
        GuideUse.kind == "action",
        GuideUse.ref == action_id,
    )
    return await db.scalar(stmt.limit(1)) is not None


def is_blank(head: dict) -> bool:
    """An empty document means "no guide"."""
    return not any(head[k] for k in (*_LISTS, "sections"))


def no_guide(version_id: int, headers: dict | None = None) -> OpError:
    return OpError(
        status.HTTP_404_NOT_FOUND,
        "no_guide",
        f"version {version_id} has no assembly guide",
        headers,
    )


async def _components(db: AsyncSession, revision_id: int) -> dict[str, dict]:
    """The version's assembly by component id; empty when it has none."""
    doc = await db.scalar(
        select(RevisionAssembly.doc).where(RevisionAssembly.revision_id == revision_id)
    )
    return {c["id"]: c for c in doc["components"]} if doc else {}


async def _layout(db: AsyncSession, revision_id: int) -> str | None:
    """Of the version's assembly as it is now."""
    where = RevisionAssembly.revision_id == revision_id
    row = (
        await db.execute(select(RevisionAssembly.id, RevisionAssembly.layout_hash).where(where))
    ).first()
    if row is None or row.layout_hash is not None:
        return row and row.layout_hash
    # saved before the column was: nothing has moved it since
    doc = await db.scalar(select(RevisionAssembly.doc).where(where))
    return assemblies.layout_hash(doc["components"])


async def _places_moved(db: AsyncSession, revision_id: int) -> bool:
    """Whether the assembly changed its layout since a place was written."""
    was = await db.scalar(
        select(RevisionGuide.places_layout).where(RevisionGuide.revision_id == revision_id)
    )
    if was is None or was == await _layout(db, revision_id):
        return False
    stmt = select(GuideUse.step_id).where(
        GuideUse.revision_id == revision_id, GuideUse.kind == "place"
    )
    return await db.scalar(stmt.limit(1)) is not None


async def _catalogue(db: AsyncSession, items: list[dict], *, lock: bool) -> dict:
    ids = {i["hardware_id"] for i in items if i["hardware_id"] is not None}
    if not ids:
        return {}
    stmt = (
        select(HardwareItem)
        .where(HardwareItem.id == any_(bindparam(None, list(ids), type_=ARRAY(Integer))))
        .order_by(HardwareItem.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update(read=True)
    return {row.id: row for row in await db.scalars(stmt)}


async def _resolve(targets: assemblies.Targets, ref: dict, seen: dict | None) -> dict:
    out = await assemblies._resolve(targets, ref, seen)
    file = targets.files.get(ref["path"])
    # A guide may list a file the viewer cannot draw.
    if file and ref["part"] is None and file.blob.format not in library._GLB_FORMATS:
        same = seen is not None and seen["blob_hash"] == file.blob_hash
        out["status"] = "ok" if same else "changed"
    return out


@dataclass
class Context:
    """What a guide is read against: the version's files, assembly and catalogue."""

    revision_id: int
    version: int
    head: dict
    targets: assemblies.Targets
    parts: list[GuidePartOut]
    components: dict[str, dict]
    items: list[GuideItemOut]
    can_edit: bool


async def _context(
    db: AsyncSession,
    actor: Actor,
    model: Model,
    revision_id: int,
    version: int,
    head: dict,
    targets: assemblies.Targets | None = None,
) -> Context:
    targets = targets or await assemblies.version_targets(db, revision_id)
    parts = []
    for p in head["parts"]:
        found = await _resolve(targets, p["ref"], p.get("seen"))
        parts.append(
            GuidePartOut(
                **{k: v for k, v in p.items() if k != "seen"},
                status=found["status"],
                file_id=found.get("file_id"),
            )
        )
    catalogue = await _catalogue(db, head["items"], lock=False)
    items = []
    for item in head["items"]:
        entry = catalogue.get(item["hardware_id"])
        data = {k: v for k, v in item.items() if k != "hardware_name"}
        data["name"] = item["name"] or (entry.name if entry else item.get("hardware_name"))
        found = hardware.out(entry) if entry else None
        source = None
        if found and (sid := item.get("source_id")) is not None:
            source = next((s for s in found.sources if s.id == sid), None)
        items.append(GuideItemOut(**data, hardware=found, source=source))
    components = await _components(db, revision_id)
    can_edit = (
        actor.can_write and actor.can_edit(model) and model.current_revision_id == revision_id
    )
    return Context(revision_id, version, head, targets, parts, components, items, can_edit)


async def open_guide(db: AsyncSession, actor: Actor, version_id: int):
    """``(model, revision id, head row)`` after the read check; 404 ``no_guide``."""
    model, revision = await readable_version(db, actor, version_id)
    row = await head_row(db, revision.id)
    if row is None:
        raise no_guide(version_id)
    return model, revision.id, row


# -- warnings -------------------------------------------------------------


@dataclass
class Scope:
    """What a change touched: only its warnings are worked out."""

    steps: list[str]
    parts: set[str]
    items: set[str]
    components: set[str]


# Rows of one step and item, for the two sides of ``place_count``.
_OF_STEP = (
    "from guide_uses x where x.revision_id = u.revision_id and x.step_id = u.step_id "
    "and x.ref = u.ref and x.kind = "
)
_PLACED = f"(select sum(x.quantity) {_OF_STEP}'placed')"
_LISTED = f"(select coalesce(sum(x.quantity), 0) {_OF_STEP}'item')"
_STEP_WARNINGS = (
    "from guide_uses u join guide_steps s using (revision_id, step_id) "
    "join sec on sec.id = s.section_id "
    "left join unnest(cast(:files as text[])) f(path) on u.kind = 'photo' and f.path = u.ref "
    "left join unnest(cast(:cids as text[]), cast(:counts as int[])) c(id, n) "
    "on u.kind = 'component' and c.id = u.ref "
    "where u.revision_id = :revision and u.kind in ('photo', 'component', 'placed') and ("
    "(u.kind = 'photo' and f.path is null) or "
    "(u.kind = 'component' and cardinality(cast(:cids as text[])) > 0 "
    "and (c.id is null or u.quantity >= c.n) and not (c.id is null and exists ("
    "select 1 from guide_uses p where p.revision_id = u.revision_id and p.kind = 'place' "
    "and p.ref = u.ref))) or "
    # once per step and item
    f"(u.kind = 'placed' and not exists (select 1 {_OF_STEP}'placed' and x.seq < u.seq) "
    f"and {_PLACED} <> {_LISTED}))"
)


def _step_params(ctx: Context) -> dict:
    return {
        "revision": ctx.revision_id,
        "files": list(ctx.targets.files),
        "cids": list(ctx.components),
        "counts": [len(c["placements"]) for c in ctx.components.values()],
    }


async def _step_warnings(
    db: AsyncSession,
    ctx: Context,
    limit: int,
    after: tuple[int, int, int] | None = None,
    steps: list[str] | None = None,
) -> list[tuple[tuple[int, int, int], GuideWarning]]:
    """Missing photos and components, in document order, with their keys."""
    where, params = "", _step_params(ctx) | {"limit": limit}
    if after is not None:
        where += (
            " and (sec.ord, s.position, u.seq) > "
            "(cast(:ord as bigint), cast(:position as bigint), cast(:seq as bigint))"
        )
        params |= dict(zip(("ord", "position", "seq"), after, strict=True))
    if steps is not None:
        where += " and u.step_id = any(:ids)"
        params["ids"] = steps
    sql = (
        f"{store.WITH_SECTIONS}select sec.ord, s.position, u.seq, sec.id, u.step_id, "
        "u.kind, u.ref, u.action_id, "
        f"case when u.kind = 'placed' then {_PLACED} end, "
        f"case when u.kind = 'placed' then {_LISTED} end "
        f"{_STEP_WARNINGS}{where} order by sec.ord, s.position, u.seq limit :limit"
    )
    out = []
    names = {i.id: i.name for i in ctx.items} or {
        i["id"]: i["name"] or i.get("hardware_name") for i in ctx.head["items"]
    }
    for ord_, position, seq, section, step, kind, ref, action, placed, listed in await db.execute(
        text(sql), params
    ):
        where_ = {"section": section, "step": step}
        if kind == "photo":
            code, message = "photo_missing", f"photo {ref!r} is not in this version"
        elif kind == "placed":
            code = "place_count"
            message = (
                f"{names.get(ref) or ref!r}: {_plain(placed)} placed in this step, "
                f"it uses {_plain(listed)}"
            )
            where_["item"] = ref
        else:
            code = "component_missing"
            message = f"component {ref!r} or a placement of it is not in the assembly"
            where_["action"] = action
        warning = GuideWarning(code=code, message=message, where=where_)
        out.append(((ord_, position, seq), warning))
    return out


async def _list_warnings(db: AsyncSession, ctx: Context, scope: Scope | None) -> list:
    """Warnings about the lists: as many at most as the lists are long."""
    out: list[GuideWarning] = []

    def warn(code: str, message: str, **where: str) -> None:
        out.append(GuideWarning(code=code, message=message, where=where))

    async def used(kind: str, refs: set[str] | None) -> dict[str, Decimal | None]:
        stmt = (
            select(GuideUse.ref, func.sum(GuideUse.quantity))
            .where(GuideUse.revision_id == ctx.revision_id, GuideUse.kind == kind)
            .group_by(GuideUse.ref)
        )
        if refs is not None:
            stmt = stmt.where(store.among(GuideUse.ref, refs))
        return dict((await db.execute(stmt)).all())

    has_steps = await db.scalar(
        select(GuideStep.step_id).where(GuideStep.revision_id == ctx.revision_id).limit(1)
    )
    has_steps = has_steps is not None
    parts = [p for p in ctx.parts if scope is None or p.id in scope.parts]
    items = [i for i in ctx.head["items"] if scope is None or i["id"] in scope.items]
    listed = await used("part", None if scope is None else scope.parts)
    mine = {c for c, v in ctx.components.items() if scope is None or c in scope.components}
    refs = {(p.ref.path, p.ref.part) for p in parts}
    near = mine | {c for c, v in ctx.components.items() if _ref(v["ref"]) in refs}
    named = set(await used("component", None if scope is None else near))

    used_refs = {_ref(ctx.components[c]["ref"]) for c in named if c in ctx.components}
    placed: dict[tuple, int] = {}
    for component in ctx.components.values():
        key = _ref(component["ref"])
        placed[key] = placed.get(key, 0) + len(component["placements"])
    wanted: dict[tuple, int] = {}
    for part in ctx.parts:
        key = (part.ref.path, part.ref.part)
        wanted[key] = wanted.get(key, 0) + part.quantity
    for part in parts:
        key = (part.ref.path, part.ref.part)
        if part.status in ("missing", "changed"):
            what = "is missing" if part.status == "missing" else "has changed"
            warn(f"file_{part.status}", f"the file of {part.name!r} {what}", part=part.id)
        if has_steps and part.id not in listed and key not in used_refs:
            warn("part_unused", f"no step uses {part.name!r}", part=part.id)
        total = wanted.pop(key, None)  # once per ref
        if total is not None and placed.get(key, total) != total:
            message = f"{part.name!r}: {total} listed, the assembly places {placed[key]}"
            warn("part_count", message, part=part.id)
    sums = await used("item", None if scope is None else scope.items) if has_steps else {}
    # as the catalogue has them now, with the maker a line names
    names = {
        i.id: f"{i.name} ({hardware.maker(i.source)})" if i.source else i.name for i in ctx.items
    }
    for item in items if has_steps else []:
        total = sums.get(item["id"])
        label = names.get(item["id"]) or item["name"] or item.get("hardware_name") or item["id"]
        if total is None:
            warn("item_unused", f"no step uses {label!r}", item=item["id"])
        elif total != _exact(item["quantity"]):
            listed_n = _plain(_exact(item["quantity"]))
            message = f"{label!r}: {listed_n} listed, steps use {_plain(total)}"
            warn("item_count", message, item=item["id"])
    for cid, component in ctx.components.items() if has_steps else []:
        if cid in mine and cid not in named:
            warn("component_unused", f"no action adds or moves {component['name']!r} ({cid})")
    if await _places_moved(db, ctx.revision_id):
        message = "the assembly has changed: check that the placed hardware still fits"
        warn("places_moved", message)
    return out


async def _count_step_warnings(db: AsyncSession, ctx: Context) -> int:
    return await db.scalar(
        text(f"{store.WITH_SECTIONS}select count(*) {_STEP_WARNINGS}"), _step_params(ctx)
    )


async def capped_warnings(
    db: AsyncSession, ctx: Context, scope: Scope | None = None
) -> list[GuideWarning]:
    """At most ``MAX_WARNINGS``, the last saying how many more there are."""
    steps = None if scope is None else scope.steps
    out = [w for _, w in await _step_warnings(db, ctx, MAX_WARNINGS + 1, steps=steps)]
    total = len(out)
    if total > MAX_WARNINGS and scope is None:
        total = await _count_step_warnings(db, ctx)
    rest = await _list_warnings(db, ctx, scope)
    total += len(rest)
    out = (out + rest)[:MAX_WARNINGS]
    if total > MAX_WARNINGS:
        more = f"{total - MAX_WARNINGS + 1} more warnings are not shown"
        out[-1] = GuideWarning(code="more", message=more, where={})
    return out


def _cursor(cursor: str | None, version: int, fields: int) -> list[int] | None:
    """``v.a.b``: a cursor is a version and the key to go on after."""
    if cursor is None:
        return None
    found = cursor.split(".")
    if len(found) != fields + 1 or not all(v.isdecimal() and len(v) <= 18 for v in found):
        raise _invalid("cursor", "not a cursor from this list; omit it to start again")
    if int(found[0]) != version:
        raise OpError(
            status.HTTP_409_CONFLICT,
            "guide_changed",
            "the guide changed since this cursor was given: start again without one",
        )
    return [int(v) for v in found[1:]]


def _invalid(where: str, message: str) -> ValidationOpError:
    return ValidationOpError("invalid", [((where,), message)])


def _limit(limit: int | None, default: int, most: int) -> int:
    if limit is None:
        return default
    if not 1 <= limit <= most:
        raise _invalid("limit", f"limit must be 1-{most}")
    return limit


async def warnings_page(
    db: AsyncSession, ctx: Context, cursor: str | None, limit: int | None = None
) -> tuple[list[GuideWarning], str | None]:
    """Keys are ``(phase, section, step, use)``; phase 1 counts into the lists'."""
    limit = _limit(limit, _PAGE_WARNINGS, MAX_WARNINGS)
    key = _cursor(cursor, ctx.version, 4)
    out: list[tuple[tuple, GuideWarning]] = []
    if key is None or key[0] == 0:
        after = None if key is None else tuple(key[1:])
        found = await _step_warnings(db, ctx, limit + 1, after=after)
        out = [((0, *k), w) for k, w in found]
    if len(out) <= limit:
        start = key[1] if key and key[0] == 1 else 0
        rest = await _list_warnings(db, ctx, None)
        out += [((1, n + 1, 0, 0), w) for n, w in enumerate(rest) if n >= start]
    next_ = None
    if len(out) > limit:
        next_ = ".".join(map(str, (ctx.version, *out[limit - 1][0])))
    return [w for _, w in out[:limit]], next_


async def warning_inputs(db: AsyncSession, ctx: Context) -> str:
    """Changes whenever something a warning depends on does."""
    assembly = (
        await db.execute(
            select(RevisionAssembly.version, RevisionAssembly.updated_at).where(
                RevisionAssembly.revision_id == ctx.revision_id
            )
        )
    ).first()
    files = sorted((path, f.blob_hash) for path, f in ctx.targets.files.items())
    statuses = [(p.id, p.status) for p in ctx.parts]
    data = repr((ctx.version, tuple(assembly or ()), files, statuses))
    return hashlib.sha256(data.encode()).hexdigest()[:16]


async def count_warnings(db: AsyncSession, revision_id: int) -> bool:
    """For the background job: store how many warnings there are."""
    row = await head_row(db, revision_id)
    if row is None:
        return False
    targets = await assemblies.version_targets(db, revision_id)
    parts = []
    for p in row.doc["parts"]:
        found = await _resolve(targets, p["ref"], p.get("seen"))
        data = {k: v for k, v in p.items() if k != "seen"}
        parts.append(GuidePartOut(**data, status=found["status"]))
    components = await _components(db, revision_id)
    ctx = Context(revision_id, row.version, row.doc, targets, parts, components, [], False)
    inputs = await warning_inputs(db, ctx)
    count = await _count_step_warnings(db, ctx) + len(await _list_warnings(db, ctx, None))
    stored = await db.execute(
        update(RevisionGuide)
        .where(RevisionGuide.revision_id == revision_id, RevisionGuide.version == row.version)
        .values(warning_count=count, warning_inputs=inputs, updated_at=RevisionGuide.updated_at)
    )
    await db.commit()
    return stored.rowcount > 0


# -- read -----------------------------------------------------------------


def _head_json(ctx: Context, **more) -> str:
    """The fields of a ``GuideOut`` that are not its sections, without the ``}``."""
    head = GuideOut.model_construct(
        version=ctx.version,
        revision_id=ctx.revision_id,
        notes=ctx.head["notes"],
        parts=ctx.parts,
        items=ctx.items,
        tools=ctx.head["tools"],
        can_edit=ctx.can_edit,
    )
    out = head.model_dump(mode="json", exclude={"sections", "warnings"}, warnings=False)
    del out["open_comments"]  # only ever in ``more``, from the web app's reads
    return dumps(out | more)[:-1]


def _sections_json(head: dict, steps: dict[str, list[str]]) -> str:
    """Spliced from the stored JSON of the steps: nothing is decoded."""
    out = (
        f'{{"id":{dumps(s["id"])},"title":{dumps(s["title"])},'
        f'"steps":[{",".join(steps.get(s["id"], ()))}]}}'
        for s in head["sections"]
    )
    return f"[{','.join(out)}]"


async def _by_section(db: AsyncSession, revision_id: int, column: str) -> dict[str, list[str]]:
    rows = await store.ordered(db, revision_id, f"s.section_id, {column}")
    out: dict[str, list[str]] = {}
    for _, _, section, value in rows:
        out.setdefault(section, []).append(value)
    return out


@dataclass
class Body:
    """A ready answer, so that no large document is serialised on the loop."""

    version: int
    data: bytes


async def _open_comments(db: AsyncSession, revision_id: int) -> dict[str | None, int]:
    from app.services.guide_comments import open_counts  # imports this module

    return await open_counts(db, revision_id)


async def full_guide(
    db: AsyncSession, actor: Actor, version_id: int, *, comments: bool = False
) -> Body:
    """The whole guide, shaped as ``GuideOut``. An emptied one is returned, so
    that its version can be updated (see ``has_guide``)."""
    model, revision_id, row = await open_guide(db, actor, version_id)
    await db.commit()  # never wait for a slot holding a connection
    async with large(row.size):
        async with snapshot(db):  # read again: it may have been saved since
            _, _, row = await open_guide(db, actor, version_id)
            ctx = await _context(db, actor, model, revision_id, row.version, row.doc)
            warnings = await capped_warnings(db, ctx)
            steps = await _by_section(db, revision_id, "s.content::text")
            more: dict = {}
            if comments:
                more["open_comments"] = sum((await _open_comments(db, revision_id)).values())

        def build() -> bytes:
            listed = [w.model_dump(mode="json") for w in warnings]
            start = _head_json(ctx, warnings=listed, **more)
            return f'{start},"sections":{_sections_json(ctx.head, steps)}}}'.encode()

        return Body(row.version, await anyio.to_thread.run_sync(build))


_STEP_OUT = "(s.content || jsonb_build_object('section', s.section_id, 'version', s.version))::text"


async def steps_page(
    db: AsyncSession,
    revision_id: int,
    version: int,
    ids: list[str] | None,
    cursor: str | None,
    limit: int | None,
) -> tuple[list[str], str | None]:
    """Full steps as JSON, in document order: those of ``ids``, or a page."""
    if ids is not None:
        if cursor is not None or limit is not None:
            raise _invalid("ids", "ids does not go with cursor or limit")
        if len(ids) > _MAX_PAGE_STEPS:
            raise _invalid("ids", f"at most {_MAX_PAGE_STEPS} ids")
        rows = await store.ordered(db, revision_id, _STEP_OUT, ids=ids)
        return [r[2] for r in rows], None
    limit = _limit(limit, _PAGE_STEPS, _MAX_PAGE_STEPS)
    key = _cursor(cursor, version, 2)
    after = None if key is None else (key[0], key[1])
    rows = await store.ordered(db, revision_id, _STEP_OUT, after=after, limit=limit + 1)
    next_ = None
    if len(rows) > limit:
        next_ = f"{version}.{rows[limit - 1][0]}.{rows[limit - 1][1]}"
    return [r[2] for r in rows[:limit]], next_


async def motion_page(
    db: AsyncSession, revision_id: int, version: int, cursor: str | None, limit: int | None
) -> tuple[list[dict], str | None]:
    """Actions without their texts. A key is ``(section, step, actions done)``."""
    limit = _limit(limit, _PAGE_ACTIONS, _MAX_PAGE_ACTIONS)
    key = _cursor(cursor, version, 3)
    after, done = None, 0
    if key is not None:
        after, done = (key[0], key[1] - 1), key[2]
    out: list[dict] = []
    while True:
        # A step has at least none of the actions asked for: a few at a time.
        rows = await store.ordered(
            db, revision_id, "s.step_id, s.motion::text", after=after, limit=50
        )
        for ord_, position, step, raw in rows:
            actions = await anyio.to_thread.run_sync(json.loads, raw)
            skip = done if key is not None and (ord_, position) == (key[0], key[1]) else 0
            take = actions[skip : skip + limit - len(out)]
            out += [{**a, "step": step} for a in take]
            if len(out) == limit:
                used = skip + len(take)
                return out, f"{version}.{ord_}.{position}.{used}"
        if len(rows) < 50:
            return out, None
        after = (rows[-1][0], rows[-1][1])


# -- answers in parts -----------------------------------------------------

# Each returns ``(ETag, body)``; the body is None when the caller's copy is
# current, decided before any step is read.


def fresh(if_none_match: str | None, tag: str) -> bool:
    found = (t.strip().removeprefix("W/") for t in (if_none_match or "").split(","))
    return tag in found


async def _count_later(settings: Settings, revision_id: int, inputs: str) -> None:
    """Once per state of the inputs, however often the outline is read."""
    from app.tasks.assembly_views import count_guide_warnings  # imports this module

    client = get_async_redis(settings.redis_url)
    try:
        key = f"guide_warnings:{revision_id}:{inputs}"
        if await client.set(key, "1", nx=True, ex=60):
            send = functools.partial(count_guide_warnings.apply_async, args=[revision_id])
            await anyio.to_thread.run_sync(send)
    except Exception:
        logger.warning("could not queue a warning count", exc_info=True)
    finally:
        await client.aclose()


def _tag(version: int, *built_from: str) -> str:
    digest = hashlib.sha256("\0".join(built_from).encode()).hexdigest()[:16]
    return f'"v{version}.{digest}"'


async def _open_written(db: AsyncSession, actor: Actor, version_id: int):
    """``open_guide``; an emptied guide is none, its ETag still given."""
    model, revision_id, row = await open_guide(db, actor, version_id)
    if is_blank(row.doc):
        raise no_guide(version_id, {"ETag": f'"v{row.version}"'})
    return model, revision_id, row


async def stored_count(db: AsyncSession, settings: Settings, ctx: Context, row) -> int | None:
    """The warning count if it still holds; else it is asked for."""
    inputs = await warning_inputs(db, ctx)
    if row.warning_inputs == inputs:
        return row.warning_count
    await _count_later(settings, ctx.revision_id, inputs)
    return None


@_consistent
async def read_outline(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    if_none_match: str | None,
    comments: bool = False,
) -> tuple[str, bytes | None]:
    """``comments``: with the counts of open ones (the web app only)."""
    model, revision_id, row = await _open_written(db, actor, version_id)
    # Everything the answer is built from but the steps, which the version covers.
    ctx = await _context(db, actor, model, revision_id, row.version, row.doc)
    count = await stored_count(db, settings, ctx, row)
    more: dict = {"warning_count": count}
    counted = ""
    column = "s.summary || jsonb_build_object('version', s.version)"
    if comments:
        found = await _open_comments(db, revision_id)
        more["open_comments"] = sum(found.values())
        counted = repr(sorted((k or "", n) for k, n in found.items()))
        column += (
            " || jsonb_build_object('open_comments', (select count(*) from guide_comments c "
            "where c.revision_id = s.revision_id and c.step_id = s.step_id "
            "and c.resolved_at is null))"
        )
    start = _head_json(ctx, **more)
    tag = _tag(row.version, start, counted)
    if fresh(if_none_match, tag):
        return tag, None
    steps = await _by_section(db, revision_id, f"({column})::text")
    await db.commit()

    def build() -> bytes:
        return f'{start},"sections":{_sections_json(ctx.head, steps)}}}'.encode()

    return tag, await anyio.to_thread.run_sync(build)


def _page_json(version: int, revision_id: int, name: str, items: str, next_: str | None) -> bytes:
    return (
        f'{{"version":{version},"revision_id":{revision_id},"{name}":{items},'
        f'"next_cursor":{dumps(next_)}}}'
    ).encode()


@_consistent
async def read_steps(
    db: AsyncSession,
    actor: Actor,
    version_id: int,
    ids: str | None,
    cursor: str | None,
    limit: int | None,
    if_none_match: str | None,
) -> tuple[str, bytes | None]:
    _, revision_id, row = await _open_written(db, actor, version_id)
    tag = f'"v{row.version}"'
    if fresh(if_none_match, tag):
        return tag, None
    wanted = None if ids is None else ids.split(",")
    steps, next_ = await steps_page(db, revision_id, row.version, wanted, cursor, limit)
    await db.commit()
    items = f"[{','.join(steps)}]"
    return tag, _page_json(row.version, revision_id, "steps", items, next_)


@_consistent
async def read_motion(
    db: AsyncSession,
    actor: Actor,
    version_id: int,
    cursor: str | None,
    limit: int | None,
    if_none_match: str | None,
) -> tuple[str, bytes | None]:
    _, revision_id, row = await _open_written(db, actor, version_id)
    tag = f'"v{row.version}"'
    if fresh(if_none_match, tag):
        return tag, None
    actions, next_ = await motion_page(db, revision_id, row.version, cursor, limit)
    await db.commit()
    items = await anyio.to_thread.run_sync(dumps, actions)
    return tag, _page_json(row.version, revision_id, "actions", items, next_)


@_consistent
async def read_warnings(
    db: AsyncSession,
    actor: Actor,
    version_id: int,
    cursor: str | None,
    limit: int | None,
    if_none_match: str | None,
) -> tuple[str, bytes | None]:
    model, revision_id, row = await _open_written(db, actor, version_id)
    ctx = await _context(db, actor, model, revision_id, row.version, row.doc)
    names = repr([i.name for i in ctx.items])  # in the messages, not in the count
    tag = _tag(row.version, await warning_inputs(db, ctx), names)
    if fresh(if_none_match, tag):
        return tag, None
    found, next_ = await warnings_page(db, ctx, cursor, limit)
    await db.commit()
    items = dumps([w.model_dump(mode="json") for w in found])
    return tag, _page_json(row.version, revision_id, "warnings", items, next_)


# -- write: rules ---------------------------------------------------------


def _check_document(doc: GuideIn, data: dict) -> None:
    errors: list[tuple[tuple, str]] = []
    for where in (*_LISTS, "sections"):
        errors += assemblies._duplicates(getattr(doc, where), "id", where)

    def unique(seen: set, value: str, loc: tuple) -> None:
        if value in seen:
            errors.append((loc, f"duplicate id {value!r}"))
        seen.add(value)

    ids = {"item": {i.id for i in doc.items}, "part": {p.id for p in doc.parts}}
    steps: set[str] = set()
    actions: set[str] = set()
    for loc, _, step in _steps(data):
        unique(steps, step["id"], (*loc, "id"))
        errors += _unknown_uses(loc, step, ids)
    for loc, _, step in _steps(data):
        for k, action in enumerate(step["actions"]):
            unique(actions, action["id"], (*loc, "actions", k, "id"))
    if errors:
        raise ValidationOpError("invalid", errors[:_MAX_ERRORS])


def _check_places(
    steps: Iterable[tuple[tuple, dict]],
    items: dict[str, int | None],
    taken: set[str],
    components: dict[str, dict],
    old: set[str],
    shapeless: set[str],
) -> dict[str, int]:
    """The pieces in each place of ``steps``. ``items``: hardware id by item;
    ``taken``: places of other steps; ``old``: places before this save;
    ``shapeless``: items with nothing to draw them by; only new places of them
    are refused, so that a guide whose file was removed can still be saved."""
    found: dict[str, int] = {}
    errors: dict[str, list] = {}

    def fail(code: str, loc: tuple, message: str) -> None:
        errors.setdefault(code, []).append((loc, message))

    for loc, step in steps:
        for k, action in enumerate(step["actions"]):
            for n, place in enumerate(action.get("places") or ()):
                where = (*loc, "actions", k, "places", n)
                pid, item = place["id"], place["item"]
                if pid in found or pid in taken:
                    fail("place_id_taken", (*where, "id"), f"another place is {pid!r}")
                elif pid in components and pid not in old:
                    fail("place_id_taken", (*where, "id"), f"a component is {pid!r}")
                found[pid] = len(place["at"])
                if items.get(item) is None:
                    message = f"{item!r} is not a catalogue item of this guide"
                    fail("place_needs_hardware", (*where, "item"), message)
                elif item in shapeless and pid not in old:
                    message = f"{item!r} has no size and no CAD file to draw it by"
                    fail("no_shape", (*where, "item"), message)
                if not any(place["axis"]):
                    fail("bad_axis", (*where, "axis"), "the axis must not be zero")
    for code, found_errors in errors.items():
        raise ValidationOpError(code, found_errors[:_MAX_ERRORS])
    return found


def _shapeless(catalogue: dict, items: Iterable[dict]) -> set[str]:
    out = set()
    for item in items:
        if (row := catalogue.get(item["hardware_id"])) is None:
            continue
        cad = hardware.drawn(row, item.get("source_id")).cad_state
        if cad not in ("ready", "pending") and not hardware_shapes.shape(row.category, row.spec):
            out.add(item["id"])
    return out


_ORDER = (
    # A move of a place, or another use of its id, before or in its own action.
    "from guide_uses p "
    "join guide_steps ps on ps.revision_id = p.revision_id and ps.step_id = p.step_id "
    "join sec a on a.id = ps.section_id "
    "join guide_uses c on c.revision_id = p.revision_id and c.kind = 'component' "
    "and c.ref = p.ref "
    "join guide_steps cs on cs.revision_id = c.revision_id and cs.step_id = c.step_id "
    "join sec b on b.id = cs.section_id "
    "where p.revision_id = :revision and p.kind = 'place' "
    "and (b.ord, cs.position, c.seq) < (a.ord, ps.position, p.seq) "
)


async def _check_place_refs(
    db: AsyncSession,
    revision_id: int,
    refs: set[str] | None,
    lost: set[str],
    components: dict[str, dict],
) -> None:
    """Once steps, uses and sections are written. ``lost``: places that were;
    ``refs``: the ids whose order may have changed, ``None`` for all."""
    if gone := lost - components.keys():
        place = (
            select(GuideUse.ref)
            .where(GuideUse.revision_id == revision_id, GuideUse.kind == "place")
            .where(store.among(GuideUse.ref, gone))
        )
        stmt = (
            select(GuideUse.step_id, GuideUse.ref)
            .where(GuideUse.revision_id == revision_id, GuideUse.kind == "component")
            .where(store.among(GuideUse.ref, gone), GuideUse.ref.not_in(place))
            .order_by(GuideUse.id)
            .limit(_MAX_ERRORS)
        )
        if used := (await db.execute(stmt)).all():
            raise ValidationOpError(
                "place_in_use",
                [(("steps", step), f"still moves the place {ref!r}") for step, ref in used],
            )
    if refs is not None and not refs:
        return
    sql = f"{store.WITH_SECTIONS}select distinct c.step_id, c.ref {_ORDER}"
    params: dict = {"revision": revision_id}
    if refs is not None:
        sql += "and p.ref = any(:refs) "
        params["refs"] = list(refs)
    if early := (await db.execute(text(f"{sql}limit {_MAX_ERRORS}"), params)).all():
        raise ValidationOpError(
            "place_not_yet",
            [
                (("steps", step), f"moves {ref!r} before the action after the one placing it")
                for step, ref in early
            ],
        )


async def _place_counts(
    db: AsyncSession, revision_id: int, refs: set[str] | None = None
) -> dict[str, int]:
    """Stored places: pieces by id."""
    stmt = select(GuideUse.ref, GuideUse.quantity).where(
        GuideUse.revision_id == revision_id, GuideUse.kind == "place"
    )
    if refs is not None:
        stmt = stmt.where(store.among(GuideUse.ref, refs))
    return {ref: int(n) for ref, n in (await db.execute(stmt)).all()}


def _unknown_uses(loc: tuple, step: dict, ids: dict[str, set]) -> list:
    return [
        ((*loc, key, n, ref), f"unknown {ref} {use[ref]!r}")
        for key, ref in (("hardware", "item"), ("parts", "part"))
        for n, use in enumerate(step[key])
        if use[ref] not in ids[ref]
    ]


@dataclass
class Stored:
    """What the guide referred to before this save."""

    components: set[str]
    placements: set[str]  # ``index:component``
    photos: set[str]
    hardware: set[int]


async def _stored_refs(
    db: AsyncSession, revision_id: int, head: dict, steps: Sequence[dict] | None = None
) -> Stored:
    """All of them, or only those ``steps`` name."""
    stmt = (
        select(GuideUse.kind, GuideUse.ref)
        .where(
            GuideUse.revision_id == revision_id,
            GuideUse.kind.in_(("component", "placement", "photo")),
        )
        .distinct()
    )
    if steps is not None:
        refs = await anyio.to_thread.run_sync(
            lambda: {ref for step in steps for _, ref, _, _ in store.uses(step)}
        )
        stmt = stmt.where(store.among(GuideUse.ref, refs))
    found: dict[str, set[str]] = {"component": set(), "placement": set(), "photo": set()}
    if steps is None or steps:
        for kind, ref in await db.execute(stmt):
            found[kind].add(ref)
    hardware_ids = {i["hardware_id"] for i in head["items"]}
    return Stored(found["component"], found["placement"], found["photo"], hardware_ids)


def _check_new_uses(
    steps: Iterable[tuple[tuple, dict]],
    items: list[dict],
    old: Stored,
    components: dict[str, dict],
    files: dict,
    catalogue: dict[int, HardwareItem],
    places: dict[str, int],
) -> None:
    """Components, placements, photos and hardware not stored before must exist."""
    errors: list[tuple[tuple, str]] = []
    for loc, step in steps:
        for k, action in enumerate(step["actions"]):
            for kind, n, entry in _named(action):
                where = (*loc, "actions", k, kind, n)
                cid = entry["component"]
                component = components.get(cid)
                if component is None and cid in places:
                    if kind == "adds":
                        message = f"{cid!r} is a place: it is moved, not added"
                        errors.append(((*where, "component"), message))
                    for p in entry["placements"] or []:
                        if p >= places[cid]:
                            message = f"{cid!r} has no piece {p}"
                            errors.append(((*where, "placements"), message))
                    continue
                if component is None and cid not in old.components:
                    errors.append(((*where, "component"), f"no component {cid!r}"))
                    continue
                count = len(component["placements"]) if component else 0
                for p in entry["placements"] or []:
                    if p >= count and f"{p}:{cid}" not in old.placements:
                        errors.append(((*where, "placements"), f"{cid!r} has no placement {p}"))
        for n, photo in enumerate(step["photos"]):
            if photo["path"] not in files and photo["path"] not in old.photos:
                where = (*loc, "photos", n, "path")
                errors.append((where, f"no file {photo['path']!r} in this version"))
    for i, item in enumerate(items):
        hid = item["hardware_id"]
        if hid is not None and hid not in catalogue and hid not in old.hardware:
            errors.append((("items", i, "hardware_id"), f"no hardware {hid}"))
    if errors:
        raise ValidationOpError("unknown_ref", errors[:_MAX_ERRORS])


def _name_makers(items: list[dict], catalogue: dict[int, HardwareItem]) -> None:
    """``brand`` and ``part_number`` become the ``source_id`` they name."""
    errors: list[tuple[tuple, str]] = []
    for i, item in enumerate(items):
        brand, number = item.pop("brand", None), item.pop("part_number", None)
        if item.pop("spec", None) is not None:  # resolved before, where keys allow it
            message = "taken by the library API and MCP only: send hardware_id"
            errors.append((("items", i, "spec"), message))
        entry = catalogue.get(item["hardware_id"])
        if entry is None:
            continue
        if brand or number:
            key = hardware.maker_key(brand, number)
            item["source_id"] = next((s.id for s in entry.sources if s.maker_key == key), None)
            if item["source_id"] is None:
                message = "the entry lists no such maker: add it to the catalogue first"
                errors.append((("items", i, "brand"), message))
        elif (sid := item.get("source_id")) is not None and all(s.id != sid for s in entry.sources):
            errors.append((("items", i, "source_id"), f"no maker {sid} of this entry"))
    if errors:
        raise ValidationOpError("unknown_ref", errors[:_MAX_ERRORS])


async def _seal(
    db: AsyncSession,
    targets: assemblies.Targets,
    old: dict,
    data: dict,
    catalogue: dict,
    accept_changed: bool,
) -> None:
    """Add to the new head what is kept of the files and the catalogue."""
    by_ref: dict[tuple, dict] = {}
    by_id: dict[tuple, dict] = {}
    for p in old["parts"]:
        by_ref.setdefault(_ref(p["ref"]), p)
        by_id[(p["id"], *_ref(p["ref"]))] = p
    for part in data["parts"]:
        ref = part["ref"]
        was = by_id.get((part["id"], *_ref(ref))) or by_ref.get(_ref(ref))
        if was is None:
            seen = await assemblies._snapshot(targets, ref)
        else:
            seen = was.get("seen")
            if accept_changed and (await _resolve(targets, ref, seen))["status"] == "changed":
                seen = await assemblies._snapshot(targets, ref)
        part["seen"] = seen
    _name_makers(data["items"], catalogue)
    names = {i["hardware_id"]: i.get("hardware_name") for i in old["items"]}
    before = {i["id"]: i for i in old["items"]}
    for item in data["items"]:
        entry = catalogue.get(item["hardware_id"])
        old_name = names.get(item["hardware_id"])
        item["hardware_name"] = entry.name if entry else old_name
        # A name read back unchanged is not a custom name.
        shown = {item["hardware_name"], old_name}
        if was := before.get(item["id"]):
            old_entry = catalogue.get(was["hardware_id"])
            shown |= {was.get("hardware_name"), old_entry.name if old_entry else None}
        if item["hardware_id"] is not None and item["name"] in shown:
            item["name"] = None


async def _check_parts(targets: assemblies.Targets, old: dict, parts: list[dict]) -> None:
    known = {_ref(p["ref"]) for p in old["parts"]}
    await assemblies.check_new_refs(
        targets,
        [
            (("parts", i, "ref"), *_ref(p["ref"]))
            for i, p in enumerate(parts)
            if _ref(p["ref"]) not in known
        ],
    )


async def _conflict(db: AsyncSession, revision_id: int, row, expected_version: int) -> OpError:
    """412 with the current version and the steps changed since the one sent."""
    try:
        assemblies.check_version(row.version if row else None, expected_version)
    except OpError as exc:
        if row is not None:
            changed = set(
                await db.scalars(
                    select(GuideStep.step_id).where(
                        GuideStep.revision_id == revision_id,
                        GuideStep.version > expected_version,
                    )
                )
            )
            removed = row.doc.get("removed", {})
            changed |= {k for k, v in removed.items() if v > expected_version}
            exc.extra = {"version": row.version, "changed_steps": sorted(changed)}
        return exc
    raise AssertionError("the versions match")


async def _write_target(db: AsyncSession, actor: Actor, version_id: int, expected: int):
    """``(model, revision id, locked head row or None)``."""
    if actor.revalidate is not None:
        await actor.revalidate(db)
    model, revision = await writable_version(db, actor, version_id)
    row = await head_row(db, revision.id, lock=True)
    if (row.version if row else 0) != expected:
        raise await _conflict(db, revision.id, row, expected)
    return model, revision.id, row


_EMPTY = {"notes": [], "parts": [], "items": [], "tools": [], "sections": []}


async def _save_head(
    db: AsyncSession,
    actor: Actor,
    revision_id: int,
    row,
    head: dict,
    size: int,
    placed: bool,
) -> int:
    """``placed``: places were written, against the assembly as it is now."""
    if size + len(dumps(head).encode()) > GUIDE_MAX_BODY:
        raise _too_large()
    values = {
        "doc": head,
        "size": size,
        "version": row.version + 1 if row else 1,
        "warning_count": None,
        "warning_inputs": None,
        "places_layout": await _layout(db, revision_id)
        if placed
        else (row.places_layout if row else None),
        "updated_by_user_id": actor.user_id,
        "updated_at": func.now(),
    }
    if row is None:
        await db.execute(insert(RevisionGuide).values(revision_id=revision_id, **values))
    else:
        where = RevisionGuide.revision_id == revision_id
        await db.execute(update(RevisionGuide).where(where).values(**values))
    return values["version"]


def _removed(old: dict, gone: Iterable[str], present: Iterable[str], version: int) -> dict:
    out = {**old.get("removed", {}), **dict.fromkeys(gone, version)}
    for sid in present:
        out.pop(sid, None)
    return dict(list(out.items())[-_MAX_REMOVED:])


# -- write: the whole guide -----------------------------------------------


def _prepare(body: bytes | dict) -> tuple[GuideIn, dict]:
    """A whole document, parsed and checked against itself. Dumped step by
    step, so that other threads run in between."""
    doc = parse_body(GuideIn, body, GUIDE_MAX_BODY)
    data = doc.model_dump(mode="json", exclude={"accept_changed", "sections"})
    data["sections"] = [
        {"id": s.id, "title": s.title, "steps": [t.model_dump(mode="json") for t in s.steps]}
        for s in doc.sections
    ]
    _check_document(doc, data)
    return doc, data


async def replace_guide(
    db: AsyncSession,
    actor: Actor,
    version_id: int,
    body: bytes | dict,
    expected_version: int,
    specs: hardware.ItemSpecs | None = None,
) -> int:
    """Create (``expected_version`` 0) or replace the current version's guide;
    returns the new version. Steps are written in batches."""
    await db.commit()  # never wait for a slot holding a connection
    async with large(len(body) if isinstance(body, bytes) else 0):
        doc, data = await anyio.to_thread.run_sync(_prepare, body)
        _, revision_id, row = await _write_target(db, actor, version_id, expected_version)
        old = row.doc if row else _EMPTY
        targets = await assemblies.version_targets(db, revision_id)
        await _check_parts(targets, old, data["parts"])
        if specs:
            await specs.resolve(db, data["items"])
        # The old entries too: their names may be what was read back.
        catalogue = await _catalogue(db, [*data["items"], *old["items"]], lock=True)
        components = await _components(db, revision_id)
        was_placed = set(await _place_counts(db, revision_id))
        places = await anyio.to_thread.run_sync(
            _check_places,
            ((loc, step) for loc, _, step in _steps(data)),
            {i["id"]: i["hardware_id"] for i in data["items"]},
            set(),
            components,
            was_placed,
            _shapeless(catalogue, data["items"]),
        )
        await anyio.to_thread.run_sync(
            _check_new_uses,
            ((loc, step) for loc, _, step in _steps(data)),
            data["items"],
            await _stored_refs(db, revision_id, old),
            components,
            targets.files,
            catalogue,
            places,
        )
        sections = data.pop("sections")
        head = data | {"sections": [{"id": s["id"], "title": s["title"]} for s in sections]}
        await _seal(db, targets, old, head, catalogue, doc.accept_changed)

        version = row.version + 1 if row else 1
        rows = [
            (s["id"], store.FIRST + n * store.GAP, step)
            for s in sections
            for n, step in enumerate(s["steps"])
        ]
        was = set(
            await db.scalars(select(GuideStep.step_id).where(GuideStep.revision_id == revision_id))
        )
        await store.drop_uses(db, revision_id)
        size = done = 0
        placed = doc.accept_changed
        while done < len(rows):
            written, count, moved = await _write_batch(db, revision_id, rows, done, version)
            size, done, placed = size + written, done + count, placed or moved
        gone = was - {step["id"] for _, _, step in rows}
        if gone:
            await store.drop_steps(db, revision_id, list(gone))
        head["removed"] = _removed(old, gone, (s["id"] for _, _, s in rows), version)
        await _save_head(db, actor, revision_id, row, head, size, placed)
        if places or was_placed:
            await _check_place_refs(db, revision_id, None, was_placed - places.keys(), components)
        await db.commit()
        if specs:
            await specs.announce()
        await anyio.to_thread.run_sync(_free_step_by_step, doc, sections, rows)
        return version


def _free_step_by_step(doc: GuideIn, sections: list[dict], rows: list) -> None:
    """Frees a big document a step at a time: all at once, it holds the GIL."""
    del rows[:]
    for section in (*sections, *doc.sections):
        steps = section["steps"] if isinstance(section, dict) else section.steps
        while steps:
            del steps[-1]


def _places_written(before: dict | None, step: dict) -> bool:
    """Whether ``step`` has a place that ``before`` did not have just so."""
    had = [p for _, p in store.places_of(before)] if before else []
    return any(p not in had for _, p in store.places_of(step))


async def _write_batch(
    db: AsyncSession, revision_id: int, rows: list, start: int, version: int
) -> tuple[int, int, bool]:
    """Upsert the next steps of ``rows``; an unchanged one keeps its version.
    Returns their size, number, and whether a place was added or changed."""
    ids = [step["id"] for _, _, step in rows[start : start + BATCH]]
    old = {
        r.step_id: r
        for r in await db.execute(
            select(
                GuideStep.step_id,
                GuideStep.section_id,
                cast(GuideStep.content, Text).label("content"),
                GuideStep.version,
            ).where(GuideStep.revision_id == revision_id, store.among(GuideStep.step_id, ids))
        )
    }

    def build() -> tuple[list[dict], list[dict], bool]:
        new, size, placed = [], 0, False
        for section, position, step in rows[start : start + BATCH]:
            was = old.get(step["id"])
            before = None if was is None else json.loads(was.content)
            placed = placed or _places_written(before, step)
            same = was is not None and was.section_id == section and before == step
            row = store.step_row(
                revision_id, section, position, step, was.version if same else version
            )
            new.append(row)
            size += row["size"]
            if size >= store.BATCH_BYTES:
                break
        steps = [step for _, _, step in rows[start : start + len(new)]]
        return new, store.use_rows(revision_id, steps), placed

    new, uses, placed = await anyio.to_thread.run_sync(build)
    await store.drop_steps(db, revision_id, [r["step_id"] for r in new])
    await db.execute(store.insert_steps(), new)
    await store.add_uses(db, uses)
    return sum(r["size"] for r in new), len(new), placed


# -- write: part of a guide -----------------------------------------------


@dataclass
class Saved:
    version: int
    revision_id: int
    steps: list[str]  # written, as JSON summaries
    removed: list[str]
    warnings: list[GuideWarning]


class _Change:
    """Operations applied in order to the rows they touch and to the head."""

    def __init__(self, db: AsyncSession, revision_id: int, old: dict, size: int) -> None:
        self.db, self.revision_id, self.size = db, revision_id, size
        self.head = {k: old[k] for k in _EMPTY}
        self.head["sections"] = list(self.head["sections"])
        self.by_id = {s["id"]: s for s in self.head["sections"]}
        self.written: dict[str, tuple[int, dict]] = {}  # step id: operation, content
        self.moved: set[str] = set()
        self.removed: set[str] = set()
        kinds = ("part", "item", "component", "place", "placed")
        self.gained: dict[str, set[str]] = {kind: set() for kind in kinds}
        self.placed = False  # a place was added or changed
        self.reordered = False  # sections changed places
        self.replaced: set[str] = set()
        self.n = 0

    def fail(self, message: str, field: str):
        raise ValidationOpError("unknown_ref", [(("operations", self.n, field), message)])

    def _mine(self):
        return GuideStep.revision_id == self.revision_id

    async def _step(self, sid: str, *columns):
        stmt = select(*columns).where(self._mine(), GuideStep.step_id == sid)
        return (await self.db.execute(stmt)).first()

    def section(self, sid: str) -> dict:
        return self.by_id.get(sid) or self.fail(f"no section {sid!r}", "section")

    def place(self, into: list, value: dict, position: int | None) -> None:
        if position is not None and position > len(into):
            self.fail(f"position {position} is past the end ({len(into)})", "position")
        into.insert(len(into) if position is None else position, value)

    async def _room(self, section: str, position: int | None, moving: str) -> int:
        """A stored position for the ``position``-th step of ``section``. No
        other step moves, unless two neighbours have no number left between."""
        there = (self._mine(), GuideStep.section_id == section, GuideStep.step_id != moving)
        if position is not None:
            count = await self.db.scalar(select(func.count()).where(*there))
            if position > count:
                self.fail(f"position {position} is past the end ({count})", "position")
            if position == count:
                position = None
        if position is None:
            last = await self.db.scalar(select(func.max(GuideStep.position)).where(*there))
            return store.FIRST if last is None else last + store.GAP
        at = select(GuideStep.position).where(*there).order_by(GuideStep.position)
        if position == 0:
            return (await self.db.scalar(at.limit(1))) - store.GAP
        below, above = await self.db.scalars(at.offset(position - 1).limit(2))
        if above - below > 1:
            return (below + above) // 2
        await self._spread(section)
        return await self._room(section, position, moving)

    async def _spread(self, section: str) -> None:
        await self.db.execute(
            text(
                "update guide_steps s set position = :first + n.n * :gap from ("
                "select step_id, row_number() over (order by position) as n from guide_steps "
                "where revision_id = :revision and section_id = :section) n "
                "where s.revision_id = :revision and s.step_id = n.step_id"
            ),
            {
                "first": store.FIRST,
                "gap": store.GAP,
                "revision": self.revision_id,
                "section": section,
            },
        )

    async def forget(self, *steps) -> None:
        """Drop what the steps matching ``steps`` refer to, noting it: its
        totals change."""
        ids = select(GuideStep.step_id).where(self._mine(), *steps)
        mine = (GuideUse.revision_id == self.revision_id, GuideUse.step_id.in_(ids))
        stmt = select(GuideUse.kind, GuideUse.ref).distinct()
        stmt = stmt.where(*mine, GuideUse.kind.in_(tuple(self.gained)))
        for kind, ref in await self.db.execute(stmt):
            self.gained[kind].add(ref)
        await self.db.execute(delete(GuideUse).where(*mine))

    async def put_step(self, section: str, step: dict, position: int | None) -> None:
        self.section(section)
        sid = step["id"]
        was = await self._step(sid, GuideStep.section_id, GuideStep.position, GuideStep.size)
        before = None
        if was is not None:
            if was.section_id != section:
                self.fail(f"step {sid!r} is in another section: move it first", "step")
            before = (await self._step(sid, GuideStep.content)).content
        self.placed = self.placed or _places_written(before, step)
        if was is not None and sid not in self.written:
            await self.forget(GuideStep.step_id == sid)
        row = await anyio.to_thread.run_sync(store.step_row, self.revision_id, section, 0, step, 0)
        self.size += row["size"] - (was.size if was else 0)
        if was is not None and position is None:
            row["position"] = was.position
        else:
            row["position"] = await self._room(section, position, sid)
        if was is not None:
            await store.drop_steps(self.db, self.revision_id, [sid])
        await self.db.execute(store.insert_steps(), [row])
        self.written[sid] = (self.n, step)
        self.removed.discard(sid)

    async def move_step(self, sid: str, section: str, position: int | None) -> None:
        self.section(section)
        if await self._step(sid, GuideStep.step_id) is None:
            self.fail(f"no step {sid!r}", "step")
        at = await self._room(section, position, sid)
        await self.db.execute(
            update(GuideStep)
            .where(self._mine(), GuideStep.step_id == sid)
            .values(section_id=section, position=at)
        )
        self.moved.add(sid)

    async def delete_steps(self, *steps) -> None:
        """All the steps matching ``steps``, in one statement."""
        await self.forget(*steps)
        gone = await self.db.execute(
            delete(GuideStep)
            .where(self._mine(), *steps)
            .returning(GuideStep.step_id, GuideStep.size)
        )
        for sid, size in gone.all():
            self.size -= size
            self.written.pop(sid, None)
            self.moved.discard(sid)
            self.removed.add(sid)

    async def apply(self, op) -> None:
        kind, head = op.op, self.head
        sections = head["sections"]
        if kind.startswith("replace_"):
            name = kind.removeprefix("replace_")
            values = getattr(op, name)
            if errors := assemblies._duplicates(values, "id", name):
                raise ValidationOpError("invalid", errors[:_MAX_ERRORS])
            head[name] = [v.model_dump(mode="json") for v in values]
            self.replaced.add(name)
        elif kind == "put_section":
            found = self.by_id.get(op.section.id)
            new = self.by_id[op.section.id] = op.section.model_dump()
            if found is None:
                self.place(sections, new, op.position)
            else:
                at = sections.index(found)
                self.reordered |= op.position not in (None, at)
                sections.remove(found)
                self.place(sections, new, at if op.position is None else op.position)
        elif kind == "move_section":
            found = self.section(op.section)
            sections.remove(found)
            self.place(sections, found, op.position)
            self.reordered = True
        elif kind == "delete_section":
            found = self.section(op.section)
            await self.delete_steps(GuideStep.section_id == op.section)
            sections.remove(found)
            del self.by_id[op.section]
        elif kind == "put_step":
            dump = functools.partial(op.step.model_dump, mode="json")
            step = await anyio.to_thread.run_sync(dump)
            await self.put_step(op.section, step, op.position)
        elif kind == "move_step":
            await self.move_step(op.step, op.section, op.position)
        elif kind == "delete_step":
            if await self._step(op.step, GuideStep.step_id) is None:
                self.fail(f"no step {op.step!r}", "step")
            await self.delete_steps(GuideStep.step_id == op.step)
        else:  # clear
            await self.delete_steps()
            self.head = {k: [] for k in _EMPTY}
            self.by_id = {}
            self.replaced.update(_LISTS)

    async def check(
        self,
        old: dict,
        old_refs: Stored,
        components: dict,
        files: dict,
        catalogue,
        old_places: set[str],
    ):
        """The rules of a whole save, on what was touched and nothing else."""
        errors: list[tuple[tuple, str]] = []
        ids = {"item": {i["id"] for i in self.head["items"]}}
        ids["part"] = {p["id"] for p in self.head["parts"]}
        steps = [(("operations", n, "step"), step) for n, step in self.written.values()]
        for loc, step in steps:
            errors += _unknown_uses(loc, step, ids)
        # An entry that was removed must not be used by a step left alone.
        for key, name in (("part", "parts"), ("item", "items")):
            gone = {e["id"] for e in old[name]} - ids[key]
            if not gone:
                continue
            kinds = (key, "placed") if key == "item" else (key,)
            stmt = (
                select(GuideUse.step_id, GuideUse.ref)
                .where(GuideUse.revision_id == self.revision_id, GuideUse.kind.in_(kinds))
                .where(store.among(GuideUse.ref, gone))
                .where(~store.among(GuideUse.step_id, self.written))
                .limit(_MAX_ERRORS)
            )
            errors += [
                (("steps", step, name), f"unknown {key} {ref!r}")
                for step, ref in await self.db.execute(stmt)
            ]
        errors += await self._action_ids()
        if errors:
            raise ValidationOpError("invalid", errors[:_MAX_ERRORS])
        items = self.head["items"] if "items" in self.replaced else []
        hardware_ids = {i["id"]: i["hardware_id"] for i in self.head["items"]}
        await self._still_hardware(items)
        # Places of the steps left alone, that the written ones name.
        named = {e["component"] for _, step in steps for a in step["actions"] for e in a["moves"]}
        named |= {e["component"] for _, step in steps for a in step["actions"] for e in a["adds"]}
        named |= {p["id"] for _, step in steps for _, p in store.places_of(step)}
        others = await _place_counts(self.db, self.revision_id, named) if named else {}
        mine = await anyio.to_thread.run_sync(
            _check_places,
            steps,
            hardware_ids,
            set(others),
            components,
            old_places,
            _shapeless(catalogue, self.head["items"]),
        )
        await anyio.to_thread.run_sync(
            _check_new_uses, steps, items, old_refs, components, files, catalogue, others | mine
        )

    async def _still_hardware(self, items: list[dict]) -> None:
        """An item made custom must not be placed in a step left alone."""
        custom = {i["id"] for i in items if i["hardware_id"] is None}
        if not custom:
            return
        stmt = (
            select(GuideUse.step_id, GuideUse.ref)
            .where(GuideUse.revision_id == self.revision_id, GuideUse.kind == "placed")
            .where(store.among(GuideUse.ref, custom))
            .where(~store.among(GuideUse.step_id, self.written))
            .limit(_MAX_ERRORS)
        )
        if used := (await self.db.execute(stmt)).all():
            raise ValidationOpError(
                "place_needs_hardware",
                [(("steps", step, "items"), f"{ref!r} is placed here") for step, ref in used],
            )

    async def _action_ids(self) -> list[tuple[tuple, str]]:
        """Unique among the touched steps, then against the others' rows."""
        errors, mine = [], {}
        for n, step in self.written.values():
            for k, action in enumerate(step["actions"]):
                loc = ("operations", n, "step", "actions", k, "id")
                if action["id"] in mine:
                    errors.append((loc, f"duplicate id {action['id']!r}"))
                mine[action["id"]] = loc
        if mine:
            stmt = select(GuideUse.ref).where(
                GuideUse.revision_id == self.revision_id,
                GuideUse.kind == "action",
                store.among(GuideUse.ref, mine),
            )
            errors += [(mine[r], f"duplicate id {r!r}") for r in await self.db.scalars(stmt)]
        return errors

    async def finish(self, version: int) -> None:
        written = [step for _, step in self.written.values()]
        rows = await anyio.to_thread.run_sync(store.use_rows, self.revision_id, written)
        await store.add_uses(self.db, rows)
        for row in rows:
            if row["kind"] in self.gained:
                self.gained[row["kind"]].add(row["ref"])
        if self.moved:  # their order changed, not what they refer to
            stmt = select(GuideUse.kind, GuideUse.ref).where(
                GuideUse.revision_id == self.revision_id,
                GuideUse.kind.in_(("place", "component")),
                store.among(GuideUse.step_id, self.moved),
            )
            for kind, ref in await self.db.execute(stmt):
                self.gained[kind].add(ref)
        touched = [*self.written, *self.moved]
        if touched:
            where = (self._mine(), store.among(GuideStep.step_id, touched))
            await self.db.execute(update(GuideStep).where(*where).values(version=version))


async def change_guide(
    db: AsyncSession,
    actor: Actor,
    version_id: int,
    body: bytes | dict,
    expected_version: int,
    specs: hardware.ItemSpecs | None = None,
) -> Saved:
    """Apply operations to the guide, all or nothing, under the rules of a save."""
    await db.commit()
    async with large(len(body) if isinstance(body, bytes) else 0):
        patch = await anyio.to_thread.run_sync(parse_body, GuidePatchIn, body, GUIDE_MAX_BODY)
        model, revision_id, row = await _write_target(db, actor, version_id, expected_version)
        old = row.doc if row else _EMPTY
        version = row.version + 1 if row else 1
        # Asked before anything is changed: what the new steps name already.
        incoming = await anyio.to_thread.run_sync(
            lambda: [
                op.step.model_dump(mode="json") for op in patch.operations if op.op == "put_step"
            ]
        )
        old_refs = await _stored_refs(db, revision_id, old, incoming)
        if specs:
            listed = [i for op in patch.operations if op.op == "replace_items" for i in op.items]
            await specs.resolve(db, listed)

        change = _Change(db, revision_id, old, row.size if row else 0)
        # Before the operations drop the uses of what they touch.
        named = {
            e["component"] for step in incoming for a in step["actions"] for e in a["moves"]
        } | {p["id"] for step in incoming for _, p in store.places_of(step)}
        old_places = set(await _place_counts(db, revision_id, named)) if named else set()
        for change.n, op in enumerate(patch.operations):
            await change.apply(op)
        head = change.head

        targets = await assemblies.version_targets(db, revision_id)
        if "parts" in change.replaced:
            await _check_parts(targets, old, head["parts"])
        catalogue = await _catalogue(db, [*head["items"], *old["items"]], lock=True)
        components = await _components(db, revision_id)
        await change.check(old, old_refs, components, targets.files, catalogue, old_places)
        if change.replaced & {"parts", "items"} or patch.accept_changed:
            head["parts"] = [{k: v for k, v in p.items() if k != "seen"} for p in head["parts"]]
            head["items"] = [dict(i) for i in head["items"]]
            await _seal(db, targets, old, head, catalogue, patch.accept_changed)
        await change.finish(version)
        head["removed"] = _removed(old, change.removed, change.written, version)
        placed = change.placed or patch.accept_changed
        await _save_head(db, actor, revision_id, row, head, change.size, placed)
        await _check_place_refs(
            db,
            revision_id,
            None if change.reordered else change.gained["place"] | change.gained["component"],
            change.gained["place"],
            components,
        )

        touched = [*change.written, *change.moved]
        ctx = await _context(db, actor, model, revision_id, version, head, targets)
        changed_of = {
            name: {e["id"] for e in head[name]} if name in change.replaced else set()
            for name in ("parts", "items")
        }
        scope = Scope(
            steps=touched,
            parts=changed_of["parts"] | change.gained["part"],
            items=changed_of["items"] | change.gained["item"] | change.gained["placed"],
            components=change.gained["component"],
        )
        warnings = await capped_warnings(db, ctx, scope)
        steps: list[str] = []
        if touched:
            column = (
                "(s.summary || jsonb_build_object('version', s.version, "
                "'section', s.section_id))::text"
            )
            steps = [r[2] for r in await store.ordered(db, revision_id, column, ids=touched)]
        await db.commit()
        return Saved(version, revision_id, steps, sorted(change.removed), warnings)


def saved_json(saved: Saved) -> bytes:
    start = dumps(
        {
            "version": saved.version,
            "revision_id": saved.revision_id,
            "removed": saved.removed,
            "warnings": [w.model_dump(mode="json") for w in saved.warnings],
        }
    )[:-1]
    return f'{start},"steps":[{",".join(saved.steps)}]}}'.encode()


# -- export ---------------------------------------------------------------


_CSV = (
    "type",
    "name",
    "quantity",
    "unit",
    "details",
    "material",
    "color",
    "file",
    "part",
    "brand",
    "part_number",
    "unit_cost",
    "line_cost",
    "url",
    "notes",
)


async def parts_csv(
    db: AsyncSession, settings: Settings, actor: Actor, version_id: int
) -> tuple[str, bytes]:
    """``(file name, content)``: everything needed, one table. Cells that a
    spreadsheet would run as a formula are quoted."""
    model, revision_id, row = await open_guide(db, actor, version_id)
    if is_blank(row.doc):
        raise no_guide(version_id)
    guide = await _context(db, actor, model, revision_id, row.version, row.doc)
    rows = [
        {
            "type": "printed",
            "name": p.name,
            "quantity": p.quantity,
            "material": p.material,
            "color": p.color,
            "file": p.ref.path,
            "part": p.ref.part,
            "notes": p.print_notes,
        }
        for p in guide.parts
    ]
    for i in guide.items:
        cost = i.unit_cost
        rows.append(
            {
                "type": "bought",
                "name": i.name,
                "quantity": _plain(_exact(i.quantity)),
                "unit": i.unit,
                "details": i.details,
                "brand": i.source.brand if i.source else None,
                "part_number": i.source.part_number if i.source else None,
                "unit_cost": None if cost is None else _plain(_exact(cost)),
                "line_cost": None if cost is None else _plain(_exact(cost) * _exact(i.quantity)),
                "url": i.url,
                "notes": i.notes,
            }
        )
    tools = guide.head["tools"]
    rows += [{"type": "tool", "name": t["name"], "notes": t["used_for"]} for t in tools]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_CSV)
    for r in rows:
        w.writerow([csv_safe(v) if isinstance(v := r.get(c), str) else v for c in _CSV])
    return f"{model.name}-parts.csv", ("\ufeff" + buf.getvalue()).encode("utf-8", "replace")

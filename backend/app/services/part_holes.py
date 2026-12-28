"""Round holes of an assembly's parts, in assembly coordinates, so that
hardware can be placed by those who cannot see the model.

Each part mesh is searched once by a cpu task (``pipeline.holes``) and kept in
``part_holes`` by blob; placements are applied on read. A read queues what is
missing, lists it in ``pending`` and is told over SSE when it is there."""

from __future__ import annotations

import functools
import logging

import anyio
import numpy as np
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import Derivative, PartHoles
from app.models.enums import DerivativeKind, DerivativeStatus
from app.pipeline import holes as finder
from app.schemas.assemblies import AssemblyHolesOut
from app.services import assemblies, assembly_views
from app.services.assemblies import ValidationOpError
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version
from app.services.redis_pool import get_async_redis

logger = logging.getLogger(__name__)

EVENT = "assembly.holes"
LOCK_TTL_S = 15 * 60
_DEFAULT_LIMIT, _MAX_LIMIT = 100, 500
_MAX_QUEUED = 100  # new searches asked for by one read


def redis_keys(blob_hash: str, part_key: str) -> tuple[str, str, str]:
    """``(queued, attempts, revisions waiting)`` of one search."""
    base = f"part_holes:{finder.VERSION}:{blob_hash}:{part_key}"
    return f"{base}:lock", f"{base}:attempts", f"{base}:waiting"


def failed_key(blob_hash: str, part_key: str) -> str:
    """Set while a part that could not be read is not asked for again."""
    return f"part_holes:{finder.VERSION}:{blob_hash}:{part_key}:failed"


async def _gave_up(settings: Settings, wanted: list[tuple]) -> set[tuple]:
    if not wanted:
        return set()
    client = get_async_redis(settings.redis_url)
    try:
        found = await client.mget([failed_key(k[0], k[1]) for k in wanted])
    finally:
        await client.aclose()
    return {(k[0], k[1]) for k, value in zip(wanted, found, strict=True) if value}


async def _queue(settings: Settings, revision_id: int, wanted: list[tuple]) -> None:
    """``wanted``: ``(blob hash, part key, GLB node)``."""
    from app.tasks.assembly_views import find_part_holes  # imports this module

    client = get_async_redis(settings.redis_url)
    queued = 0
    try:
        for blob_hash, part_key, node in wanted:
            lock, _, waiting = redis_keys(blob_hash, part_key)
            await client.sadd(waiting, revision_id)
            await client.expire(waiting, LOCK_TTL_S)
            if queued >= _MAX_QUEUED or not await client.set(lock, "1", nx=True, ex=LOCK_TTL_S):
                continue
            queued += 1
            send = functools.partial(find_part_holes.apply_async, args=[blob_hash, part_key, node])
            try:
                await anyio.to_thread.run_sync(send)
            except Exception:
                logger.warning("could not queue a hole search", exc_info=True)
                await client.delete(lock)
    finally:
        await client.aclose()


def _cursor(cursor: str | None, version: int) -> tuple[int, int, int]:
    """``v.component.placement.hole``: where to go on."""
    if cursor is None:
        return (0, 0, 0)
    found = cursor.split(".")
    if len(found) != 4 or not all(v.isdecimal() and len(v) <= 9 for v in found):
        raise ValidationOpError("invalid", [(("cursor",), "not a cursor from this list")])
    if int(found[0]) != version:
        raise OpError(
            status.HTTP_409_CONFLICT,
            "assembly_changed",
            "the assembly changed since this cursor was given: start again without one",
        )
    return int(found[1]), int(found[2]), int(found[3])


async def _resolve(db: AsyncSession, revision_id: int, chosen: list[tuple[int, dict]]):
    """``(component number, component, search key or None, pending)``."""
    targets = await assemblies.version_targets(db, revision_id)
    found = [(n, c, await assemblies._resolve(targets, c["ref"], c.get("seen"))) for n, c in chosen]
    whole = {r["blob_hash"] for _, c, r in found if c["ref"]["part"] is None and "blob_hash" in r}
    stmt = select(Derivative.blob_hash, Derivative.status).where(
        Derivative.blob_hash.in_(whole), Derivative.kind == DerivativeKind.GLB
    )
    glbs = dict((await db.execute(stmt)).all())
    out = []
    for n, component, state in found:
        part = component["ref"]["part"]
        key, pending = None, state["status"] == "pending"
        if state["status"] in ("ok", "changed"):
            if part is not None:
                key = (state["blob_hash"], part, state["node"])
            elif glbs.get(state["blob_hash"]) == DerivativeStatus.OK:
                key = (state["blob_hash"], "", None)
            else:
                pending = glbs.get(state["blob_hash"]) in (None, DerivativeStatus.PENDING)
        out.append((n, component, key, pending))
    return out


def _placed(holes: list[dict], matrix: np.ndarray, component: str, index: int):
    """The part's holes where a placement has them."""
    at = np.array([h["at"] for h in holes]) @ matrix[:3, :3].T + matrix[:3, 3]
    axis = np.array([h["axis"] for h in holes]) @ matrix[:3, :3].T
    for hole, a, b in zip(holes, at, axis, strict=True):
        yield {
            **hole,
            "component": component,
            "placement": index,
            "at": [round(float(v), 3) + 0.0 for v in a],
            "axis": [round(float(v), 4) + 0.0 for v in b],
        }


async def page(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    components: list[str] | None = None,
    min_d: float | None = None,
    max_d: float | None = None,
    cursor: str | None = None,
    limit: int | None = None,
) -> AssemblyHolesOut:
    """The read check comes first: a part's holes are only reached through a
    version the caller may read."""
    _, revision = await readable_version(db, actor, version_id)
    limit = _DEFAULT_LIMIT if limit is None else limit
    if not 1 <= limit <= _MAX_LIMIT:
        raise ValidationOpError("invalid", [(("limit",), f"limit must be 1-{_MAX_LIMIT}")])
    row = await assemblies._row(db, revision.id)
    if row is None or not row.doc["components"]:
        raise OpError(
            status.HTTP_404_NOT_FOUND, "no_assembly", f"version {version_id} has no assembly"
        )
    every = row.doc["components"]
    if components:
        unknown = sorted(set(components) - {c["id"] for c in every})
        if unknown:
            message = f"no component {', '.join(map(repr, unknown[:5]))}"
            raise ValidationOpError("unknown_ref", [(("component",), message)])
    chosen = [(n, c) for n, c in enumerate(every) if not components or c["id"] in components]
    start = _cursor(cursor, row.version)
    resolved = await _resolve(db, revision.id, chosen)

    keys = {key for _, _, key, _ in resolved if key}
    stmt = select(
        PartHoles.blob_hash, PartHoles.part_key, PartHoles.holes, PartHoles.incomplete
    ).where(PartHoles.blob_hash.in_({k[0] for k in keys}), PartHoles.v == finder.VERSION)
    stored, cut = {}, set()
    for blob_hash, part_key, holes, incomplete in await db.execute(stmt):
        stored[blob_hash, part_key] = holes
        if incomplete:
            cut.add((blob_hash, part_key))
    wanted = sorted((k for k in keys if (k[0], k[1]) not in stored), key=lambda k: k[:2])
    version = row.version
    await db.commit()  # the queue needs no connection
    gone = await _gave_up(settings, wanted)
    wanted = [k for k in wanted if (k[0], k[1]) not in gone]
    if wanted:
        await _queue(settings, revision.id, wanted)

    pending, failed = [], []
    for _, component, key, waiting in resolved:
        if key and (key[0], key[1]) not in stored and (key[0], key[1]) not in gone:
            waiting = True
        if waiting:
            pending.append(component["id"])
        elif key is None or stored.get((key[0], key[1])) is None:
            failed.append(component["id"])

    def collect() -> tuple[list[dict], str | None]:
        out: list[dict] = []
        for n, component, key, _ in resolved:
            found = stored.get((key[0], key[1])) if key else None
            if not found or n < start[0]:
                continue
            fits = [
                h
                for h in found
                if (min_d is None or h["d"] >= min_d) and (max_d is None or h["d"] <= max_d)
            ]
            first = start[1] if n == start[0] else 0
            for p in range(first, len(component["placements"])):
                skip = start[2] if (n, p) == start[:2] else 0
                if skip >= len(fits):
                    continue
                matrix = assembly_views._matrix(component["placements"][p])
                placed = _placed(fits[skip:], matrix, component["id"], p)
                for i, hole in enumerate(placed, skip):
                    if len(out) == limit:
                        return out, f"{version}.{n}.{p}.{i}"
                    out.append(hole)
        return out, None

    found, next_ = await anyio.to_thread.run_sync(collect)
    incomplete = [c["id"] for _, c, key, _ in resolved if key and (key[0], key[1]) in cut]
    return AssemblyHolesOut(
        holes=found,
        pending=pending,
        failed=failed,
        incomplete=incomplete,
        next_cursor=next_,
    )

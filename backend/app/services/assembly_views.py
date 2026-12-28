"""Preview images of a version's assembly: assembled, or one view fully
exploded. The cache, the queue and the resolving of parts are shared with
``services.step_views`` (guide step pictures).

The API process only decides *what* to draw (a list of instances) and where it
is cached; ``tasks.assembly_views`` draws it. Positions follow the web viewer:
``p' = R p + position``, then the view's ``direction * distance``, in mm Z-up.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import anyio
import numpy as np
import trimesh
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import BlobMeta, Derivative
from app.models.enums import DerivativeKind, DerivativeStatus
from app.pipeline import convert
from app.services import assemblies, blob_parts
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version
from app.services.redis_pool import get_async_redis

logger = logging.getLogger(__name__)

RENDER_VERSION = 2
STEP_PREFIX = "step-"  # keys of guide step pictures
MAX_TRIANGLES = 5_000_000
QUEUED_TTL_S = 15 * 60
FAILED_TTL_S = 15 * 60


@dataclass
class Pending:
    retry_after: int = 3


@dataclass
class Image:
    result: Path | Pending
    key: str
    missing: list[str]  # component ids left out of the picture


@dataclass
class _Drawn:
    component: str
    blob_hash: str
    node: str | None  # node of the parts GLB; None for the whole file
    placement: np.ndarray
    version: int  # of the GLB the picture is made from
    index: int  # of the placement within its component
    triangles: int


def image_dir(settings: Settings, revision_id: int) -> Path:
    return Path(settings.data_dir) / "derivatives" / "assembly_views" / str(revision_id)


def remove_images(settings: Settings, revision_ids: Iterable[int]) -> None:
    """For purged versions. Best effort."""
    for revision_id in revision_ids:
        shutil.rmtree(image_dir(settings, revision_id), ignore_errors=True)


def redis_keys(revision_id: int, key: str) -> tuple[str, str, str]:
    """``(lock, failed, attempts)`` of one image."""
    base = f"assembly_view:{revision_id}:{key}"
    return f"{base}:lock", f"{base}:failed", f"{base}:attempts"


def _matrix(placement: dict) -> np.ndarray:
    x, y, z, w = placement["rotation"]
    matrix = trimesh.transformations.quaternion_matrix([w, x, y, z])
    matrix[:3, 3] = placement["position"]
    return matrix


def _error(code: str, detail: str, headers: dict | None = None) -> OpError:
    return OpError(status.HTTP_409_CONFLICT, code, detail, headers)


async def _resolve_drawn(
    db: AsyncSession, revision_id: int, components: list[dict]
) -> tuple[list[_Drawn], list[str], set[str]]:
    """``(instances in place, missing component ids, pending component ids)``."""
    targets = await assemblies.version_targets(db, revision_id)
    resolved = [
        (c, await assemblies._resolve(targets, c["ref"], c.get("seen"))) for c in components
    ]
    hashes = {r["blob_hash"] for _, r in resolved if "blob_hash" in r}
    glbs = {
        d.blob_hash: d
        for d in await db.scalars(
            select(Derivative)
            .where(Derivative.blob_hash.in_(hashes), Derivative.kind == DerivativeKind.GLB)
            .execution_options(populate_existing=True)
        )
    }
    counts = dict(
        (
            await db.execute(
                select(BlobMeta.blob_hash, BlobMeta.triangle_count).where(
                    BlobMeta.blob_hash.in_(hashes)
                )
            )
        ).all()
    )
    drawn: list[_Drawn] = []
    missing: list[str] = []
    pending: set[str] = set()
    for component, state in resolved:
        ref = component["ref"]
        if state["status"] == "missing":
            missing.append(component["id"])
            continue
        if state["status"] == "pending":
            pending.add(component["id"])
            continue
        blob_hash = state["blob_hash"]
        if ref["part"] is None:
            glb = glbs.get(blob_hash)
            if glb is None or glb.status == DerivativeStatus.PENDING:
                pending.add(component["id"])
                continue
            if glb.status != DerivativeStatus.OK:
                missing.append(component["id"])
                continue
            node, version, count = None, glb.version, counts.get(blob_hash) or 0
        else:
            _, parts = await targets.parts(blob_hash)
            node, version = state["node"], blob_parts.PARTS_VERSION
            count = parts[ref["part"]].triangles
        for index, placement in enumerate(component["placements"]):
            matrix = _matrix(placement)
            drawn.append(_Drawn(component["id"], blob_hash, node, matrix, version, index, count))
    return drawn, missing, pending


def _pending() -> OpError:
    return _error("parts_pending", "parts are not ready; retry later", {"Retry-After": "10"})


def _check_drawable(drawn: list[_Drawn]) -> None:
    if not drawn:
        raise _error("nothing_to_render", "no part of the assembly is available")
    if sum(item.triangles for item in drawn) > MAX_TRIANGLES:
        raise _error("too_large", f"more than {MAX_TRIANGLES} triangles")


def _instance(item: _Drawn, offset) -> dict:
    """One placement as the task draws it, moved by ``offset`` (mm)."""
    matrix = item.placement.copy()
    matrix[:3, 3] += offset
    return {
        "blob_hash": item.blob_hash,
        "node": item.node,
        "version": item.version,
        # + 0.0 turns -0.0 into 0.0, so that equal pictures get equal keys
        "matrix": [round(float(v), 6) + 0.0 for v in matrix.reshape(-1)],
    }


def _instances(drawn: list[_Drawn], view: dict | None) -> list[dict]:
    offsets = {
        m["component"]: np.asarray(m["direction"]) * m["distance"]
        for m in (view["moves"] if view else [])
    }
    return [_instance(item, offsets.get(item.component, 0.0)) for item in drawn]


def _key(instances: list[dict]) -> str:
    content = sorted(
        (i["blob_hash"], i["node"] or "", i["version"], i["matrix"]) for i in instances
    )
    versions = [RENDER_VERSION, convert.GLB_VERSION, blob_parts.PARTS_VERSION]
    return hashlib.sha256(json.dumps([versions, content]).encode()).hexdigest()


async def _enqueue(
    settings: Settings,
    revision_id: int,
    key: str,
    instances: list[dict],
    keep: Callable[[], list[str]],
    camera: dict | None,
) -> None:
    """Once per key, however many requests ask; 409 while a failure is
    remembered."""
    from app.tasks.assembly_views import render  # the task module imports this one

    lock, failed, _ = redis_keys(revision_id, key)
    client = get_async_redis(settings.redis_url)
    try:
        if reason := await client.get(failed):
            if reason == b"too_large":
                raise _error("too_large", "the assembly is too large to draw")
            raise _error("render_failed", "the image could not be drawn; retry later")
        if not await client.set(lock, "1", nx=True, ex=QUEUED_TTL_S):
            return
        try:
            args = [revision_id, key, instances, await anyio.to_thread.run_sync(keep)]
            render.apply_async(args=args if camera is None else [*args, camera])
        except Exception:
            logger.warning("could not enqueue an assembly image", exc_info=True)
            await client.delete(lock)
            raise OpError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "unavailable",
                "the image could not be queued; retry later",
                {"Retry-After": "10"},
            ) from None
    finally:
        await client.aclose()


async def lookup(
    db: AsyncSession, settings: Settings, actor: Actor, version_id: int, view: str | None
) -> Image:
    """``view=None`` is the assembled state. The read check comes first."""
    _, revision = await readable_version(db, actor, version_id)
    row = await assemblies._row(db, revision.id)
    if row is None or not row.doc["components"]:
        raise OpError(
            status.HTTP_404_NOT_FOUND, "no_assembly", f"version {version_id} has no assembly"
        )
    views = {v["id"]: v for v in row.doc["views"]}
    if view is not None and view not in views:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such view")
    drawn, missing, pending = await _resolve_drawn(db, revision.id, row.doc["components"])
    if pending:
        raise _pending()
    _check_drawable(drawn)
    instances = _instances(drawn, views.get(view))

    def keep() -> list[str]:
        return sorted({_key(_instances(drawn, v)) for v in (None, *views.values())})

    return await _cached(settings, revision.id, _key(instances), missing, instances, keep)


async def _cached(
    settings: Settings,
    revision_id: int,
    key: str,
    missing: list[str],
    instances: list[dict],
    keep: Callable[[], list[str]],
    camera: dict | None = None,
) -> Image:
    """The stored picture, else the job that draws it. ``keep`` lists the keys of
    this kind that are still wanted; ``camera`` is set for step pictures."""
    path = image_dir(settings, revision_id) / f"{key}.png"
    if path.is_file():
        return Image(path, key, missing)
    await _enqueue(settings, revision_id, key, instances, keep, camera)
    return Image(Pending(), key, missing)


async def get_image(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    view: str | None,
) -> Path | Pending:
    return (await lookup(db, settings, actor, version_id, view)).result

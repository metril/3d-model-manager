"""Files of catalogue items, of the entry or of one maker (``source_id``), and
which of them is drawn for each. A blob counts as used
while a file names it (``blob_sweep``, ``archive_blobs``); the bytes are kept by
``pipeline.hardware_cad``, not in a library."""

from __future__ import annotations

import functools
import logging
import os
import shutil
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

import anyio
import trimesh
from fastapi import HTTPException, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models import HardwareFile, HardwareItem, HardwarePackFile, HardwareSource
from app.models.enums import BlobKind
from app.models.library import Blob
from app.pipeline import hardware_cad as cad
from app.schemas.hardware import CadPoseIn, FileCreditIn, HardwareOut
from app.services import (
    hardware,
    hardware_build,
    hardware_dimensions,
    hardware_shapes,
    layout,
    spool,
)
from app.services.assemblies import parse_body
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp
from app.services.redis_pool import get_async_redis
from app.services.server_config import get_server_config

logger = logging.getLogger(__name__)

Viewer = tuple[int, bool]  # user id, is admin
SHAPE_FORMATS = ("step", "stl")
_KINDS = {BlobKind.MESH: "cad", BlobKind.CAD: "cad", BlobKind.IMAGE: "image"}
_KINDS |= {BlobKind.DOC: "document"}


def _missing(what: str = "file") -> OpError:
    return OpError(status.HTTP_404_NOT_FOUND, "not_found", f"no such {what}")


def _drawable(name: str) -> bool:
    return layout.infer_blob_kind_format(name)[1] in cad.FORMATS


def _check_name(name: str) -> None:
    if not name or len(name) > 255 or name in (".", "..") or any(c in name for c in "/\\\x00"):
        raise OpError(422, "invalid_name", "name must be a file name")


Holder = HardwareItem | HardwareSource  # what a file is of and drawn for


def _holder(row: HardwareItem, source_id: int | None) -> Holder:
    if source_id is None:
        return row
    if found := next((s for s in row.sources if s.id == source_id), None):
        return found
    raise _missing("maker of this entry")


def _source_id(row: HardwareItem, holder: Holder) -> int | None:
    return None if holder is row else holder.id


async def _editable(
    db: AsyncSession, hardware_id: int, viewer: Viewer, source_id: int | None
) -> tuple[HardwareItem, Holder]:
    row = await hardware._locked(db, hardware_id)
    holder = _holder(row, source_id)
    if not hardware.may_edit(holder, *viewer):
        who = "entry" if holder is row else "maker"
        raise OpError(
            status.HTTP_403_FORBIDDEN,
            "no_permission",
            f"only who added this {who}, or an admin, can change its files",
        )
    return row, holder


async def check(
    db: AsyncSession, viewer: Viewer, hardware_id: int, name: str, source_id: int | None = None
) -> None:
    """Whether an upload would be taken, before any byte of it."""
    _check_name(name)
    await _editable(db, hardware_id, viewer, source_id)


def _draw(row: Holder, file: HardwareFile | None) -> None:
    """``file`` becomes what is drawn (``None``: the plain shape), not yet converted."""
    row.cad_file_id = file and file.id
    row.cad_name = file and file.name
    row.cad_by_user_id = file and file.added_by_user_id
    row.cad_state = None if file is None else "pending"
    row.cad_error = row.cad_pose = None
    if file is not None:
        file.cad_state, file.cad_error = "pending", None


async def _choose(db: AsyncSession, holder: Holder, file: HardwareFile) -> None:
    """``file`` is to be drawn. What is drawn stays until it is converted
    (``convert_hardware_cad`` switches); with nothing drawn it takes the place
    at once. An earlier choice still converting is dropped."""
    where = (*_of(file.hardware_id, file.source_id), HardwareFile.id != file.id)
    await _forget(db, *where)
    if holder.cad_state == "ready" and holder.cad_file_id != file.id:
        file.cad_state, file.cad_error = "pending", None
    else:
        _draw(holder, file)


async def draw_again(db: AsyncSession, holder: Holder) -> HardwareFile:
    """The drawn file is to be converted anew: its mesh is gone."""
    file = await db.get(HardwareFile, holder.cad_file_id, populate_existing=True)
    _draw(holder, file)
    return file


async def _forget(db: AsyncSession, *where) -> None:
    stmt = update(HardwareFile).where(*where, HardwareFile.cad_state == "pending")
    await db.execute(stmt.values(cad_state=None))


QUEUED_TTL_S = 20 * 60  # longer than a conversion may take


def redis_keys(file_id: int, blob_hash: str) -> tuple[str, str]:
    """``(queued, attempts)`` of one conversion."""
    base = f"hardware_cad:{file_id}:{blob_hash}"
    return f"{base}:queued", f"{base}:attempts"


async def queue(hardware_id: int, file_id: int, blob_hash: str) -> None:
    """Ask for a conversion. One that could not be asked for is asked for again
    by ``tasks.assembly_views.requeue_hardware_cad``."""
    from app.tasks.assembly_views import convert_hardware_cad  # imports this module

    queued, attempts = redis_keys(file_id, blob_hash)
    args = [hardware_id, file_id, blob_hash]
    send = functools.partial(convert_hardware_cad.apply_async, args=args)
    client = get_async_redis(get_settings().redis_url)
    try:
        await client.delete(attempts)  # a person asked: it may try again
        await client.set(queued, "1", ex=QUEUED_TTL_S)
        try:
            await anyio.to_thread.run_sync(send)
        except Exception:
            await client.delete(queued)
            raise
    except Exception:
        logger.warning("could not queue a CAD conversion", exc_info=True)
    finally:
        await client.aclose()


async def _commit(
    db: AsyncSession,
    settings: Settings,
    row: HardwareItem,
    viewer: Viewer,
    convert: HardwareFile | None = None,
) -> HardwareOut:
    row.updated_at = func.now()
    hardware_id = row.id
    args = None if convert is None else (hardware_id, convert.id, convert.blob_hash)
    await db.commit()
    if args:
        await queue(*args)
    await hardware._announce(settings, [hardware_id])
    return await hardware.get(db, hardware_id, viewer)


async def upload(
    db: AsyncSession,
    settings: Settings,
    viewer: Viewer,
    hardware_id: int,
    name: str,
    request: Request,
    source_id: int | None = None,
    source_url: str | None = None,
    license: str | None = None,
) -> HardwareOut:
    """The raw body becomes a file of the entry, or of one of its makers; the
    same name replaces. The first one that can be drawn is converted.
    ``source_url`` and ``license`` left out: kept with the same bytes, gone with
    others."""
    given = {"source_url": source_url, "license": license}
    said = parse_body(FileCreditIn, {k: v for k, v in given.items() if v is not None})
    # Fail before reading the body; no lock is held while it streams.
    await check(db, viewer, hardware_id, name, source_id)
    kind, fmt = layout.infer_blob_kind_format(name)
    limit = (await get_server_config(db, settings)).max_upload_bytes
    await db.commit()
    try:
        _, spooled, blob_hash, size = await spool.stream_to_spool(request, settings, max_size=limit)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_413_CONTENT_TOO_LARGE:
            raise
        detail = f"the file is too large: at most {round(limit / 2**20, 1):.10g} MB"
        raise OpError(exc.status_code, "too_large", detail) from None
    try:
        if not size:
            raise OpError(status.HTTP_400_BAD_REQUEST, "bad_request", "the body is empty")
        row, holder = await _editable(db, hardware_id, viewer, source_id)
        values = {"hash": blob_hash, "size": size, "kind": kind, "format": fmt}
        await db.execute(insert(Blob).values(**values).on_conflict_do_nothing())
        # held until the commit, so that the sweep cannot take it
        kept_as = await db.scalar(
            select(Blob.format)
            .where(Blob.hash == blob_hash)
            .with_for_update(read=True, key_share=True)
        )
        dest = cad.source_path(settings, blob_hash, kept_as.value)

        def keep() -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}")
            shutil.move(spooled, tmp)
            tmp.replace(dest)

        await anyio.to_thread.run_sync(keep)
        where = (*_of(hardware_id, source_id), HardwareFile.name == name)
        file = await db.scalar(select(HardwareFile).where(*where))
        if file is None:
            file = HardwareFile(hardware_id=hardware_id, source_id=source_id, name=name)
            db.add(file)
        same = file.blob_hash == blob_hash
        if not same:
            file.source_url, file.license = said.source_url, said.license
        else:
            file.source_url = said.source_url or file.source_url
            file.license = said.license or file.license
        # What a pack said of its file does not hold for other bytes.
        credit = await db.get(HardwarePackFile, file.id) if file.id else None
        if credit is not None and not same:
            await db.delete(credit)
        elif credit is not None and said.license:
            credit.licenses = None
        file.blob_hash, file.size, file.added_by_user_id = blob_hash, size, viewer[0]
        file.kind = _KINDS.get(kind, "other")
        # New bytes: what was said of the old ones is gone, a choice of it stays.
        chosen = file.cad_state == "pending"
        file.cad_state = file.cad_error = None
        await db.flush()
        draw = _drawable(name) and (
            chosen or holder.cad_file_id in (None, file.id) or holder.cad_state == "failed"
        )
        if draw and holder.cad_file_id == file.id and holder.cad_state == "ready":
            file.cad_state = "pending"  # new bytes: the old mesh is drawn meanwhile
        elif draw and holder.cad_file_id == file.id:
            _draw(holder, file)
        elif draw:
            await _choose(db, holder, file)
        return await _commit(db, settings, row, viewer, file if draw else None)
    finally:
        await anyio.to_thread.run_sync(functools.partial(spooled.unlink, missing_ok=True))


async def _file(db: AsyncSession, hardware_id: int, file_id: int) -> HardwareFile:
    file = None
    if 0 < file_id < 2**63:
        file = await db.get(HardwareFile, file_id, populate_existing=True)
    if file is None or file.hardware_id != hardware_id:
        raise _missing()
    return file


def _of(hardware_id: int, source_id: int | None) -> tuple:
    """The files of one holder."""
    one = HardwareFile.source_id.is_(None)
    if source_id is not None:
        one = HardwareFile.source_id == source_id
    return HardwareFile.hardware_id == hardware_id, one


async def set_pose(
    db: AsyncSession, settings: Settings, viewer: Viewer, hardware_id: int, body: bytes | dict
) -> HardwareOut:
    """Which file is drawn, or a person's say on how it sits (kept when the entry changes)."""
    wanted = parse_body(CadPoseIn, body)
    source_id = wanted.source_id
    if wanted.file_id is not None:
        source_id = (await _file(db, hardware_id, wanted.file_id)).source_id
        if wanted.source_id not in (None, source_id):
            raise OpError(422, "invalid", "that file is not of this maker")
    row, holder = await _editable(db, hardware_id, viewer, source_id)
    pose_fields = wanted.model_dump(
        mode="json", exclude_none=True, exclude={"file_id", "source_id"}
    )
    if wanted.file_id is not None and wanted.file_id != holder.cad_file_id:
        file = await _file(db, hardware_id, wanted.file_id)
        if not _drawable(file.name):
            raise OpError(422, "unsupported_format", f"{file.name!r} cannot be drawn")
        if pose_fields:
            raise OpError(422, "invalid", "set the pose once the new file is converted")
        await _choose(db, holder, file)
        return await _commit(db, settings, row, viewer, file)
    if wanted.file_id is not None and holder.cad_state != "ready" and not pose_fields:
        file = await _file(db, hardware_id, wanted.file_id)  # try it again
        _draw(holder, file)
        return await _commit(db, settings, row, viewer, file)
    if wanted.file_id is not None:  # the drawn one after all
        await _forget(db, *_of(hardware_id, source_id))
    if holder.cad_state != "ready":
        raise OpError(status.HTTP_409_CONFLICT, "not_ready", "there is no converted CAD file")
    pose = {**holder.cad_pose, **pose_fields}
    shape = hardware.shape_dict(row)
    path = cad.mesh_path(settings, pose["blob"])
    if not await anyio.to_thread.run_sync(path.is_file):  # make it once more
        file = await _file(db, hardware_id, holder.cad_file_id)
        _draw(holder, file)
        return await _commit(db, settings, row, viewer, file)

    def differs() -> bool:
        mesh = trimesh.load(path, force="mesh", process=False)
        return cad.size_differs(mesh.vertices, shape, pose, hardware.known_sizes(row))

    pose["size_differs"] = await anyio.to_thread.run_sync(differs)
    holder.cad_pose = {**pose, "sure": True, "by": "person"}
    return await _commit(db, settings, row, viewer)


async def remove(
    db: AsyncSession, settings: Settings, viewer: Viewer, hardware_id: int, file_id: int
) -> HardwareOut:
    """Taking away the drawn file draws the next one that can be."""
    deny_over_mcp()
    source_id = (await _file(db, hardware_id, file_id)).source_id
    row, holder = await _editable(db, hardware_id, viewer, source_id)
    file = await _file(db, hardware_id, file_id)
    drawn = holder.cad_file_id == file.id
    if drawn:
        _draw(holder, None)
        await db.flush()
    await db.delete(file)
    await db.flush()
    follow = None
    if drawn:
        stmt = (
            select(HardwareFile)
            .where(*_of(hardware_id, source_id), HardwareFile.kind == "cad")
            # one that was being converted first
            .order_by((HardwareFile.cad_state == "pending").desc().nulls_last(), HardwareFile.id)
        )
        found = [f for f in await db.scalars(stmt) if _drawable(f.name)]
        follow = next((f for f in found if f.cad_state != "failed"), None)
        if follow:
            _draw(holder, follow)
    return await _commit(db, settings, row, viewer, follow)


# -- downloads ------------------------------------------------------------


async def _on_disk(settings: Settings, blob_hash: str, fmt) -> Path:
    path = cad.source_path(settings, blob_hash, fmt.value)
    if not await anyio.to_thread.run_sync(path.is_file):
        raise _missing()
    return path


async def stored(
    db: AsyncSession, settings: Settings, hardware_id: int, file_id: int
) -> tuple[Path, str]:
    """``(path, name)`` of a file."""
    if not (0 < hardware_id < 2**63 and 0 < file_id < 2**63):
        raise _missing()
    stmt = (
        select(HardwareFile.name, Blob.hash, Blob.format)
        .join(Blob, Blob.hash == HardwareFile.blob_hash)
        .where(HardwareFile.id == file_id, HardwareFile.hardware_id == hardware_id)
    )
    if (found := (await db.execute(stmt)).first()) is None:
        raise _missing()
    return await _on_disk(settings, found.hash, found.format), found.name


async def mesh(
    db: AsyncSession, settings: Settings, hardware_id: int, source_id: int | None = None
) -> tuple[Path, str]:
    """``(path, blob hash)`` of the drawn file's mesh."""
    row = None
    if 0 < hardware_id < 2**63:
        row = await db.get(HardwareItem, hardware_id, populate_existing=True)
    if row is None:
        raise _missing("converted CAD file")
    holder = _holder(row, source_id)
    if holder.cad_state != "ready":
        raise _missing("converted CAD file")
    path = cad.mesh_path(settings, holder.cad_pose["blob"])
    if not await anyio.to_thread.run_sync(path.is_file):
        raise _missing("converted CAD file")
    return path, holder.cad_pose["blob"]


async def archive(db: AsyncSession, settings: Settings, hardware_id: int) -> tuple[Path, str]:
    """``(temporary zip, name)`` of all the files; the caller removes it."""
    entry = await hardware.get(db, hardware_id, None)
    if not entry.files:
        raise _missing("files")
    stmt = (
        select(HardwareFile.name, HardwareFile.source_id, Blob.hash, Blob.format)
        .join(Blob, Blob.hash == HardwareFile.blob_hash)
        .where(HardwareFile.hardware_id == hardware_id)
    )
    found = (await db.execute(stmt)).all()
    # A maker's in its own folder: two makers may name a file alike.
    folders = {s.id: f"{_safe(hardware.maker(s))} ({s.id})/" for s in entry.sources}
    files = [
        (await _on_disk(settings, f.hash, f.format), folders.get(f.source_id, "") + f.name)
        for f in found
    ]

    def build() -> Path:
        fd, name = tempfile.mkstemp(prefix="tdmm-hardware-", suffix=".zip")
        os.close(fd)
        try:
            with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
                for path, arcname in files:
                    zf.write(path, arcname)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
        return Path(name)

    return await anyio.to_thread.run_sync(build), f"{_safe(entry.name)}.zip"


def _safe(name: str) -> str:
    return "".join("_" if c in '/\\:*?"<>|' or ord(c) < 32 else c for c in name)[:150]


@dataclass(frozen=True)
class Drawn:
    """A simplified CAD file of a part."""

    body: bytes
    name: str
    estimated: str | None  # what of it is proportion and no standard


async def _drawn(fmt: str, category: str, spec: dict, name: str, standard: str | None) -> Drawn:
    if fmt not in SHAPE_FORMATS:
        raise _missing("such format: step or stl")
    found = hardware_shapes.shape(category, spec, standard)
    if found is None:
        raise _missing("shape")
    shape = found.model_dump(mode="json")
    inner = spec.get("inside_diameter") or 0
    if inner and spec.get("outside_diameter", inner + 1) <= inner and category == "spacer":
        raise _missing("shape: the inside is not smaller than the outside")

    try:
        body = await hardware_build.build(fmt, shape, name)
    except ValueError:
        raise _missing("shape: its sizes make no solid") from None
    except hardware_build.BuildFailed:
        message = "the CAD of this part could not be made: model it from its dimensions"
        raise OpError(status.HTTP_503_SERVICE_UNAVAILABLE, "cad_failed", message) from None
    estimated = hardware_dimensions.estimated(category, spec, standard)
    return Drawn(body, f"{_safe(name)} (simplified).{fmt}", estimated)


async def shape_file(db: AsyncSession, hardware_id: int, fmt: str) -> Drawn:
    """An entry's drawn shape as a stand-in for people's own CAD."""
    entry = await hardware.get(db, hardware_id, None)
    await db.commit()  # hold no connection while it is made
    return await _drawn(fmt, entry.category, entry.spec, entry.name, entry.standard)


async def spec_file(db: AsyncSession, text: str, fmt: str) -> Drawn:
    """The same of a part that need not be in the catalogue."""
    built = hardware.from_text(text)
    await db.commit()
    return await _drawn(fmt, built["category"], built["spec"], built["name"], built["standard"])

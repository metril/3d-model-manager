"""Files of catalogue items, and which of them is drawn. A blob counts as used
while a file names it (``blob_sweep``, ``archive_blobs``); the bytes are kept by
``pipeline.hardware_cad``, not in a library."""

from __future__ import annotations

import functools
import io
import logging
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

import anyio
import trimesh
from fastapi import HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import HardwareFile, HardwareItem
from app.models.enums import BlobKind
from app.models.library import Blob
from app.pipeline import hardware_cad as cad
from app.pipeline import hardware_mesh
from app.schemas.hardware import CadPoseIn, HardwareOut
from app.services import hardware, layout, spool
from app.services.assemblies import parse_body
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp
from app.services.server_config import get_server_config

logger = logging.getLogger(__name__)

Viewer = tuple[int, bool]  # user id, is admin
_KINDS = {BlobKind.MESH: "cad", BlobKind.CAD: "cad", BlobKind.IMAGE: "image"}
_KINDS |= {BlobKind.DOC: "document"}


def _missing(what: str = "file") -> OpError:
    return OpError(status.HTTP_404_NOT_FOUND, "not_found", f"no such {what}")


def _drawable(name: str) -> bool:
    return layout.infer_blob_kind_format(name)[1] in cad.FORMATS


def _check_name(name: str) -> None:
    if not name or len(name) > 255 or name in (".", "..") or any(c in name for c in "/\\\x00"):
        raise OpError(422, "invalid_name", "name must be a file name")


async def _editable(db: AsyncSession, hardware_id: int, viewer: Viewer) -> HardwareItem:
    row = await hardware._locked(db, hardware_id)
    if not hardware.may_edit(row, *viewer):
        raise OpError(
            status.HTTP_403_FORBIDDEN,
            "no_permission",
            "only who added this entry, or an admin, can change its files",
        )
    return row


async def check(db: AsyncSession, viewer: Viewer, hardware_id: int, name: str) -> None:
    """Whether an upload would be taken, before any byte of it."""
    _check_name(name)
    await _editable(db, hardware_id, viewer)


def _draw(row: HardwareItem, file: HardwareFile | None) -> None:
    """``file`` becomes what is drawn (``None``: the plain shape), not yet converted."""
    row.cad_file_id = file and file.id
    row.cad_name = file and file.name
    row.cad_by_user_id = file and file.added_by_user_id
    row.cad_state = None if file is None else "pending"
    row.cad_error = row.cad_pose = None


async def queue(hardware_id: int, file_id: int, blob_hash: str) -> None:
    from app.tasks.assembly_views import convert_hardware_cad  # imports this module

    args = [hardware_id, file_id, blob_hash]
    send = functools.partial(convert_hardware_cad.apply_async, args=args)
    try:
        await anyio.to_thread.run_sync(send)
    except Exception:
        logger.warning("could not queue a CAD conversion", exc_info=True)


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
) -> HardwareOut:
    """The raw body becomes a file of the entry; the same name replaces. The
    first one that can be drawn is converted."""
    # Fail before reading the body; no lock is held while it streams.
    await check(db, viewer, hardware_id, name)
    kind, fmt = layout.infer_blob_kind_format(name)
    limit = (await get_server_config(db, settings)).max_upload_bytes
    await db.commit()
    try:
        _, spooled, blob_hash, size = await spool.stream_to_spool(request, settings, max_size=limit)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_413_CONTENT_TOO_LARGE:
            raise
        raise OpError(exc.status_code, "too_large", "the file is too large") from None
    try:
        if not size:
            raise OpError(status.HTTP_400_BAD_REQUEST, "bad_request", "the body is empty")
        row = await _editable(db, hardware_id, viewer)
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
            tmp = dest.with_name(f".{dest.name}.{os.getpid()}")
            shutil.move(spooled, tmp)
            tmp.replace(dest)

        await anyio.to_thread.run_sync(keep)
        where = (HardwareFile.hardware_id == hardware_id, HardwareFile.name == name)
        file = await db.scalar(select(HardwareFile).where(*where))
        if file is None:
            file = HardwareFile(hardware_id=hardware_id, name=name)
            db.add(file)
        file.blob_hash, file.size, file.added_by_user_id = blob_hash, size, viewer[0]
        file.kind = _KINDS.get(kind, "other")
        await db.flush()
        draw = _drawable(name) and (row.cad_file_id in (None, file.id) or row.cad_state == "failed")
        if draw:
            _draw(row, file)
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


async def set_pose(
    db: AsyncSession, settings: Settings, viewer: Viewer, hardware_id: int, body: bytes | dict
) -> HardwareOut:
    """Which file is drawn, or a person's say on how it sits (kept when the entry changes)."""
    wanted = parse_body(CadPoseIn, body)
    row = await _editable(db, hardware_id, viewer)
    pose_fields = wanted.model_dump(mode="json", exclude_none=True, exclude={"file_id"})
    if wanted.file_id is not None and wanted.file_id != row.cad_file_id:
        file = await _file(db, hardware_id, wanted.file_id)
        if not _drawable(file.name):
            raise OpError(422, "unsupported_format", f"{file.name!r} cannot be drawn")
        if pose_fields:
            raise OpError(422, "invalid", "set the pose once the new file is converted")
        _draw(row, file)
        return await _commit(db, settings, row, viewer, file)
    if row.cad_state != "ready":
        raise OpError(status.HTTP_409_CONFLICT, "not_ready", "there is no converted CAD file")
    pose = {**row.cad_pose, **pose_fields}
    shape = hardware.shape_dict(row)
    path = cad.mesh_path(settings, pose["blob"])

    def differs() -> bool:
        mesh = trimesh.load(path, force="mesh", process=False)
        return cad.size_differs(mesh.vertices, shape, pose["unit"])

    pose["size_differs"] = await anyio.to_thread.run_sync(differs)
    row.cad_pose = {**pose, "sure": True, "by": "person"}
    return await _commit(db, settings, row, viewer)


async def remove(
    db: AsyncSession, settings: Settings, viewer: Viewer, hardware_id: int, file_id: int
) -> HardwareOut:
    """Taking away the drawn file draws the next one that can be."""
    deny_over_mcp()
    row = await _editable(db, hardware_id, viewer)
    file = await _file(db, hardware_id, file_id)
    drawn = row.cad_file_id == file.id
    if drawn:
        _draw(row, None)
        await db.flush()
    await db.delete(file)
    await db.flush()
    follow = None
    if drawn:
        stmt = (
            select(HardwareFile)
            .where(HardwareFile.hardware_id == hardware_id, HardwareFile.kind == "cad")
            .order_by(HardwareFile.id)
        )
        follow = next((f for f in await db.scalars(stmt) if _drawable(f.name)), None)
        if follow:
            _draw(row, follow)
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


async def mesh(db: AsyncSession, settings: Settings, hardware_id: int) -> tuple[Path, str]:
    """``(path, blob hash)`` of the drawn file's mesh."""
    row = None
    if 0 < hardware_id < 2**63:
        row = await db.get(HardwareItem, hardware_id, populate_existing=True)
    if row is None or row.cad_state != "ready":
        raise _missing("converted CAD file")
    path = cad.mesh_path(settings, row.cad_pose["blob"])
    if not await anyio.to_thread.run_sync(path.is_file):
        raise _missing("converted CAD file")
    return path, row.cad_pose["blob"]


async def archive(db: AsyncSession, settings: Settings, hardware_id: int) -> tuple[Path, str]:
    """``(temporary zip, name)`` of all the files; the caller removes it."""
    entry = await hardware.get(db, hardware_id, None)
    if not entry.files:
        raise _missing("files")
    stmt = (
        select(HardwareFile.name, Blob.hash, Blob.format)
        .join(Blob, Blob.hash == HardwareFile.blob_hash)
        .where(HardwareFile.hardware_id == hardware_id)
    )
    found = (await db.execute(stmt)).all()
    files = [(await _on_disk(settings, f.hash, f.format), f.name) for f in found]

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


async def shape_stl(db: AsyncSession, hardware_id: int) -> tuple[bytes, str]:
    """The drawn shape as a stand-in for people's own CAD: mm, seat at 0."""
    entry = await hardware.get(db, hardware_id, None)
    if entry.shape is None:
        raise _missing("shape")
    shape = entry.shape.model_dump(mode="json")

    def build() -> bytes:
        out = io.BytesIO()
        hardware_mesh.build(shape).export(out, file_type="stl")
        return out.getvalue()

    return await anyio.to_thread.run_sync(build), f"{_safe(entry.name)} (simplified).stl"

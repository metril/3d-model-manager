"""Draws one assembly preview image (``services.assembly_views``) or guide step
picture (``services.step_views``)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import tempfile
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import trimesh
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import Settings, get_settings
from app.models import (
    HardwareFile,
    HardwareItem,
    HardwarePackFile,
    HardwareSource,
    PartHoles,
    Revision,
)
from app.models.enums import BlobFormat, DerivativeKind
from app.models.library import Blob
from app.pipeline import convert, hardware_cad, hardware_mesh, holes, parts, sandbox, step_picture
from app.pipeline.render import render_glb_png
from app.services import (
    assembly_views,
    derivatives,
    events,
    guides,
    hardware,
    layout,
    part_holes,
    step_views,
)
from app.services import hardware_cad as hardware_files
from app.services.redis_pool import get_sync_redis
from app.tasks import base
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

SOFT_TIME_LIMIT_S = 300
TIME_LIMIT_S = 360
MAX_ATTEMPTS = 2  # runs that may die (killed worker) before the key is failed
_ATTEMPTS_TTL_S = 3600
IMAGE_SIZE = 1024
_MAX_PIECES = 20_000  # of hardware in one picture
# Three-quarter view, from the front right and above. Y-up, front towards +Z
# (file -Y): a straight-on view hides most parts behind each other.
CAMERA = (0.55, 0.55, 0.63)


def _source(settings: Settings, instance: dict) -> Path:
    if instance["node"] is None:
        return derivatives.derivative_path(settings, instance["blob_hash"], DerivativeKind.GLB)
    return derivatives.parts_glb_path(settings, instance["blob_hash"])


def _gltf_json(path: Path) -> dict:
    """The JSON chunk only: sizes are known before any geometry is read."""
    with path.open("rb") as fh:
        head = fh.read(20)
        if len(head) < 20 or head[:4] != b"glTF":
            raise ValueError("not a GLB file")
        return json.loads(fh.read(struct.unpack_from("<I", head, 12)[0]))


def check_size(settings: Settings, instances: list[dict]) -> int:
    """The triangles; ``PartsTooLarge`` before loading more than can be drawn."""
    docs: dict[Path, dict[str | None, int]] = {}
    total_bytes = triangles = 0
    for instance in instances:
        path = _source(settings, instance)
        if path not in docs:
            total_bytes += path.stat().st_size
            doc = _gltf_json(path)
            meshes = [
                sum(
                    doc["accessors"][p.get("indices", p["attributes"]["POSITION"])]["count"] // 3
                    for p in mesh["primitives"]
                )
                for mesh in doc.get("meshes", [])
            ]
            counts: dict[str | None, int] = {None: 0}
            for node in doc.get("nodes", []):
                if "mesh" in node:
                    counts[node.get("name")] = meshes[node["mesh"]]
                    counts[None] += meshes[node["mesh"]]
            docs[path] = counts
        triangles += docs[path].get(instance["node"], 0)
        if total_bytes > parts.MAX_GLB_BYTES or triangles > assembly_views.MAX_TRIANGLES:
            raise parts.PartsTooLarge("assembly too large to draw")
    return triangles


def compose(
    settings: Settings,
    instances: list[dict],
    nodes: list[tuple[int, str]] | None = None,
    shapes: dict[str, dict] | None = None,
) -> trimesh.Scene:
    """One Y-up scene. Copies share their mesh, and each GLB is read once.
    Instances with ``new`` are coloured by it; ``nodes`` collects
    ``(instance index, node)``."""
    loaded: dict[Path, trimesh.Scene] = {}
    scene = trimesh.Scene()
    added: dict[tuple[Path, str, bool | None], str] = {}
    count = 0
    for index, instance in enumerate(instances):
        if "shape" in instance:
            node = f"n{count}"
            count += 1
            if nodes is not None:
                nodes.append((index, node))
            _add_piece(settings, scene, added, node, instance, shapes[instance["shape"]])
            continue
        path = _source(settings, instance)
        source = loaded.get(path)
        if source is None:
            source = loaded[path] = trimesh.load_scene(path)
        place = convert._Z_UP_TO_Y_UP @ np.asarray(instance["matrix"]).reshape(4, 4)
        if instance["node"] is None:
            # the whole-file GLB is Y-up: turn it back to file coordinates
            pieces = [
                (convert._Y_UP_TO_Z_UP @ source.graph[n][0], source.graph[n][1])
                for n in source.graph.nodes_geometry
            ]
        else:
            # relative to ``root`` (the Y-up turn), so: part to file
            matrix, geometry = source.graph.get(frame_to=instance["node"], frame_from="root")
            pieces = [(matrix, geometry)]
        new = instance.get("new")
        for matrix, geometry in pieces:
            node = f"n{count}"
            count += 1
            if nodes is not None:
                nodes.append((index, node))
            transform = place @ matrix
            if name := added.get((path, geometry, new)):
                scene.graph.update(
                    frame_from=scene.graph.base_frame,
                    frame_to=node,
                    matrix=transform,
                    geometry=name,
                )
            else:
                name = added[(path, geometry, new)] = f"g{len(added)}"
                mesh = source.geometry[geometry]
                if new is not None:
                    mesh = step_picture.painted(mesh, new)
                scene.add_geometry(mesh, geom_name=name, node_name=node, transform=transform)
    return scene


def _piece_mesh(settings: Settings, shape: dict) -> trimesh.Trimesh:
    """A catalogue shape, or the item's own file posed."""
    if "cad" not in shape:
        return hardware_mesh.build(shape)
    path = hardware_cad.mesh_path(settings, shape["cad"])
    mesh = trimesh.load(path, force="mesh", process=False)
    posed = hardware_cad.posed(mesh.vertices, shape["pose"])
    return trimesh.Trimesh(posed, mesh.faces, process=False)


def _add_piece(
    settings: Settings,
    scene: trimesh.Scene,
    added: dict,
    node: str,
    instance: dict,
    shape: dict,
) -> None:
    """A bought part; its copies share one mesh per shape and colour."""
    transform = convert._Z_UP_TO_Y_UP @ np.asarray(instance["matrix"]).reshape(4, 4)
    memo = (instance["shape"], instance["new"])
    if name := added.get(memo):
        scene.graph.update(
            frame_from=scene.graph.base_frame, frame_to=node, matrix=transform, geometry=name
        )
        return
    name = added[memo] = f"g{len(added)}"
    mesh = step_picture.painted(_piece_mesh(settings, shape), instance["new"], hardware=True)
    mesh.unmerge_vertices()  # flat faces: its edges are sharp
    scene.add_geometry(mesh, geom_name=name, node_name=node, transform=transform)


def _frame(
    scene: trimesh.Scene, instances: list[dict], nodes: list[tuple[int, str]], camera: dict
) -> tuple[step_picture.Pose, list[np.ndarray]]:
    """The camera and the arrows of a step picture, in the scene's frame."""
    corners: dict[int, list[np.ndarray]] = {}
    for index, node in nodes:
        matrix, geometry = scene.graph[node]
        box = trimesh.bounds.corners(scene.geometry[geometry].bounds)
        corners.setdefault(index, []).append(trimesh.transformations.transform_points(box, matrix))
    turn = convert._Z_UP_TO_Y_UP[:3, :3]
    arrows = []
    grouped: dict[tuple, list] = {}  # a place's pieces that move alike
    for index, boxes in corners.items():
        if path := instances[index].get("arrow"):
            points = np.concatenate(boxes)
            centre = (points.min(axis=0) + points.max(axis=0)) / 2
            if group := instances[index].get("group"):
                grouped.setdefault((group, json.dumps(path)), []).append(centre)
            else:
                arrows.append(centre + np.asarray(path) @ turn.T)
    arrows += [
        np.mean(centres, axis=0) + np.asarray(json.loads(path)) @ turn.T
        for (_, path), centres in grouped.items()
    ]
    visible = np.concatenate([p for boxes in corners.values() for p in boxes] + arrows)
    turned = {
        k: None if camera.get(k) is None else turn @ camera[k]
        for k in ("direction", "up", "target")
    }
    if turned["direction"] is None:
        turned["direction"] = np.asarray(CAMERA)
    pose = step_picture.fit(visible, distance=camera.get("distance"), **turned)
    return pose, arrows


def _check_pieces(instances: list[dict], shapes: dict[str, dict], triangles: int) -> None:
    faces = {
        key: shape["faces"] if "cad" in shape else len(hardware_mesh.build(shape).faces)
        for key, shape in shapes.items()
    }
    pieces = [i for i in instances if "shape" in i]
    total = triangles + sum(faces[i["shape"]] for i in pieces)
    if len(pieces) > _MAX_PIECES or total > assembly_views.MAX_TRIANGLES:
        raise parts.PartsTooLarge("too much hardware to draw")


def _draw(
    settings: Settings,
    instances: list[dict],
    dest: Path,
    camera: dict | None = None,
    shapes: dict[str, dict] | None = None,
) -> None:
    triangles = check_size(settings, [i for i in instances if "shape" not in i])
    _check_pieces(instances, shapes or {}, triangles)
    with tempfile.TemporaryDirectory(prefix="tdmm-asmview-") as tmp:
        merged = Path(tmp) / "merged.glb"
        nodes: list[tuple[int, str]] = []
        scene = compose(settings, instances, nodes, shapes)
        scene.export(merged, file_type="glb")
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tdmm-asmview-", suffix=".tmp.png")
        os.close(fd)
        tmp_png = Path(tmp_name)
        try:
            if camera is None:
                render_glb_png(merged, tmp_png, size=IMAGE_SIZE, camera=CAMERA)
            else:
                pose, arrows = _frame(scene, instances, nodes, camera)
                render_glb_png(merged, tmp_png, size=IMAGE_SIZE, pose=pose, transparent=True)
                step_picture.draw_arrows(tmp_png, pose, arrows)
            derivatives.publish_file(tmp_png, dest)
        finally:
            tmp_png.unlink(missing_ok=True)


def _ask[T](settings: Settings, ask: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run the API's own code on a session of its own, in a thread of its own,
    for a caller that already runs an event loop."""

    async def run() -> T:
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as db:
                return await ask(db)
        finally:
            await engine.dispose()

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, run()).result()


def _prune(settings: Settings, revision_id: int, key: str) -> None:
    """Drop images of ``key``'s kind (assembly or step) that the guide and
    assembly as they are now do not want, and everything if the version was
    purged while drawing."""
    step = key.startswith(assembly_views.STEP_PREFIX)
    source = step_views if step else assembly_views
    others = {
        path.stem: path
        for path in assembly_views.image_dir(settings, revision_id).glob("*.png")
        if not path.name.startswith(".")
        and path.stem.startswith(assembly_views.STEP_PREFIX) == step
        and path.stem != key
    }
    try:
        if others:
            for stem in _ask(settings, lambda db: source.unwanted(db, revision_id, set(others))):
                others[stem].unlink(missing_ok=True)
    except Exception:
        logger.warning("could not prune images of version %s", revision_id, exc_info=True)
    with base.sync_session() as session:
        if session.get(Revision, revision_id) is None:
            assembly_views.remove_images(settings, [revision_id])


def _render(
    revision_id: int,
    key: str,
    instances: list[dict],
    camera: dict | None,
    shapes: dict[str, dict] | None = None,
) -> None:
    settings = get_settings()
    lock, failed, attempts = assembly_views.redis_keys(revision_id, key)
    slots = assembly_views.slot_keys(revision_id)[0]
    client = get_sync_redis(settings.redis_url)

    def done() -> None:
        client.delete(lock, attempts)
        client.zrem(slots, key)

    dest = assembly_views.image_dir(settings, revision_id) / f"{key}.png"
    if dest.is_file():
        done()
        return
    runs = client.incr(attempts)
    client.expire(attempts, _ATTEMPTS_TTL_S)
    if runs > MAX_ATTEMPTS:  # earlier runs died without reporting
        client.set(failed, "render_failed", ex=assembly_views.FAILED_TTL_S)
        done()
        return
    # A killed worker must not keep the key "pending", or hold its slot, for long.
    client.set(lock, "1", ex=TIME_LIMIT_S + 30)
    if camera is not None:
        client.zadd(slots, {key: time.time() + TIME_LIMIT_S + 30})
    try:
        _draw(settings, instances, dest, camera, shapes)
        _prune(settings, revision_id, key)
    except Exception as exc:
        logger.warning("assembly image of version %s failed", revision_id, exc_info=True)
        reason = "too_large" if isinstance(exc, parts.PartsTooLarge) else "render_failed"
        client.set(failed, reason, ex=assembly_views.FAILED_TTL_S)
    done()


_LIMITS = {
    "soft_time_limit": SOFT_TIME_LIMIT_S,
    "time_limit": TIME_LIMIT_S,
    "ignore_result": True,
}


@celery_app.task(name="app.tasks.assembly_views.render", **_LIMITS)
def render(revision_id: int, key: str, instances: list[dict], keep: list[str]) -> None:
    """An assembly preview. ``keep`` is what workers before this one prune by;
    the signature stays for them."""
    _render(revision_id, key, instances, None)


@celery_app.task(name="app.tasks.assembly_views.render_step_hw", **_LIMITS)
def render_step_hw(
    revision_id: int, key: str, instances: list[dict], camera: dict, shapes: dict
) -> None:
    """A step picture with hardware. Its own name, so that an older worker
    refuses it instead of leaving pieces out."""
    _render(revision_id, key, instances, camera, shapes)


@celery_app.task(name="app.tasks.assembly_views.render_step", **_LIMITS)
def render_step(revision_id: int, key: str, instances: list[dict], camera: dict) -> None:
    """A guide step picture. Its own name: an older worker refuses it."""
    _render(revision_id, key, instances, camera)


_HOLE_ATTEMPTS = 2  # runs that may die (out of memory) before a part is failed
_HOLE_SECONDS = 100


def _part_mesh(settings: Settings, blob_hash: str, node: str | None) -> trimesh.Trimesh:
    """One part as its placements have it: file coordinates, Z up."""
    instance = {"blob_hash": blob_hash, "node": node, "matrix": np.eye(4).reshape(-1)}
    if check_size(settings, [instance]) > holes.MAX_FACES:
        raise holes.TooLarge("too many triangles to search")
    mesh = compose(settings, [instance]).to_geometry()
    mesh.apply_transform(convert._Y_UP_TO_Z_UP)
    return mesh


def _store_holes(blob_hash: str, part_key: str, found: list[dict] | None) -> None:
    values = {"blob_hash": blob_hash, "part_key": part_key, "v": holes.VERSION, "holes": found}
    values["incomplete"] = getattr(found, "incomplete", False)
    with base.sync_session() as session:
        try:
            session.execute(insert(PartHoles).values(**values).on_conflict_do_nothing())
            session.commit()
        except IntegrityError:  # the blob is gone
            session.rollback()


@celery_app.task(
    name="app.tasks.assembly_views.find_part_holes",
    soft_time_limit=120,
    time_limit=150,
    ignore_result=True,
)
def find_part_holes(blob_hash: str, part_key: str, node: str | None) -> None:
    """Search one part mesh for holes and tell the pages that wait."""
    settings = get_settings()
    lock, attempts, waiting = part_holes.redis_keys(blob_hash, part_key)
    client = get_sync_redis(settings.redis_url)
    runs = client.incr(attempts)
    client.expire(attempts, _ATTEMPTS_TTL_S)
    try:
        if runs > _HOLE_ATTEMPTS:  # earlier runs died without reporting
            _store_holes(blob_hash, part_key, None)
        else:
            mesh = _part_mesh(settings, blob_hash, node)
            found = holes.find_in(mesh, time.monotonic() + _HOLE_SECONDS)
            _store_holes(blob_hash, part_key, found)
    except OSError:  # storage away, or the mesh is gone: tried again later
        logger.warning("could not read a part to search for holes", exc_info=True)
        client.set(part_holes.failed_key(blob_hash, part_key), "1", ex=part_holes.LOCK_TTL_S)
    except Exception:
        logger.warning("could not search %s for holes", blob_hash, exc_info=True)
        _store_holes(blob_hash, part_key, None)
    revisions = client.smembers(waiting)
    client.delete(lock, attempts, waiting)
    for revision_id in revisions:
        payload = {"type": part_holes.EVENT, "revision_id": int(revision_id)}
        events.publish_event_sync(settings.redis_url, payload)


@celery_app.task(name="app.tasks.assembly_views.count_guide_warnings", **_LIMITS)
def count_guide_warnings(revision_id: int) -> None:
    """How many warnings a guide has, told to open pages."""
    settings = get_settings()
    if _ask(settings, lambda db: guides.count_warnings(db, revision_id)):
        payload = {"type": "guide.warnings_counted", "revision_id": revision_id}
        events.publish_event_sync(settings.redis_url, payload)


_CAD_ATTEMPTS = 2  # runs that may die (out of memory) before a file is failed
_CAD_LIMITS = {"soft_time_limit": 900, "time_limit": 960, "ignore_result": True}


def _convert_cad(settings: Settings, file_id: int) -> tuple[str, trimesh.Trimesh, BlobFormat]:
    """The file's mesh, stored for drawing: ``(blob hash, mesh, format)``."""
    with base.sync_session() as session:
        file = session.get(HardwareFile, file_id)
        if file is None:
            raise ValueError("the file was removed")
        blob_hash, name = file.blob_hash, file.name
        kept_as = session.get(Blob, blob_hash).format
    fmt = layout.infer_blob_kind_format(name)[1]
    kept = hardware_cad.source_path(settings, blob_hash, kept_as.value)
    with tempfile.TemporaryDirectory(prefix="tdmm-cad-") as tmp:
        src = Path(tmp) / f"file.{fmt.value}"  # readers go by the suffix
        src.symlink_to(kept.resolve(strict=True))
        mesh = hardware_cad.convert_file(src, fmt)
    data = mesh.export(file_type="glb")
    derivatives.publish_bytes(data, hardware_cad.mesh_path(settings, blob_hash))
    return blob_hash, mesh, fmt


def _same_pose(
    old: dict, made: dict, mesh: trimesh.Trimesh, shape: dict | None, known: dict | None
) -> dict:
    """``old`` on the new mesh; one of another size asks for a check."""
    was = np.ptp(old["box"], axis=0)
    if np.allclose(np.ptp(made["box"], axis=0), was, rtol=0.01, atol=1e-3):
        return old | made
    differs = hardware_cad.size_differs(mesh.vertices, shape, old, known)
    return old | made | {"sure": False, "size_differs": differs}


def _drop_choices(session: Session, file: HardwareFile) -> None:
    of = HardwareFile.source_id.is_not_distinct_from(file.source_id)
    where = (HardwareFile.hardware_id == file.hardware_id, of, HardwareFile.id != file.id)
    stmt = update(HardwareFile).where(*where, HardwareFile.cad_state == "pending")
    session.execute(stmt.values(cad_state=None))


@celery_app.task(name="app.tasks.assembly_views.convert_hardware_cad", **_CAD_LIMITS)
def convert_hardware_cad(hardware_id: int, file_id: int, blob_hash: str) -> None:
    """Reduce an entry's drawn file to a small mesh and find how it sits."""
    settings = get_settings()
    client = get_sync_redis(settings.redis_url)
    queued, attempts = hardware_files.redis_keys(file_id, blob_hash)
    with base.sync_session() as session:
        file = session.get(HardwareFile, file_id)
        if file is None or file.cad_state != "pending":
            client.delete(queued, attempts)
            return  # removed, done already, or another was chosen
    runs = client.incr(attempts)
    client.expire(attempts, _ATTEMPTS_TTL_S)
    mesh = fmt = error = None
    if runs > _CAD_ATTEMPTS:
        error = "converting it took too much memory or time"
    else:
        try:
            blob_hash, mesh, fmt = _convert_cad(settings, file_id)
        except SoftTimeLimitExceeded:
            error = "converting it took too long"
        except sandbox.TooMuchMemory as exc:
            error = str(exc)
        except Exception:  # hostile or broken files: whatever the reader raises
            logger.warning("could not convert hardware file %s", file_id, exc_info=True)
            error = "could not read the file"
    with base.sync_session() as session:
        row = session.get(HardwareItem, hardware_id, with_for_update=True)
        file = session.get(HardwareFile, file_id)
        holder = row
        if row is not None and file is not None and file.source_id is not None:
            holder = session.get(HardwareSource, file.source_id, with_for_update=True)
        if holder is None or file is None or file.blob_hash != blob_hash:
            return  # replaced or removed meanwhile
        drawn = holder.cad_file_id == file_id
        if not drawn and file.cad_state != "pending":
            return  # another was chosen since
        file.cad_state, file.cad_error = (None, None) if error is None else ("failed", error)
        ready = holder.cad_state == "ready"
        if error is None:
            made = {"faces": len(mesh.faces), "box": mesh.bounds.tolist(), "blob": blob_hash}
            shape, known = hardware.shape_dict(row), hardware.known_sizes(row)
            if drawn and ready:  # new bytes of the drawn file sit as the old ones did
                pose = _same_pose(holder.cad_pose, made, mesh, shape, known)
            else:
                pose = hardware_cad.fit(mesh, shape, fmt, known) | {"by": "auto"} | made
                pack = session.get(HardwarePackFile, file_id)
                if pack is not None and pack.pose:  # the pack says how it sits
                    differs = hardware_cad.size_differs(mesh.vertices, shape, pack.pose, known)
                    pose |= pack.pose | {"by": "pack", "sure": True, "size_differs": differs}
            if not drawn:  # and no older one still converting takes it back
                _drop_choices(session, file)
            holder.cad_state, holder.cad_pose, holder.cad_error = "ready", pose, None
            holder.cad_file_id, holder.cad_name = file_id, file.name
            holder.cad_by_user_id = file.added_by_user_id
        elif drawn and not ready:  # else what is drawn stays
            holder.cad_state, holder.cad_pose, holder.cad_error = "failed", None, error
        row.updated_at = func.now()
        session.commit()
    client.delete(attempts)
    payload = {"type": "hardware.updated", "ids": [hardware_id]}
    events.publish_event_sync(settings.redis_url, payload)


def _turn(import_id: int) -> str:
    return f"hardware_import:cad:{import_id}"


def queue_import_cad(import_id: int) -> None:
    """One conversion of an import is in the queue at a time, whatever it brought."""
    client = get_sync_redis(get_settings().redis_url)
    if not client.set(_turn(import_id), "1", nx=True, ex=hardware_files.QUEUED_TTL_S):
        return
    try:
        convert_import_cad.apply_async(args=[import_id])
    except Exception:  # the requeue picks it up
        client.delete(_turn(import_id))
        logger.warning("could not queue the CAD files of import %s", import_id, exc_info=True)


@celery_app.task(name="app.tasks.assembly_views.convert_import_cad", **_CAD_LIMITS)
def convert_import_cad(import_id: int) -> None:
    """Converts an import's next file, then goes to the end of the queue again, so
    that other people's files are converted in between."""
    client = get_sync_redis(get_settings().redis_url)
    stmt = (
        select(HardwareFile.hardware_id, HardwareFile.id, HardwareFile.blob_hash)
        .join(HardwarePackFile, HardwarePackFile.file_id == HardwareFile.id)
        .where(HardwarePackFile.import_id == import_id, HardwareFile.cad_state == "pending")
        .order_by(HardwareFile.id)
        .limit(1)
    )
    with base.sync_session() as session:
        job = session.execute(stmt).first()
    if job is None:
        client.delete(_turn(import_id))
        return
    convert_hardware_cad(*job)
    client.set(_turn(import_id), "1", ex=hardware_files.QUEUED_TTL_S)
    convert_import_cad.apply_async(args=[import_id])


REQUEUE_INTERVAL_S = 60


@celery_app.task(name="app.tasks.assembly_views.requeue_hardware_cad", **_LIMITS)
def requeue_hardware_cad() -> None:
    """Conversions that wait with nothing queued: the broker was away, or the
    task was lost."""
    client = get_sync_redis(get_settings().redis_url)
    stmt = (
        select(
            HardwareFile.hardware_id,
            HardwareFile.id,
            HardwareFile.blob_hash,
            HardwarePackFile.import_id,
        )
        .outerjoin(HardwarePackFile, HardwarePackFile.file_id == HardwareFile.id)
        .where(HardwareFile.cad_state == "pending")
    )
    with base.sync_session() as session:
        waiting = session.execute(stmt).all()
    for import_id in {w.import_id for w in waiting} - {None}:
        queue_import_cad(import_id)
    waiting = [w[:3] for w in waiting if w.import_id is None]
    for hardware_id, file_id, blob_hash in waiting:
        queued, _ = hardware_files.redis_keys(file_id, blob_hash)
        if not client.set(queued, "1", nx=True, ex=hardware_files.QUEUED_TTL_S):
            continue
        try:
            convert_hardware_cad.apply_async(args=[hardware_id, file_id, blob_hash])
        except Exception:
            client.delete(queued)
            raise

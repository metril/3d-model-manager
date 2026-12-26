"""Draws one assembly preview image (``services.assembly_views``)."""

from __future__ import annotations

import json
import logging
import os
import struct
import tempfile
from pathlib import Path

import numpy as np
import trimesh

from app.config import Settings, get_settings
from app.models import Revision
from app.models.enums import DerivativeKind
from app.pipeline import convert, parts
from app.pipeline.render import render_glb_png
from app.services import assembly_views, derivatives
from app.services.redis_pool import get_sync_redis
from app.tasks import base
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

SOFT_TIME_LIMIT_S = 300
TIME_LIMIT_S = 360
MAX_ATTEMPTS = 2  # runs that may die (killed worker) before the key is failed
_ATTEMPTS_TTL_S = 3600
IMAGE_SIZE = 1024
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


def check_size(settings: Settings, instances: list[dict]) -> None:
    """``PartsTooLarge`` before loading more than can be drawn."""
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


def compose(settings: Settings, instances: list[dict]) -> trimesh.Scene:
    """One Y-up scene. Copies share their mesh, and each GLB is read once."""
    loaded: dict[Path, trimesh.Scene] = {}
    scene = trimesh.Scene()
    added: dict[tuple[Path, str], str] = {}
    count = 0
    for instance in instances:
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
        for matrix, geometry in pieces:
            node = f"n{count}"
            count += 1
            transform = place @ matrix
            if name := added.get((path, geometry)):
                scene.graph.update(
                    frame_from=scene.graph.base_frame,
                    frame_to=node,
                    matrix=transform,
                    geometry=name,
                )
            else:
                name = added[(path, geometry)] = f"g{len(added)}"
                scene.add_geometry(
                    source.geometry[geometry], geom_name=name, node_name=node, transform=transform
                )
    return scene


def _draw(settings: Settings, instances: list[dict], dest: Path) -> None:
    check_size(settings, instances)
    with tempfile.TemporaryDirectory(prefix="tdmm-asmview-") as tmp:
        merged = Path(tmp) / "merged.glb"
        compose(settings, instances).export(merged, file_type="glb")
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tdmm-asmview-", suffix=".tmp.png")
        os.close(fd)
        tmp_png = Path(tmp_name)
        try:
            render_glb_png(merged, tmp_png, size=IMAGE_SIZE, camera=CAMERA)
            derivatives.publish_file(tmp_png, dest)
        finally:
            tmp_png.unlink(missing_ok=True)


def _prune(settings: Settings, revision_id: int, keep: set[str]) -> None:
    """Drop images that no longer match the document, and everything if the
    version was purged while the image was being drawn."""
    for path in assembly_views.image_dir(settings, revision_id).glob("*.png"):
        if path.stem not in keep and not path.name.startswith("."):
            path.unlink(missing_ok=True)
    with base.sync_session() as session:
        if session.get(Revision, revision_id) is None:
            assembly_views.remove_images(settings, [revision_id])


@celery_app.task(
    name="app.tasks.assembly_views.render",
    soft_time_limit=SOFT_TIME_LIMIT_S,
    time_limit=TIME_LIMIT_S,
    ignore_result=True,
)
def render(revision_id: int, key: str, instances: list[dict], keep: list[str]) -> None:
    settings = get_settings()
    lock, failed, attempts = assembly_views.redis_keys(revision_id, key)
    client = get_sync_redis(settings.redis_url)
    dest = assembly_views.image_dir(settings, revision_id) / f"{key}.png"
    if dest.is_file():
        client.delete(lock)
        return
    runs = client.incr(attempts)
    client.expire(attempts, _ATTEMPTS_TTL_S)
    if runs > MAX_ATTEMPTS:  # earlier runs died without reporting
        client.set(failed, "render_failed", ex=assembly_views.FAILED_TTL_S)
        client.delete(lock, attempts)
        return
    # A killed worker must not keep the key "pending" for long.
    client.set(lock, "1", ex=TIME_LIMIT_S + 30)
    try:
        _draw(settings, instances, dest)
        _prune(settings, revision_id, set(keep))
    except Exception as exc:
        logger.warning("assembly image of version %s failed", revision_id, exc_info=True)
        reason = "too_large" if isinstance(exc, parts.PartsTooLarge) else "render_failed"
        client.set(failed, reason, ex=assembly_views.FAILED_TTL_S)
    client.delete(lock, attempts)

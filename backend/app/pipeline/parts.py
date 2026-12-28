"""Keep the parts of a multi-part 3MF or STEP file: a manifest plus a scene
with one node per part. Pure file-in, data-out, like ``convert``.

Everything is in the file's own frame (mm, Z-up). The scene turns it Y-up in
its ``root`` node; the part nodes carry the part-to-file transforms (identity,
with the mesh already placed, where the transform has shear).
"""

from __future__ import annotations

import hashlib
import json
import struct
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import cascadio
import numpy as np
import trimesh

from app.models.enums import BlobFormat
from app.pipeline import convert, meshload, plates3mf, sandbox, threemf_colour

MAX_PARTS = 2000
MAX_TRIANGLES = 10_000_000
MAX_GLB_BYTES = 1 << 30
_MAX_DEPTH = 8
_MAX_NAME = 80
_MAX_KEY = 400
_KEY_HEAD = 380
_STEP_MM = 1000.0


class PartsTooLarge(Exception):
    pass


@dataclass
class PartsResult:
    parts: list[dict]  # manifest entries
    scene: trimesh.Scene


@dataclass
class _Geom:
    """Shared by repeated objects: local-frame mesh plus, optionally, colour."""

    key: str
    vertices: np.ndarray
    faces: np.ndarray
    color: str  # manifest hex
    mesh: trimesh.Trimesh  # what goes into the GLB


@dataclass
class _Node:
    name: str
    transform: np.ndarray  # local -> file
    geom: _Geom | None = None
    children: list[_Node] = field(default_factory=list)


class _Budget:
    def __init__(self) -> None:
        self.parts = 0
        self.triangles = 0

    def add(self, triangles: int) -> None:
        self.parts += 1
        self.triangles += triangles
        if self.parts > MAX_PARTS:
            raise PartsTooLarge(f"more than {MAX_PARTS} parts")
        if self.triangles > MAX_TRIANGLES:
            raise PartsTooLarge(f"more than {MAX_TRIANGLES} triangles")


def _hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(int(c) for c in rgb[:3]))


_DEFAULT_HEX = _hex(threemf_colour.DEFAULT_RGBA)


def _scale_translation(matrix: np.ndarray, factor: float) -> np.ndarray:
    out = matrix.copy()
    out[:3, 3] *= factor
    return out


def _digest(*arrays: np.ndarray) -> str:
    h = hashlib.sha1()
    for a in arrays:
        h.update(np.ascontiguousarray(a).tobytes())
    return h.hexdigest()


def _escape(name: str) -> str:
    return name.replace("%", "%25").replace("/", "%2F").replace("#", "%23")


def _cap_key(key: str) -> str:
    if len(key) <= _MAX_KEY:
        return key
    return f"{key[:_KEY_HEAD]}~{hashlib.sha1(key.encode()).hexdigest()[:12]}"


def fingerprint(vertices: np.ndarray, faces: np.ndarray, transform: np.ndarray) -> str:
    """sha1 of the sorted triangle centroids in file coordinates, to 0.01 mm."""
    world = trimesh.transformations.transform_points(vertices, transform)
    cents = np.rint(world[faces].mean(axis=1) * 100).astype(np.int64)
    return _digest(cents[np.lexsort(cents.T[::-1])])


def _bbox(vertices: np.ndarray, faces: np.ndarray, transform: np.ndarray) -> list[list[float]]:
    used = vertices[np.unique(faces)]
    world = trimesh.transformations.transform_points(used, transform)
    return [[round(float(v), 4) for v in end] for end in (world.min(axis=0), world.max(axis=0))]


def _splits(matrix: np.ndarray) -> bool:
    """Whether a viewer can take it apart into translation, rotation and scale
    (no shear); negative scale is fine."""
    linear = matrix[:3, :3]
    scale = np.linalg.norm(linear, axis=0)
    if scale.min() <= 1e-12:
        return False
    axes = linear / scale
    return bool(np.allclose(axes.T @ axes, np.eye(3), rtol=0, atol=1e-4))


def _assemble(roots: list[_Node]) -> PartsResult:
    """Name, key and emit every node with geometry, in document order."""
    # A sole geometry-less root is only the design's name: leave it out of keys.
    # Node transforms are already relative to the file.
    if len(roots) == 1 and roots[0].geom is None:
        roots = roots[0].children
    parts: list[dict] = []
    scene = trimesh.Scene()
    scene.graph.update(frame_from="world", frame_to="root", matrix=convert._Z_UP_TO_Y_UP)
    geometry: dict[object, str] = {}
    fingerprints: dict[tuple, str] = {}

    def walk(nodes: list[_Node], path: list[str], keys: list[str]) -> None:
        seen: Counter[str] = Counter()
        for node in nodes:
            name = (node.name or "").strip()[:_MAX_NAME] or "part"
            seen[name] += 1
            suffix = f"#{seen[name]}" if seen[name] > 1 else ""
            here, hkeys = [*path, name + suffix], [*keys, _escape(name) + suffix]
            geom = node.geom
            if geom is not None:
                node_id = f"p{len(parts):04d}"
                t = node.transform
                fp_key = (geom.key, t.tobytes())
                if fp_key not in fingerprints:
                    fingerprints[fp_key] = fingerprint(geom.vertices, geom.faces, t)
                # Three.js would distort a sheared node: bake it into a mesh.
                baked = not _splits(t)
                placed = np.eye(4) if baked else t
                mesh_key = fp_key if baked else geom.key
                if mesh_key not in geometry:
                    geometry[mesh_key] = f"m{len(geometry):04d}"
                    scene.add_geometry(
                        geom.mesh.copy().apply_transform(t) if baked else geom.mesh,
                        geom_name=geometry[mesh_key],
                        node_name=node_id,
                        parent_node_name="root",
                        transform=placed,
                    )
                else:
                    scene.graph.update(
                        frame_from="root",
                        frame_to=node_id,
                        matrix=placed,
                        geometry=geometry[mesh_key],
                    )
                parts.append(
                    {
                        "key": _cap_key("/".join(hkeys)),
                        "name": here[-1],
                        "path": here,
                        "node": node_id,
                        "bbox": _bbox(geom.vertices, geom.faces, t),
                        "triangles": len(geom.faces),
                        "transform": [round(float(v), 6) + 0.0 for v in placed.reshape(-1)],
                        "color": geom.color,
                        "fingerprint": fingerprints[fp_key],
                    }
                )
            walk(node.children, here, hkeys)

    walk(roots, [], [])
    return PartsResult(parts, scene)


# -- 3MF ----------------------------------------------------------------------


def _part_names(zf: zipfile.ZipFile) -> dict[int, list[str]]:
    """Positional ``<part>`` names per object from ``model_settings.config``."""
    root = threemf_colour._model_settings_root(zf)
    if root is None:
        return {}
    out: dict[int, list[str]] = {}
    for obj in root.findall("object"):
        oid = obj.get("id", "")
        if oid.isdigit():
            out[int(oid)] = [
                next(
                    (
                        m.get("value", "").strip()
                        for m in part.findall("metadata")
                        if m.get("key") == "name"
                    ),
                    "",
                )
                for part in obj.findall("part")
            ]
    return out


class _ThreeMF:
    def __init__(self, path: Path) -> None:
        import lib3mf

        with zipfile.ZipFile(path) as zf:
            self.item_oids = plates3mf._build_item_object_ids(zf)
            self.plates = plates3mf.parse_unsliced_plates(zf)
            self.bed = plates3mf.read_bed(zf)
            info = threemf_colour.read_colour_info(zf)
            self.objects = info.objects if info else threemf_colour.read_object_infos(zf)
            self.info = info if info and info.is_multicolour else None
            self.names = plates3mf._object_names(zf)
            self.part_names = _part_names(zf)
        self.wrapper = lib3mf.get_wrapper()
        self.model = self.wrapper.CreateModel()
        self.model.QueryReader("3mf").ReadFromFile(str(path))
        self.unit = meshload._LIB3MF_UNIT_TO_MM.get(int(self.model.GetUnit()), 1.0)
        self.meshes: dict[int, tuple[np.ndarray, np.ndarray, str] | None] = {}
        self.geoms: dict[str, _Geom] = {}
        self.budget = _Budget()

    def raw_mesh(self, rid: int) -> tuple[np.ndarray, np.ndarray, str] | None:
        if rid not in self.meshes:
            obj = self.model.GetMeshObjectByID(rid)
            count = obj.GetTriangleCount()
            if count > MAX_TRIANGLES:
                raise PartsTooLarge(f"more than {MAX_TRIANGLES} triangles")
            v = np.array([p.Coordinates for p in obj.GetVertices()], dtype=np.float64)
            f = np.array([t.Indices for t in obj.GetTriangleIndices()], dtype=np.int64)
            if len(v) == 0 or len(f) == 0:
                self.meshes[rid] = None
            else:
                v = v * self.unit
                self.meshes[rid] = (v, f, _digest(v, f))
        return self.meshes[rid]

    def geom(self, rid: int, transform: np.ndarray, paint: tuple | None) -> _Geom | None:
        raw = self.raw_mesh(rid)
        if raw is None:
            return None
        vertices, faces, key = raw
        self.budget.add(len(faces))
        color, painted = _DEFAULT_HEX, None
        if paint is not None and self.info is not None:
            plate, oid, part_index = paint
            # Layer colour changes depend on where the part sits, so paint it
            # placed in the file and bring it back.
            world = trimesh.Trimesh(vertices, faces, process=False)
            world.apply_transform(transform)
            painted = threemf_colour.paint_part(world, self.info, plate, oid, part_index)
        if painted is not None and len(painted.faces):
            fc = np.asarray(painted.visual.face_colors)
            values, counts = np.unique(fc, axis=0, return_counts=True)
            color = _hex(values[counts.argmax()])
            painted = threemf_colour.bake_vertex_colours(painted)
            local = trimesh.transformations.transform_points(
                painted.vertices, np.linalg.inv(transform)
            )
            vcol = np.asarray(painted.visual.vertex_colors)
            key = _digest(np.rint(local * 1000).astype(np.int64), painted.faces, vcol)
            if key not in self.geoms:
                mesh = trimesh.Trimesh(local, painted.faces, vertex_colors=vcol, process=False)
                self.geoms[key] = _Geom(key, vertices, faces, color, mesh)
        elif key not in self.geoms:
            mesh = trimesh.Trimesh(vertices, faces, process=False)
            self.geoms[key] = _Geom(key, vertices, faces, color, mesh)
        return self.geoms[key]

    def node(
        self,
        obj,
        name: str,
        matrix: np.ndarray,
        plate: int,
        oid: int | None,
        part_index: int | None,
        depth: int,
    ) -> _Node | None:
        """``matrix`` is in file units; the node's transform is in mm."""
        if depth > _MAX_DEPTH:
            return None
        transform = _scale_translation(matrix, self.unit)
        if obj.IsMeshObject():
            paint = None if oid is None else (plate, oid, part_index)
            geom = self.geom(obj.GetResourceID(), transform, paint)
            return None if geom is None else _Node(name, transform, geom)
        if not obj.IsComponentsObject():
            return None
        comps = self.model.GetComponentsObjectByID(obj.GetResourceID())
        children = []
        for i in range(comps.GetComponentCount()):
            if depth == 0 and not threemf_colour.is_display_part(self.objects, oid, i):
                continue
            comp = comps.GetComponent(i)
            target = comp.GetObjectResource()
            sub = meshload._lib3mf_matrix(comp.GetTransform()) if comp.HasTransform() else np.eye(4)
            names = self.part_names.get(oid, []) if depth == 0 and oid is not None else []
            child = self.node(
                target,
                (names[i] if i < len(names) else "") or target.GetName(),
                matrix @ sub,
                plate,
                oid,
                i if depth == 0 else part_index,
                depth + 1,
            )
            if child is not None:
                children.append(child)
        if not children:
            return None
        # A wrapper around a single mesh is that part, under the outer name.
        if len(children) == 1 and not children[0].children:
            return _Node(name or children[0].name, children[0].transform, children[0].geom)
        return _Node(name, transform, None, children)

    def roots(self) -> list[_Node]:
        items = []
        it = self.model.GetBuildItems()
        while it.MoveNext():
            item = it.GetCurrent()
            matrix = (
                meshload._lib3mf_matrix(item.GetObjectTransform())
                if item.HasObjectTransform()
                else np.eye(4)
            )
            items.append((item.GetObjectResource(), matrix))
        oids = self.item_oids if len(self.item_oids) == len(items) else [None] * len(items)
        plate_of = self.plate_of(items, oids) if self.info is not None else {}
        out = []
        for pos, (obj, matrix) in enumerate(items):
            oid = oids[pos]
            name = (self.names.get(oid) if oid is not None else None) or obj.GetName()
            node = self.node(obj, name, matrix, plate_of.get(pos, -1), oid, None, 0)
            if node is not None:
                out.append(node)
        return out

    def plate_of(self, items, oids) -> dict[int, int]:
        """Build item position -> plate index, as ``plates3mf`` assigns them."""
        if not self.plates:
            return {}

        def bounds(obj, matrix, depth=0):
            if depth > _MAX_DEPTH:
                return []
            if obj.IsMeshObject():
                raw = self.raw_mesh(obj.GetResourceID())
                if raw is None:
                    return []
                m = _scale_translation(matrix, self.unit)
                world = trimesh.transformations.transform_points(raw[0], m)
                return [world.min(axis=0), world.max(axis=0)]
            if not obj.IsComponentsObject():
                return []
            comps = self.model.GetComponentsObjectByID(obj.GetResourceID())
            out = []
            for i in range(comps.GetComponentCount()):
                c = comps.GetComponent(i)
                sub = meshload._lib3mf_matrix(c.GetTransform()) if c.HasTransform() else np.eye(4)
                out += bounds(c.GetObjectResource(), matrix @ sub, depth + 1)
            return out

        boxes = []
        for obj, matrix in items:
            pts = bounds(obj, matrix)
            boxes.append((np.min(pts, axis=0), np.max(pts, axis=0)) if pts else None)
        assigned = plates3mf._assign_items(boxes, oids, self.plates, self.bed)
        return {pos: idx for idx, positions in assigned.items() for pos in positions}


# -- STEP ---------------------------------------------------------------------

_COMPONENT = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def read_glb(path: Path) -> tuple[dict, memoryview]:
    data = memoryview(path.read_bytes())
    if len(data) < 20 or bytes(data[:4]) != b"glTF":
        raise ValueError("not a GLB file")
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(bytes(data[20 : 20 + length]))
    return doc, data[20 + length + 8 :]


def _accessor(doc: dict, blob: memoryview, index: int) -> np.ndarray:
    acc = doc["accessors"][index]
    view = doc["bufferViews"][acc["bufferView"]]
    dtype = np.dtype(_COMPONENT[acc["componentType"]])
    width, count = _WIDTH[acc["type"]], acc["count"]
    start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    item = dtype.itemsize * width
    stride = view.get("byteStride") or item
    if count == 0:
        return np.empty((0, width), dtype)
    raw = np.frombuffer(blob, np.uint8, (count - 1) * stride + item, start)
    rows = np.lib.stride_tricks.sliding_window_view(raw, item)[::stride]
    return np.ascontiguousarray(rows).view(dtype).reshape(count, width)


def _node_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape(4, 4).T
    x, y, z, w = node.get("rotation", [0, 0, 0, 1])
    m = trimesh.transformations.quaternion_matrix([w, x, y, z])
    m[:3, :3] = m[:3, :3] @ np.diag(node.get("scale", [1, 1, 1]))
    m[:3, 3] = node.get("translation", [0, 0, 0])
    return m


def _srgb(linear) -> str:
    c = np.clip(np.asarray(linear[:3], dtype=np.float64), 0, 1)
    out = np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)
    return _hex(np.rint(out * 255))


def _step_geom(doc: dict, blob: memoryview, index: int) -> _Geom | None:
    vertices, faces, colours, offset = [], [], [], 0
    for prim in doc["meshes"][index]["primitives"]:
        if prim.get("mode", 4) != 4 or "POSITION" not in prim.get("attributes", {}):
            continue
        v = _accessor(doc, blob, prim["attributes"]["POSITION"]).astype(np.float64) * _STEP_MM
        idx = (
            _accessor(doc, blob, prim["indices"]).astype(np.int64).reshape(-1)
            if "indices" in prim
            else np.arange(len(v))
        )
        f = idx[: len(idx) // 3 * 3].reshape(-1, 3)
        if not len(f):
            continue
        material = doc["materials"][prim["material"]] if "material" in prim else {}
        pbr = material.get("pbrMetallicRoughness", {})
        colours.append((tuple(pbr.get("baseColorFactor", (1.0, 1.0, 1.0, 1.0))), len(f), bool(pbr)))
        vertices.append(v)
        faces.append(f + offset)
        offset += len(v)
    if not faces:
        return None
    v, f = np.vstack(vertices), np.vstack(faces)
    main = max(colours, key=lambda c: c[1])
    mesh = trimesh.Trimesh(v, f, process=False)
    color = _srgb(main[0]) if main[2] else _DEFAULT_HEX
    if len({c[0] for c in colours}) > 1:
        face_colours = np.repeat(
            np.rint(np.array([c[0] for c in colours]) * 255).astype(np.uint8),
            [c[1] for c in colours],
            axis=0,
        )
        mesh.visual = trimesh.visual.ColorVisuals(mesh, face_colors=face_colours)
        mesh = threemf_colour.bake_vertex_colours(mesh)
    elif main[2]:
        material = trimesh.visual.material.PBRMaterial(
            baseColorFactor=np.rint(np.array(main[0]) * 255).astype(np.uint8),
            metallicFactor=0.0,
            roughnessFactor=0.8,
        )
        mesh.visual = trimesh.visual.TextureVisuals(material=material)
    key = _digest(v, f, np.array([c[0] for c in colours]), np.array([c[1] for c in colours]))
    return _Geom(key, v, f, color, mesh)


def _step_roots(glb: Path) -> list[_Node]:
    """Names and placements from the glTF node tree (trimesh renames
    duplicate names in an order-dependent way)."""
    doc, blob = read_glb(glb)
    nodes = doc.get("nodes", [])
    geoms: dict[int, _Geom | None] = {}
    budget = _Budget()

    def build(index: int, parent: np.ndarray, depth: int) -> _Node | None:
        if depth > 64:
            return None
        node = nodes[index]
        world = parent @ _node_matrix(node)
        geom = None
        if (mesh := node.get("mesh")) is not None:
            if mesh not in geoms:
                geoms[mesh] = _step_geom(doc, blob, mesh)
            geom = geoms[mesh]
            if geom is not None:
                budget.add(len(geom.faces))
        children = [c for i in node.get("children", []) if (c := build(i, world, depth + 1))]
        if geom is None and not children:
            return None
        return _Node(node.get("name", ""), _scale_translation(world, _STEP_MM), geom, children)

    scenes = doc.get("scenes") or [{}]
    top = scenes[doc.get("scene", 0)].get("nodes", [])
    return [n for i in top if (n := build(i, np.eye(4), 0))]


@sandbox.bounded
def extract_parts(
    src: Path, fmt: BlobFormat, work_dir: Path, *, cad_raw: Path | None = None
) -> PartsResult:
    """``cad_raw`` is cascadio's output kept by the convert step; without it a
    STEP file is converted again."""
    if fmt is BlobFormat.THREEMF:
        return _assemble(_ThreeMF(src).roots())
    if fmt is BlobFormat.STEP:
        if cad_raw is None or not cad_raw.exists():
            cad_raw = work_dir / "parts_raw.glb"
            cascadio.step_to_glb(str(src), str(cad_raw), tol_linear=0.1, tol_angular=0.5)
        return _assemble(_step_roots(cad_raw))
    raise ValueError(f"extract_parts: unsupported format {fmt}")

"""Pictures of the actions of an assembly guide: the state at an action's start
(or after it), with arrows along the paths of what moves. Cached and drawn like
assembly pictures (``services.assembly_views``); the visibility rule is the one
of the web viewer.

A request must not cost more the longer the guide is: what an action needs from
those before it is kept in a small ``Index``, built once per version of the guide
and assembly from the steps' stored motion, off the event loop."""

from __future__ import annotations

import asyncio
import hashlib
import json
from bisect import bisect_left
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field

import anyio
import numpy as np
import trimesh
from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import RevisionAssembly
from app.pipeline import convert, hardware_cad, hardware_mesh
from app.services import (
    assemblies,
    assembly_views,
    blob_parts,
    guides,
    hardware,
    hardware_shapes,
)
from app.services import guide_store as store
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version

STEP_VERSION = 3  # of the colours, arrows, camera, background and key
_HOME = (0.0, 0.0, 0.0)
_CACHED = 8  # indexes per process
_ONE_ARROW = 12  # pieces of a place above which it gets one arrow
_SLIDE = 15.0  # mm a piece without a path slides in from, at least

Target = tuple[str, int]  # component id, placement index


@dataclass
class Shown:
    offset: tuple[float, ...] = _HOME  # from the assembled place, mm
    new: bool = False
    arrow: list | None = None  # the path ahead, relative to ``offset``


@dataclass
class Action:
    adds: list[dict]
    moves: list[dict]
    camera: dict
    places: list[dict] = field(default_factory=list)


@dataclass
class Piece:
    """One bought part of a place, drawn like a placement of a component."""

    component: str  # the place's id
    index: int
    shape: str  # key of its mesh
    seat: np.ndarray  # 4x4: where it rests
    triangles: int
    group: bool  # one arrow for all of its place


@dataclass
class Index:
    counts: dict[str, int]  # placements per component and pieces per place
    places: dict[str, dict] = field(default_factory=dict)  # by id
    actions: list[Action] = field(default_factory=list)
    position: dict[str, int] = field(default_factory=dict)  # by action id
    first: dict[Target, int] = field(default_factory=dict)  # first action naming it
    # where it rests: ``(actions that moved it, the offset after each)``
    rests: dict[Target, tuple[list[int], list[tuple]]] = field(default_factory=dict)

    def targets(self, entry: dict) -> list[Target]:
        cid = entry["component"]
        count = self.counts.get(cid, 0)
        picked = range(count) if entry["placements"] is None else entry["placements"]
        return [(cid, p) for p in picked if p < count]

    def here(self, action: Action, slides: dict) -> tuple[set[Target], dict[Target, list]]:
        """What an action names, and the path of what it moves (the last wins).
        A place appears in its own action along its path, or along ``slides``."""
        paths = {t: e["path"] for e in action.moves for t in self.targets(e)}
        for place in action.places:
            entry = {"component": place["id"], "placements": None}
            path = place.get("path") or slides.get(place["id"]) or [_HOME]
            paths |= {t: path for t in self.targets(entry)}
        return {t for e in action.adds for t in self.targets(e)} | paths.keys(), paths

    def state(
        self, i: int, slides: dict | None = None
    ) -> tuple[dict[Target, Shown], dict[Target, Shown]]:
        """What is visible ``(before, after)`` action ``i``. Placements no action
        names are there from the start; the others from the first that does."""
        shown: dict[Target, Shown] = {}
        for cid, count in self.counts.items():
            for p in range(count):
                first = self.first.get((cid, p))
                if first is not None and first >= i:
                    continue
                moved, offsets = self.rests.get((cid, p), ((), ()))
                n = bisect_left(moved, i)
                shown[cid, p] = Shown(offsets[n - 1] if n else _HOME)
        here, paths = self.here(self.actions[i], slides or {})
        before, after = dict(shown), shown
        for target in here:
            rest = shown[target].offset if target in shown else _HOME
            before[target], after[target] = _change(paths.get(target), rest)
        return before, after


def _change(path: list | None, rest: tuple) -> tuple[Shown, Shown]:
    """A named placement ``(before, after)`` the action."""
    if path is None:
        return Shown(rest, new=True), Shown(rest, new=True)
    start = tuple(path[0])
    ahead = [[round(v - s, 6) + 0.0 for v, s in zip(p, start, strict=True)] for p in path]
    return Shown(start, new=True, arrow=ahead), Shown(tuple(path[-1]), new=True)


def build_index(actions: list[dict], components: list[dict]) -> Index:
    """``actions``: ``id, adds, moves, places, camera`` in document order."""
    index = Index({c["id"]: len(c["placements"]) for c in components})
    for i, raw in enumerate(actions):
        # A component added after a place took its id keeps the name.
        places = [p for p in raw.get("places") or () if p["id"] not in index.counts]
        for place in places:
            index.places[place["id"]] = place
            index.counts[place["id"]] = len(place["at"])
        action = Action(raw["adds"], raw["moves"], raw["camera"] or {}, places)
        index.actions.append(action)
        index.position[raw["id"]] = i
        here, paths = index.here(action, {})
        for target in here:
            index.first.setdefault(target, i)
        for target, path in paths.items():
            moved, offsets = index.rests.setdefault(target, ([], []))
            rest = tuple(path[-1])
            if rest != (offsets[-1] if offsets else _HOME):
                moved.append(i)
                offsets.append(rest)
    return index


def _instance(item, state: Shown, cache: dict, i) -> dict:
    base = cache.get((i, state.offset))
    if base is None:
        if isinstance(item, Piece):
            matrix = item.seat.copy()
            matrix[:3, 3] += state.offset
            values = [round(float(v), 6) + 0.0 for v in matrix.reshape(-1)]
            base = {"shape": item.shape, "matrix": values}
            if item.group:
                base["group"] = item.component
        else:
            base = assembly_views._instance(item, state.offset)
        cache[(i, state.offset)] = base
    return {**base, "new": state.new, "arrow": state.arrow}


@dataclass
class Kit:
    """The meshes the places of a guide are drawn with, from the catalogue."""

    shapes: dict[str, dict] = field(default_factory=dict)  # by key
    of_item: dict[str, tuple[str, int]] = field(default_factory=dict)  # key, triangles
    slides: dict[str, list] = field(default_factory=dict)  # default paths by place
    pending: set[str] = field(default_factory=set)  # items whose file is being converted

    def pieces(self, index: Index, targets) -> list[Piece]:
        out = []
        frames: dict[str, np.ndarray] = {}
        for pid, k in targets:
            place = index.places.get(pid)
            if place is None or place["item"] not in self.of_item:
                continue
            key, triangles = self.of_item[place["item"]]
            frame = frames.get(pid)
            if frame is None:
                frame = frames[pid] = hardware_mesh.frame(place["axis"], place.get("turn") or 0)
            seat = frame.copy()
            seat[:3, 3] = place["at"][k]
            group = len(place["at"]) > _ONE_ARROW
            out.append(Piece(pid, k, key, seat, triangles, group))
        return out


def _drawn_form(entry, holder) -> tuple[dict, int, float] | None:
    """``(what the worker draws, its triangles, its length along z)``; ``holder``:
    the entry or the named maker, whose file is drawn."""
    if holder.cad_state == "ready":
        pose = holder.cad_pose
        shape = {"cad": pose["blob"], "faces": pose["faces"]}
        shape["pose"] = {k: pose[k] for k in ("unit", "rotation", "seat")}
        corners = trimesh.bounds.corners(pose["box"])
        length = float(np.ptp(hardware_cad.posed(corners, shape["pose"])[:, 2]))
        return shape, pose["faces"], length
    if (nominal := hardware_shapes.shape(entry.category, entry.spec)) is None:
        return None
    shape = nominal.model_dump(mode="json")
    return shape, len(hardware_mesh.build(shape).faces), nominal.length


async def _kit(db: AsyncSession, head, index: Index) -> Kit:
    kit = Kit()
    if not index.places:
        return kit
    items = head.doc["items"]
    catalogue = await guides._catalogue(db, items, lock=False)
    lengths: dict[str, float] = {}
    for item in items:
        if (entry := catalogue.get(item["hardware_id"])) is None:
            continue
        holder = hardware.drawn(entry, item.get("source_id"))
        if holder.cad_state == "pending":
            kit.pending.add(item["id"])
        if (drawn := _drawn_form(entry, holder)) is None:
            continue
        shape, faces, length = drawn
        data = json.dumps([hardware_mesh.VERSION, shape], sort_keys=True).encode()
        key = hashlib.sha256(data).hexdigest()[:16]
        kit.shapes[key] = shape
        kit.of_item[item["id"]] = key, faces
        lengths[item["id"]] = length
    for pid, place in index.places.items():
        if place["item"] in lengths:
            reach = max(1.5 * lengths[place["item"]], _SLIDE)
            start = [round(float(v) * reach, 6) + 0.0 for v in place["axis"]]
            kit.slides[pid] = [start, [0.0, 0.0, 0.0]]
    return kit


def _digest(instance: dict) -> int:
    data = json.dumps(instance, sort_keys=True).encode()
    return int.from_bytes(hashlib.sha256(data).digest())


def _key(total: int, count: int, camera: dict) -> str:
    """``total`` sums the instances' digests: the same whatever their order, and
    cheap to carry from one action to the next."""
    versions = [
        assembly_views.RENDER_VERSION,
        STEP_VERSION,
        convert.GLB_VERSION,
        blob_parts.PARTS_VERSION,
    ]
    data = json.dumps([versions, count, f"{total % 2**256:x}", camera], sort_keys=True)
    return assembly_views.STEP_PREFIX + hashlib.sha256(data.encode()).hexdigest()


def all_keys(index: Index, drawn: list, slides: dict | None = None) -> Iterator[str]:
    """The keys of every action, before and after, in one pass."""
    at = {(d.component, d.index): i for i, d in enumerate(drawn)}
    matrices: dict = {}
    digests: dict = {}

    def digest(i: int, state: Shown) -> int:
        arrow = None if state.arrow is None else tuple(map(tuple, state.arrow))
        memo = (i, state.offset, state.new, arrow)
        if (found := digests.get(memo)) is None:
            found = digests[memo] = _digest(_instance(drawn[i], state, matrices, i))
        return found

    unnamed = [i for t, i in at.items() if t not in index.first]
    total = sum(digest(i, Shown()) for i in unnamed)
    count = len(unnamed)
    rest: dict[Target, tuple] = {}  # named so far
    for action in index.actions:
        here, paths = index.here(action, slides or {})
        before, after, shown = total, total, count
        for target in here:
            i = at.get(target)
            if i is None:
                continue
            was = 0 if target not in rest else digest(i, Shown(rest[target]))
            start, end = _change(paths.get(target), rest.get(target, _HOME))
            before += digest(i, start) - was
            after += digest(i, end) - was
            shown += target not in rest
        yield _key(before, shown, action.camera)
        yield _key(after, shown, action.camera)
        for target in here:
            offset = tuple(paths[target][-1]) if target in paths else rest.get(target, _HOME)
            if (i := at.get(target)) is not None:
                if target in rest:
                    total -= digest(i, Shown(rest[target]))
                else:
                    count += 1
                total += digest(i, Shown(offset))
            rest[target] = offset


async def _motion(db: AsyncSession, revision_id: int) -> list[str]:
    return [r[2] for r in await store.ordered(db, revision_id, "s.motion::text")]


def _decode(rows: list[str]) -> list[dict]:
    return [action for raw in rows for action in json.loads(raw)]


_indexes: OrderedDict[tuple, Index] = OrderedDict()
_building: dict[tuple, asyncio.Future] = {}


async def _index(db: AsyncSession, revision_id: int, head, assembly: RevisionAssembly) -> Index:
    """The cached index of the version's guide."""
    key = (revision_id, head.version, head.updated_at, assembly.version, assembly.updated_at)
    if found := _indexes.get(key):
        _indexes.move_to_end(key)
        return found
    await db.commit()  # wait for another request or a slot holding no connection
    loop = asyncio.get_running_loop()
    if (waiting := _building.get(key)) and waiting.get_loop() is loop:
        return await asyncio.shield(waiting)
    future = _building[key] = loop.create_future()
    try:
        components = assembly.doc["components"]
        async with guides.large(head.size):
            async with guides.snapshot(db):  # the version the actions are of
                head = await guides.head_row(db, revision_id) or head
                rows = await _motion(db, revision_id)
            built = (revision_id, head.version, head.updated_at, *key[3:])
            found = await anyio.to_thread.run_sync(lambda: build_index(_decode(rows), components))
        _indexes[built] = found
        while len(_indexes) > _CACHED:
            _indexes.popitem(last=False)
        future.set_result(found)
        return found
    except BaseException:
        future.cancel()  # the waiters' requests fail; the next one builds again
        raise
    finally:
        _building.pop(key, None)


async def lookup(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    action_id: str,
    end: bool = False,
) -> assembly_views.Image:
    """The read check comes first."""
    _, revision = await readable_version(db, actor, version_id)
    head = await guides.head_row(db, revision.id)
    if head is None or guides.is_blank(head.doc):
        raise guides.no_guide(version_id)
    assembly = await assemblies._row(db, revision.id)
    components = assembly.doc["components"] if assembly else []
    index = await _index(db, revision.id, head, assembly) if components else None
    position = None if index is None else index.position.get(action_id)
    if position is None:
        known = index is None and await guides.has_action(db, revision.id, action_id)
        if not known:
            raise OpError(status.HTTP_404_NOT_FOUND, "no_action", "no such action in the guide")
        raise OpError(
            status.HTTP_404_NOT_FOUND, "no_assembly", f"version {version_id} has no assembly"
        )
    drawn, missing, pending = await assembly_views._resolve_drawn(db, revision.id, components)
    camera = index.actions[position].camera
    kit = await _kit(db, head, index)

    def compose() -> tuple[str, list[dict], set[str]]:
        shown = index.state(position, kit.slides)[end]
        visible = {cid for cid, _ in shown}
        if pending & visible:
            raise assembly_views._pending()
        cache: dict = {}
        picked = [(i, d) for i, d in enumerate(drawn) if (d.component, d.index) in shown]
        placed = sorted(t for t in shown if t[0] in index.places)
        if any(index.places[pid]["item"] in kit.pending for pid, _ in placed):
            raise assembly_views._pending()
        pieces = kit.pieces(index, placed)
        picked += [((p.component, p.index), p) for p in pieces]
        assembly_views._check_drawable([d for _, d in picked])
        instances = [_instance(d, shown[d.component, d.index], cache, i) for i, d in picked]
        key = _key(sum(map(_digest, instances)), len(instances), camera)
        return key, instances, visible

    key, instances, visible = await anyio.to_thread.run_sync(compose)
    used = {i["shape"] for i in instances if "shape" in i}

    def args() -> list:
        out = [instances, camera]
        # More arguments are another task, which an older worker refuses.
        return out + [{k: kit.shapes[k] for k in used}] if used else out

    return await assembly_views._cached(
        settings, revision.id, key, [cid for cid in missing if cid in visible], args
    )


async def unwanted(db: AsyncSession, revision_id: int, keys: set[str]) -> set[str]:
    """Which of these step keys no action of the current guide wants. None while
    a part of the assembly is still being processed."""
    assembly = await assemblies._row(db, revision_id)
    if assembly is None or not assembly.doc["components"]:
        return keys
    components = assembly.doc["components"]
    drawn, _, pending = await assembly_views._resolve_drawn(db, revision_id, components)
    if pending:
        return set()
    left = set(keys)
    head = await guides.head_row(db, revision_id)
    index = build_index(_decode(await _motion(db, revision_id)), components)
    kit = Kit() if head is None else await _kit(db, head, index)
    every = [(p, k) for p in index.places for k in range(index.counts[p])]
    drawn = [*drawn, *kit.pieces(index, every)]
    for key in all_keys(index, drawn, kit.slides):
        left.discard(key)
        if not left:
            break
    return left

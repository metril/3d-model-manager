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
from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import RevisionAssembly
from app.pipeline import convert
from app.services import assemblies, assembly_views, blob_parts, guides
from app.services import guide_store as store
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version

STEP_VERSION = 3  # of the colours, arrows, camera, background and key
_HOME = (0.0, 0.0, 0.0)
_CACHED = 8  # indexes per process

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


@dataclass
class Index:
    counts: dict[str, int]  # placements per component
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

    def here(self, action: Action) -> tuple[set[Target], dict[Target, list]]:
        """What an action names, and the path of what it moves (the last wins)."""
        paths = {t: e["path"] for e in action.moves for t in self.targets(e)}
        return {t for e in action.adds for t in self.targets(e)} | paths.keys(), paths

    def state(self, i: int) -> tuple[dict[Target, Shown], dict[Target, Shown]]:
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
        here, paths = self.here(self.actions[i])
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
    """``actions``: ``id, adds, moves, camera`` in document order."""
    index = Index({c["id"]: len(c["placements"]) for c in components})
    for i, raw in enumerate(actions):
        action = Action(raw["adds"], raw["moves"], raw["camera"] or {})
        index.actions.append(action)
        index.position[raw["id"]] = i
        here, paths = index.here(action)
        for target in here:
            index.first.setdefault(target, i)
        for target, path in paths.items():
            moved, offsets = index.rests.setdefault(target, ([], []))
            rest = tuple(path[-1])
            if rest != (offsets[-1] if offsets else _HOME):
                moved.append(i)
                offsets.append(rest)
    return index


def _instance(item, state: Shown, cache: dict, i: int) -> dict:
    base = cache.get((i, state.offset))
    if base is None:
        base = cache[(i, state.offset)] = assembly_views._instance(item, state.offset)
    return {**base, "new": state.new, "arrow": state.arrow}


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


def all_keys(index: Index, drawn: list) -> Iterator[str]:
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
        here, paths = index.here(action)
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

    def compose() -> tuple[str, list[dict], set[str]]:
        shown = index.state(position)[end]
        visible = {cid for cid, _ in shown}
        if pending & visible:
            raise assembly_views._pending()
        cache: dict = {}
        picked = [(i, d) for i, d in enumerate(drawn) if (d.component, d.index) in shown]
        assembly_views._check_drawable([d for _, d in picked])
        instances = [_instance(d, shown[d.component, d.index], cache, i) for i, d in picked]
        key = _key(sum(map(_digest, instances)), len(instances), camera)
        return key, instances, visible

    key, instances, visible = await anyio.to_thread.run_sync(compose)
    return await assembly_views._cached(
        settings,
        revision.id,
        key,
        [cid for cid in missing if cid in visible],
        lambda: [instances, camera],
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
    index = build_index(_decode(await _motion(db, revision_id)), components)
    for key in all_keys(index, drawn):
        left.discard(key)
        if not left:
            break
    return left

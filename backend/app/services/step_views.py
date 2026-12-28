"""Pictures of the actions of an assembly guide: the state at an action's start
(or after it), with arrows along the paths of what moves. Cached and drawn like
assembly pictures (``services.assembly_views``); the visibility rule is the one
of the web viewer."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.pipeline import convert
from app.services import assemblies, assembly_views, blob_parts, guides
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version

STEP_VERSION = 1  # of the colours, arrows and camera
_HOME = (0.0, 0.0, 0.0)


@dataclass
class Shown:
    offset: tuple[float, ...] = _HOME  # from the assembled place, mm
    new: bool = False
    arrow: list | None = None  # the path ahead, relative to ``offset``


def states(actions: list[dict], components: list[dict]):
    """For each action in document order, ``(before, after)``: what is visible,
    by ``(component id, placement index)``. Placements no action names are there
    from the start; the others appear with the first action that names them."""
    counts = {c["id"]: len(c["placements"]) for c in components}

    def targets(entry: dict) -> list[tuple[str, int]]:
        cid = entry["component"]
        count = counts.get(cid, 0)
        picked = range(count) if entry["placements"] is None else entry["placements"]
        return [(cid, p) for p in picked if p < count]

    named = {t for a in actions for e in (*a["adds"], *a["moves"]) for t in targets(e)}
    shown = {(cid, p): Shown() for cid, n in counts.items() for p in range(n)}
    shown = {t: s for t, s in shown.items() if t not in named}
    for action in actions:
        paths: dict[tuple, list] = {}
        for entry in action["moves"]:
            for target in targets(entry):
                paths.setdefault(target, []).extend(entry["path"])
        here = {t for e in action["adds"] for t in targets(e)} | paths.keys()
        before = {t: Shown(s.offset) for t, s in shown.items()}
        after = dict(before)
        for target in here:
            rest = shown[target].offset if target in shown else _HOME
            path = paths.get(target)
            if path is None:
                before[target] = after[target] = Shown(rest, new=True)
                continue
            start = tuple(path[0])
            ahead = [[round(v - s, 6) + 0.0 for v, s in zip(p, start, strict=True)] for p in path]
            before[target] = Shown(start, new=True, arrow=ahead)
            after[target] = Shown(tuple(path[-1]), new=True)
        yield before, after
        shown = {t: Shown(s.offset) for t, s in after.items()}


def _instances(drawn: list, shown: dict, cache: dict) -> list[dict]:
    out = []
    for i, item in enumerate(drawn):
        state = shown.get((item.component, item.index))
        if state is None:
            continue
        base = cache.get((i, state.offset))
        if base is None:
            base = cache[(i, state.offset)] = assembly_views._instance(item, state.offset)
        out.append({**base, "new": state.new, "arrow": state.arrow})
    return out


def _key(instances: list[dict], camera: dict) -> str:
    content = sorted(json.dumps(i, sort_keys=True) for i in instances)
    versions = [
        assembly_views.RENDER_VERSION,
        STEP_VERSION,
        convert.GLB_VERSION,
        blob_parts.PARTS_VERSION,
    ]
    data = json.dumps([versions, content, camera], sort_keys=True)
    return assembly_views.STEP_PREFIX + hashlib.sha256(data.encode()).hexdigest()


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
    row = await guides._row(db, revision.id)
    if row is None or not any(row.doc[k] for k in ("notes", "parts", "items", "tools", "sections")):
        raise guides.no_guide(version_id)
    actions = [action for *_, action in guides._actions(row.doc)]
    index = next((i for i, a in enumerate(actions) if a["id"] == action_id), None)
    if index is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "no_action", "no such action in the guide")
    assembly = await assemblies._row(db, revision.id)
    if assembly is None or not assembly.doc["components"]:
        raise OpError(
            status.HTTP_404_NOT_FOUND, "no_assembly", f"version {version_id} has no assembly"
        )
    components = assembly.doc["components"]
    drawn, missing, pending = await assembly_views._resolve_drawn(db, revision.id, components)

    for i, pair in enumerate(states(actions, components)):
        if i == index:
            shown = pair[end]
            break
    visible = {cid for cid, _ in shown}
    if pending & visible:
        raise assembly_views._pending()
    assembly_views._check_drawable([d for d in drawn if (d.component, d.index) in shown])
    cache: dict = {}
    instances = _instances(drawn, shown, cache)
    camera = actions[index]["camera"] or {}

    def keep() -> list[str]:
        keys = set()
        for action, pair in zip(actions, states(actions, components), strict=True):
            for state in pair:
                keys.add(_key(_instances(drawn, state, cache), action["camera"] or {}))
        return sorted(keys)

    return await assembly_views._cached(
        settings,
        revision.id,
        _key(instances, camera),
        [cid for cid in missing if cid in visible],
        instances,
        keep,
        camera,
    )

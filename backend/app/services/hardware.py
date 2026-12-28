"""The shared hardware catalogue: identity, names, search, and who may change
it. Callers hold no rules."""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
import trimesh
from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import HardwareFile, HardwareItem, Model, Revision, RevisionGuide, User
from app.pipeline import hardware_cad
from app.schemas.hardware import (
    CadOut,
    CadPose,
    HardwareAddOut,
    HardwareBatch,
    HardwareEntryIn,
    HardwareFileOut,
    HardwareKind,
    HardwareOut,
    HardwarePage,
    HardwarePatchIn,
    HardwareResult,
    HardwareSuggestion,
    Spec,
)
from app.services import events, hardware_search, hardware_shapes, hardware_typed, layout
from app.services.assemblies import ValidationOpError, parse_body
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp

_BATCH = 500  # rows of one insert
logger = logging.getLogger(__name__)

_SCREW_HEADS = {"socket": "ISO 4762", "button": "ISO 7380", "countersunk": "ISO 10642"}
_SCREW_HEADS |= {"hex": "ISO 4017"}
_HEAD_NAMES = {"low_profile": "low profile socket", "flange": "hex flange"}
_HEAD_NAMES |= {"button_flange": "button flange"}
_WASHERS = {"flat": "ISO 7089", "large": "ISO 7093"}
# -- identity and name ----------------------------------------------------


def _text_key(text: str) -> str:
    """As two texts are compared: without case and extra spaces."""
    return " ".join(text.lower().split())


def _plain(value: Any) -> Any:
    """Inside lists and objects too: numbers written the one way (10.0 is 10),
    text as ``_text_key``. Stored in keys: never change it."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        number = float(hardware_search.num(value))
        return int(number) if number.is_integer() else number
    if isinstance(value, str):
        return _text_key(value)
    if isinstance(value, dict):
        return {_text_key(k): _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value]


def _name(s: dict[str, Any]) -> str:
    size = lambda *keys: " x ".join(hardware_search.num(s[k]) for k in keys)  # noqa: E731
    match s["category"]:
        case "screw":
            name = f"{s['thread']} x {size('length')}"
            if s["head"] == "set":
                name = f"Set screw, {name}"
            elif s["head"] == "shoulder":
                collar = f"{size('shoulder_diameter')} x {size('shoulder_length')}"
                name = f"Shoulder screw, {collar}, {name}"
            else:
                name = f"Screw, {_HEAD_NAMES.get(s['head'], s['head'])} head, {name}"
        case "nut":
            style = "T-slot" if s["style"] == "t_slot" else s["style"].replace("_", " ")
            name = f"Nut, {style}, {s['thread']}"
        case "washer":
            name = f"Washer, {s['style']}, {s['thread']}"
        case "insert":
            od = size("outside_diameter")
            kind = "Wood insert" if s.get("style") == "wood" else "Heat-set insert"
            name = f"{kind}, {s['thread']} x {size('length')}, OD {od}"
        case "standoff":
            ends = s["ends"].replace("_", "-")
            name = f"Standoff, {ends}, {s['thread']} x {size('length')}"
        case "magnet":
            keys = ("diameter",) if s["shape"] == "disc" else ("length", "width")
            name = f"Magnet, {size(*keys, 'thickness')}"
        case "threaded_rod":
            name = f"Threaded rod, {s['thread']} x {size('length')}"
        case "pin":
            name = f"Pin, {size('diameter', 'length')}"
        case "spring":
            od, wire = size("outside_diameter"), size("wire")
            name = f"Spring, OD {od}, wire {wire}, {size('length')} long"
        case "o_ring":
            name = f"O-ring, {size('inside_diameter', 'section')}"
        case "rivet":
            head = "large flange" if s["head"] == "large" else s["head"]
            name = f"Rivet, {head} head, {size('diameter', 'length')}"
        case "spacer":
            inner, outer = size("inside_diameter"), size("outside_diameter")
            name = f"Spacer, ID {inner}, OD {outer}, {size('length')} long"
        case "custom":
            sizes = " x ".join(hardware_search.num(v) for v in s.get("size") or ())
            name = ", ".join(x for x in (s["kind"], s.get("label"), sizes) if x)
        case "bearing":
            name = f"Bearing {s['code']}"
    extras = [
        "self-tapping" if s.get("self_tapping") else None,
        s.get("drive"),
        s.get("grade"),
        s.get("material"),
        s.get("finish"),
    ]
    return ", ".join([name, *(e for e in extras if e)])


def _standard(s: dict[str, Any]) -> str | None:
    """Metric parts only; nothing is guessed."""
    if not s.get("thread", "").startswith("M"):
        return None
    match s["category"]:
        case "screw" if not s.get("self_tapping"):
            return _SCREW_HEADS.get(s["head"])
        case "nut" if s["style"] == "hex":
            return "ISO 4032"
        case "washer":
            return _WASHERS.get(s["style"])
    return None


def build(spec: Spec) -> dict[str, Any]:
    """``category, spec, key, name, standard`` of a catalogue entry."""
    data = {
        k: int(v) if isinstance(v, float) and v.is_integer() else v
        for k, v in spec.model_dump(exclude_none=True).items()
        if v is not False and (k, v) != ("style", "heat_set")
    }
    fields = []
    for field, value in sorted(data.items()):
        if field in ("category", "rate"):  # not identity
            continue
        if isinstance(value, dict | list | tuple):
            value = json.dumps(_plain(value), sort_keys=True)
        elif isinstance(value, str):
            value = _text_key(value)
        else:
            value = hardware_search.num(value)
        fields.append(f"{field}={value}".replace("|", "/"))
    return {
        "category": data["category"],
        "spec": data,
        "key": "|".join([data["category"], *fields]),
        "name": _name(data),
        "standard": _standard(data),
    }


def build_spec(spec: dict) -> dict[str, Any]:
    """``build`` of an unchecked spec."""
    return build(parse_body(HardwareEntryIn, {"spec": spec}).spec)


# -- search ---------------------------------------------------------------


def shape_dict(row: HardwareItem) -> dict | None:
    """The row's drawn form, as ``pipeline.hardware_mesh`` takes it."""
    shape = hardware_shapes.shape(row.category, row.spec)
    return None if shape is None else shape.model_dump(mode="json")


def _cad(row: HardwareItem, viewer: tuple[int, bool] | None, names: dict) -> CadOut | None:
    if row.cad_file_id is None:
        return None
    pose = row.cad_pose
    mesh_url = None
    if row.cad_state == "ready":
        mesh_url = f"/api/hardware/{row.id}/cad/mesh?v={pose['blob'][:16]}"
    return CadOut(
        file_id=row.cad_file_id,
        name=row.cad_name,
        state=row.cad_state,
        error=row.cad_error,
        pose=pose and CadPose(**{k: pose[k] for k in ("unit", "rotation", "seat")}),
        pose_sure=bool(pose and pose["sure"]),
        size_differs=bool(pose and pose["size_differs"]),
        mesh_url=mesh_url,
        by=names.get(row.cad_by_user_id),
        can_edit=viewer is not None and may_edit(row, *viewer),
    )


def may_edit(row: HardwareItem, user_id: int, is_admin: bool) -> bool:
    """Who added the entry, and admins."""
    return is_admin or row.created_by_user_id == user_id


def out(
    row: HardwareItem,
    viewer: tuple[int, bool] | None = None,
    names: dict | None = None,
    files: list[HardwareFileOut] | None = None,
) -> HardwareOut:
    """``viewer``: ``(user id, is admin)``."""
    computed = ("shape", "cad", "files", "can_edit")
    fields = [f for f in HardwareOut.model_fields if f not in computed]
    found = HardwareOut(**{f: getattr(row, f) for f in fields})
    found.shape = hardware_shapes.shape(row.category, row.spec)
    found.cad = _cad(row, viewer, names or {})
    found.files = files or []
    found.can_edit = viewer is not None and may_edit(row, *viewer)
    return found


async def listed(
    db: AsyncSession, rows: list[HardwareItem], viewer: tuple[int, bool] | None
) -> list[HardwareOut]:
    """``out`` of each with its files and who gave them."""
    if not rows:
        return []
    files: dict[int, list[HardwareFileOut]] = {}
    stmt = (
        select(HardwareFile)
        .where(HardwareFile.hardware_id.in_([r.id for r in rows]))
        .order_by(func.lower(HardwareFile.name), HardwareFile.id)
    )
    for f in await db.scalars(stmt):
        entry = HardwareFileOut(id=f.id, name=f.name, kind=f.kind, size=f.size)
        files.setdefault(f.hardware_id, []).append(entry)
    ids = {r.cad_by_user_id for r in rows if r.cad_by_user_id is not None}
    names = {}
    if ids:
        stmt = select(User.id, User.username).where(User.id.in_(ids))
        names = dict((await db.execute(stmt)).all())
    return [out(r, viewer, names, files.get(r.id)) for r in rows]


async def get(db: AsyncSession, hardware_id: int, viewer: tuple[int, bool] | None) -> HardwareOut:
    row = None
    if 0 < hardware_id < 2**63:
        row = await db.get(HardwareItem, hardware_id, populate_existing=True)
    if row is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such hardware")
    return (await listed(db, [row], viewer))[0]


def _columns(row: HardwareItem) -> dict:
    """What search reads of an entry: written with it."""
    return hardware_search.columns(
        row.category, row.spec, row.name, row.standard, row.brand, row.part_number
    )


def _suggest(q: str) -> tuple[list[dict], dict]:
    """``(built entries, what was understood)`` of a typed part."""
    spec, understood = hardware_typed.read(q)
    if spec is None:
        return [], understood
    try:
        entry = parse_body(HardwareEntryIn, {"spec": spec})
    except OpError:
        return [], understood
    return [build(entry.spec)], understood


async def _page(
    db: AsyncSession,
    q: str | None,
    category: str | None,
    kind: str | None,
    start: int,
    page_size: int,
    viewer: tuple[int, bool] | None,
) -> HardwarePage:
    query = hardware_search.words(q or "")
    where = [HardwareItem.search.like(hardware_search.like(w), escape="\\") for w in query]
    if category:
        where.append(HardwareItem.category == category)
    if kind:
        same = func.lower(func.regexp_replace(HardwareItem.spec["kind"].astext, r"\s+", " ", "g"))
        where.append(same == _text_key(kind))
    order = [HardwareItem.rank, HardwareItem.category, HardwareItem.sort_key, HardwareItem.id]
    if pattern := hardware_search.exact(query):
        order.insert(0, HardwareItem.search.like(pattern, escape="\\").desc())
    total = await db.scalar(select(func.count()).select_from(HardwareItem).where(*where))
    stmt = select(HardwareItem).where(*where).order_by(*order).offset(start).limit(page_size)
    rows = list(await db.scalars(stmt))
    page = HardwarePage(items=await listed(db, rows, viewer), total=total)
    if start + len(rows) < total:
        page.next_cursor = str(start + len(rows))
    if q and start == 0:
        built, understood = _suggest(q)
        for one in built:
            if await _by_key(db, one["key"]) is None:
                shape = hardware_shapes.shape(one["category"], one["spec"])
                page.suggested.append(
                    HardwareSuggestion(
                        spec=one["spec"], name=one["name"], standard=one["standard"], shape=shape
                    )
                )
        if not built:
            page.understood = understood or None
    return page


async def search_many(
    db: AsyncSession,
    queries: list[str | None],
    *,
    category: str | None = None,
    kind: str | None = None,
    page: int = 1,
    page_size: int = 100,
    cursor: str | None = None,
    viewer: tuple[int, bool] | None = None,
) -> list[HardwarePage]:
    """One page per query; ``cursor`` (with one query) is an earlier ``next_cursor``."""
    if not (1 <= page <= 1_000_000 and 1 <= page_size <= 200):
        raise OpError(422, "invalid", "page must be 1-1000000 and page_size 1-200")
    if not 1 <= len(queries) <= 20:
        raise OpError(422, "invalid", "q takes 1 to 20 searches")
    texts = (*queries, category, kind)
    if any("\x00" in v or len(v) > 200 for v in texts if v is not None):
        raise OpError(422, "invalid", "q, category and kind must be plain text of at most 200")
    start = (page - 1) * page_size
    if cursor is not None:
        if len(queries) != 1 or not (cursor.isdecimal() and len(cursor) <= 9):
            raise OpError(422, "invalid", "cursor: a next_cursor, with its one q")
        start = int(cursor)
    return [await _page(db, q, category, kind, start, page_size, viewer) for q in queries]


async def search(
    db: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    kind: str | None = None,
    page: int = 1,
    page_size: int = 100,
    cursor: str | None = None,
    viewer: tuple[int, bool] | None = None,
) -> HardwarePage:
    pages = await search_many(
        db,
        [q],
        category=category,
        kind=kind,
        page=page,
        page_size=page_size,
        cursor=cursor,
        viewer=viewer,
    )
    return pages[0]


def short(item: HardwareOut) -> dict[str, Any]:
    """What tells an entry apart; the name already carries the spec."""
    keys = ("id", "name", "brand", "part_number", "hole_mm", "notes")
    out = {k: v for k in keys if (v := getattr(item, k)) is not None}
    if len(out.get("notes", "")) > 300:
        out["notes"] = out["notes"][:300] + "..."
    if item.cad:
        out["cad"] = item.cad.state
    if item.files:
        out["files"] = [f.model_dump() for f in item.files]
    if item.cad and item.cad.state == "ready":
        out["pose_sure"] = item.cad.pose_sure
    return out


# -- write ----------------------------------------------------------------


async def _announce(settings: Settings, ids: list[int]) -> None:
    """After the commit: open pages reread what shows these entries."""
    await events.publish_event(settings.redis_url, {"type": "hardware.updated", "ids": ids})


async def kinds(db: AsyncSession) -> list[HardwareKind]:
    """What the catalogue holds: each built-in kind, and each free one as most
    often written (case and spaces aside), with how many entries."""
    spelled = HardwareItem.spec["kind"].astext
    same = func.lower(func.regexp_replace(spelled, r"\s+", " ", "g"))
    stmt = select(HardwareItem.category, func.mode().within_group(spelled), func.count()).group_by(
        HardwareItem.category, same
    )
    found = [
        HardwareKind(category=category, kind=kind, count=count)
        for category, kind, count in await db.execute(stmt)
    ]
    return sorted(found, key=lambda k: (k.category, (k.kind or "").lower()))


async def _by_key(db: AsyncSession, key: str) -> HardwareItem | None:
    return await db.scalar(select(HardwareItem).where(HardwareItem.key == key))


async def add(
    db: AsyncSession,
    settings: Settings,
    user_id: int,
    body: bytes | dict,
    *,
    added_by_ai: bool = False,
) -> HardwareAddOut:
    """One result per entry; a bad one never blocks the others. The new ones are
    inserted in one statement in key order, so concurrent batches cannot deadlock."""
    raws = parse_body(HardwareBatch, body).items
    results: dict[int, HardwareResult] = {}
    good: dict[int, tuple[dict, HardwareEntryIn]] = {}
    for index, raw in enumerate(raws):
        try:
            entry = parse_body(HardwareEntryIn, raw)
            good[index] = build(entry.spec), entry
        except OpError as exc:
            results[index] = HardwareResult(index=index, status="invalid", error=str(exc.detail))
    keys = {built["key"] for built, _ in good.values()}
    have = set(await db.scalars(select(HardwareItem.key).where(HardwareItem.key.in_(keys))))

    new: dict[str, dict] = {}
    claim: dict[str, int] = {}  # key: the entry that adds it
    for index, (built, entry) in good.items():
        key = built["key"]
        if key in have or key in new:
            continue
        claim[key] = index
        new[key] = {
            **built,
            **entry.model_dump(exclude={"spec"}),
            **hardware_search.columns(
                built["category"],
                built["spec"],
                built["name"],
                built["standard"],
                entry.brand,
                entry.part_number,
            ),
            "created_by_user_id": user_id,
            "added_by_ai": added_by_ai,
        }
    added: set[str] = set()
    ordered = [new[k] for k in sorted(new)]
    for i in range(0, len(ordered), _BATCH):
        stmt = (
            insert(HardwareItem)
            .values(ordered[i : i + _BATCH])
            .on_conflict_do_nothing(index_elements=["key"])
            .returning(HardwareItem.key)
        )
        added.update(await db.scalars(stmt))
    if ordered:
        await db.commit()
    rows = {
        r.key: r for r in await db.scalars(select(HardwareItem).where(HardwareItem.key.in_(keys)))
    }
    for index, (built, _) in good.items():
        if index in results:
            continue
        key = built["key"]
        state = "added" if key in added and claim.get(key) == index else "exists"
        results[index] = HardwareResult(index=index, status=state, item=out(rows[key]))
    if added:
        await _announce(settings, sorted(rows[key].id for key in added))
    return HardwareAddOut(results=[results[i] for i in sorted(results)])


def _require_own(row: HardwareItem, viewer: tuple[int, bool]) -> None:
    if not may_edit(row, *viewer):
        raise OpError(
            status.HTTP_403_FORBIDDEN,
            "no_permission",
            "only who added this entry, or an admin, can change or delete it",
        )


async def _locked(db: AsyncSession, hardware_id: int) -> HardwareItem:
    row = None
    if 0 < hardware_id < 2**63:
        row = await db.get(HardwareItem, hardware_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such hardware")
    return row


def _taken() -> OpError:
    return OpError(status.HTTP_409_CONFLICT, "exists", "another entry already has this spec")


def _guides_with(hardware_id: int):
    return select(RevisionGuide.id).where(
        RevisionGuide.doc["items"].contains([{"hardware_id": hardware_id}])
    )


async def _used_by_others(db: AsyncSession, hardware_id: int, user_id: int) -> bool:
    """A guide of someone else's model, or last written by someone else, uses it."""
    stmt = (
        _guides_with(hardware_id)
        .join(Revision, Revision.id == RevisionGuide.revision_id)
        .join(Model, Model.id == Revision.model_id)
        .where(
            Model.created_by_user_id.is_distinct_from(user_id)
            | RevisionGuide.updated_by_user_id.is_distinct_from(user_id)
        )
        .limit(1)
    )
    return await db.scalar(stmt) is not None


async def update(
    db: AsyncSession,
    settings: Settings,
    viewer: tuple[int, bool],
    hardware_id: int,
    body: bytes | dict,
) -> HardwareOut:
    patch = parse_body(HardwarePatchIn, body)
    row = await _locked(db, hardware_id)
    _require_own(row, viewer)
    data = patch.model_dump(exclude_unset=True, exclude={"spec"})
    if patch.spec is not None:
        data |= build(patch.spec)
        other = await _by_key(db, data["key"])
        if other is not None and other.id != row.id:
            raise _taken()
        user_id, is_admin = viewer
        if data["key"] != row.key and not is_admin and await _used_by_others(db, row.id, user_id):
            raise OpError(
                status.HTTP_409_CONFLICT,
                "in_use",
                "someone else's guide uses this entry, so what it is cannot change; "
                "add the other part as its own entry",
            )
    elif "spec" in patch.model_fields_set:
        raise ValidationOpError("invalid", [(("spec",), "cannot be empty: leave it out")])
    for field, value in data.items():
        setattr(row, field, value)
    for field, value in _columns(row).items():
        setattr(row, field, value)
    if "spec" in data and row.cad_state == "ready" and row.cad_pose["by"] == "auto":
        await _fit_again(db, settings, row)
    row.updated_at = func.now()
    try:
        await db.flush()
    except IntegrityError:
        raise _taken() from None
    await db.commit()
    await _announce(settings, [hardware_id])
    return await get(db, hardware_id, viewer)


async def _fit_again(db: AsyncSession, settings: Settings, row: HardwareItem) -> None:
    """A new size may sit another way. The mesh is small."""
    blob_hash, fmt = row.cad_pose["blob"], layout.infer_blob_kind_format(row.cad_name)[1]
    shape = shape_dict(row)

    def work() -> dict:
        path = hardware_cad.mesh_path(settings, blob_hash)
        mesh = trimesh.load(path, force="mesh", process=False)
        return hardware_cad.fit(mesh, shape, fmt) | {"by": "auto", "faces": len(mesh.faces)}

    try:
        row.cad_pose = {**row.cad_pose, **await anyio.to_thread.run_sync(work)}
    except OSError:
        logger.warning("could not fit the CAD file of entry %s again", row.id, exc_info=True)


async def delete(
    db: AsyncSession, settings: Settings, viewer: tuple[int, bool], hardware_id: int
) -> None:
    deny_over_mcp()
    # The lock holds off guide writes (they share-lock what they name).
    row = await _locked(db, hardware_id)
    _require_own(row, viewer)
    used = await db.scalar(_guides_with(row.id).limit(1))
    if used is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "an assembly guide uses this entry")
    await db.delete(row)
    await db.commit()
    await _announce(settings, [hardware_id])

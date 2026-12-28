"""Assembly guides: validation, references into a version's files, its assembly
and the hardware catalogue, and warnings. Every function takes an ``Actor`` and
raises ``OpError``; the routes and MCP hold no rules."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from decimal import Decimal

from fastapi import status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import HardwareItem, Model, RevisionAssembly, RevisionGuide
from app.schemas.guides import GuideIn, GuideItemOut, GuideOut, GuidePartOut, GuideWarning
from app.services import assemblies, hardware, library, spool_csv
from app.services.assemblies import ValidationOpError, parse_body
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version, writable_version

MAX_STEPS = 300
MAX_WARNINGS = 200
_MAX_ERRORS = 20


def _steps(doc: dict) -> Iterator[tuple[int, int, dict, dict]]:
    for i, section in enumerate(doc["sections"]):
        for j, step in enumerate(section["steps"]):
            yield i, j, section, step


def _actions(doc: dict) -> Iterator[tuple[tuple, dict, dict, dict]]:
    for i, j, section, step in _steps(doc):
        for k, action in enumerate(step["actions"]):
            yield ("sections", i, "steps", j, "actions", k), section, step, action


def _named(action: dict) -> Iterator[tuple[str, int, dict]]:
    """``(adds|moves, index, entry)`` of every component an action names."""
    for kind in ("adds", "moves"):
        for n, entry in enumerate(action[kind]):
            yield kind, n, entry


def _exact(value: float) -> Decimal:
    """The number as written, so that sums carry no float noise."""
    return Decimal(repr(value))


def _plain(value: Decimal) -> str:
    """Unrounded, never in exponent form."""
    return format(value.normalize(), "f")


# -- document rules -------------------------------------------------------


def _check_document(doc: GuideIn, data: dict) -> None:
    errors: list[tuple[tuple, str]] = []
    for where in ("notes", "parts", "items", "tools", "sections"):
        errors += assemblies._duplicates(getattr(doc, where), "id", where)

    def unique(seen: set, value: str, loc: tuple) -> None:
        if value in seen:
            errors.append((loc, f"duplicate id {value!r}"))
        seen.add(value)

    ids = {"item": {i.id for i in doc.items}, "part": {p.id for p in doc.parts}}
    steps: set[str] = set()
    actions: set[str] = set()
    total = 0
    for i, j, _, step in _steps(data):
        total += 1
        loc = ("sections", i, "steps", j)
        unique(steps, step["id"], (*loc, "id"))
        for key, ref in (("hardware", "item"), ("parts", "part")):
            for n, use in enumerate(step[key]):
                if use[ref] not in ids[ref]:
                    errors.append(((*loc, key, n, ref), f"unknown {ref} {use[ref]!r}"))
    for loc, _, _, action in _actions(data):
        unique(actions, action["id"], (*loc, "id"))
    if total > MAX_STEPS:
        errors.append((("sections",), f"at most {MAX_STEPS} steps in all"))
    if errors:
        raise ValidationOpError("invalid", errors[:_MAX_ERRORS])


def _check_new_uses(
    data: dict,
    stored: dict,
    components: dict[str, dict],
    files: dict,
    catalogue: dict[int, HardwareItem],
) -> None:
    """Components, placements, photos and hardware not stored before must exist."""
    old_components, old_placements = set(), set()
    for *_, action in _actions(stored):
        for _, _, entry in _named(action):
            old_components.add(entry["component"])
            old_placements |= {(entry["component"], p) for p in entry["placements"] or []}
    old_photos = {p["path"] for *_, step in _steps(stored) for p in step["photos"]}
    old_hardware = {i["hardware_id"] for i in stored["items"]}

    errors: list[tuple[tuple, str]] = []
    for loc, _, _, action in _actions(data):
        for kind, n, entry in _named(action):
            cid = entry["component"]
            component = components.get(cid)
            if component is None and cid not in old_components:
                errors.append(((*loc, kind, n, "component"), f"no component {cid!r}"))
                continue
            count = len(component["placements"]) if component else 0
            for p in entry["placements"] or []:
                if p >= count and (cid, p) not in old_placements:
                    where = (*loc, kind, n, "placements")
                    errors.append((where, f"{cid!r} has no placement {p}"))
    for i, j, _, step in _steps(data):
        for n, photo in enumerate(step["photos"]):
            if photo["path"] not in files and photo["path"] not in old_photos:
                loc = ("sections", i, "steps", j, "photos", n, "path")
                errors.append((loc, f"no file {photo['path']!r} in this version"))
    for i, item in enumerate(data["items"]):
        hid = item["hardware_id"]
        if hid is not None and hid not in catalogue and hid not in old_hardware:
            errors.append((("items", i, "hardware_id"), f"no hardware {hid}"))
    if errors:
        raise ValidationOpError("unknown_ref", errors[:_MAX_ERRORS])


# -- read -----------------------------------------------------------------


async def _resolve(targets: assemblies.Targets, ref: dict, seen: dict | None) -> dict:
    out = await assemblies._resolve(targets, ref, seen)
    file = targets.files.get(ref["path"])
    # A guide may list a file the viewer cannot draw.
    if file and ref["part"] is None and file.blob.format not in library._GLB_FORMATS:
        same = seen is not None and seen["blob_hash"] == file.blob_hash
        out["status"] = "ok" if same else "changed"
    return out


async def _row(db: AsyncSession, revision_id: int) -> RevisionGuide | None:
    return await db.scalar(
        select(RevisionGuide)
        .where(RevisionGuide.revision_id == revision_id)
        .execution_options(populate_existing=True)
    )


async def _components(db: AsyncSession, revision_id: int) -> dict[str, dict]:
    """The version's assembly by component id; empty when it has none."""
    doc = await db.scalar(
        select(RevisionAssembly.doc).where(RevisionAssembly.revision_id == revision_id)
    )
    return {c["id"]: c for c in doc["components"]} if doc else {}


async def _catalogue(db: AsyncSession, data: dict, *, lock: bool) -> dict[int, HardwareItem]:
    ids = {i["hardware_id"] for i in data["items"] if i["hardware_id"] is not None}
    if not ids:
        return {}
    stmt = (
        select(HardwareItem)
        .where(HardwareItem.id.in_(ids))
        .order_by(HardwareItem.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update(read=True)
    return {row.id: row for row in await db.scalars(stmt)}


def _ref(ref: dict) -> tuple[str, str | None]:
    return ref["path"], ref["part"]


def _warnings(
    doc: dict, parts: list[GuidePartOut], components: dict[str, dict], files: dict
) -> list[GuideWarning]:
    out: list[GuideWarning] = []
    left_out = 0

    def warn(code: str, message: str, **where: str) -> None:
        nonlocal left_out
        if len(out) < MAX_WARNINGS:
            out.append(GuideWarning(code=code, message=message, where=where))
        else:
            left_out += 1

    has_steps = any(True for _ in _steps(doc))
    listed: dict[str, int] = {}
    used: dict[str, Decimal] = {}
    named: set[str] = set()
    for i, _, section, step in _steps(doc):
        where = {"section": doc["sections"][i]["id"], "step": step["id"]}
        for use in step["parts"]:
            listed[use["part"]] = listed.get(use["part"], 0) + use["quantity"]
        for use in step["hardware"]:
            used[use["item"]] = used.get(use["item"], 0) + _exact(use["quantity"])
        for photo in step["photos"]:
            if photo["path"] not in files:
                warn("photo_missing", f"photo {photo['path']!r} is not in this version", **where)
        for action in step["actions"]:
            reported: set[str] = set()
            for _, _, entry in _named(action):
                cid = entry["component"]
                named.add(cid)
                component = components.get(cid)
                count = len(component["placements"]) if component else 0
                if (
                    components
                    and cid not in reported
                    and (component is None or any(p >= count for p in entry["placements"] or []))
                ):
                    reported.add(cid)
                    warn(
                        "component_missing",
                        f"component {cid!r} or a placement of it is not in the assembly",
                        section=section["id"],
                        step=step["id"],
                        action=action["id"],
                    )

    used_refs = {_ref(components[c]["ref"]) for c in named if c in components}
    placed: dict[tuple, int] = {}
    for component in components.values():
        key = _ref(component["ref"])
        placed[key] = placed.get(key, 0) + len(component["placements"])
    wanted: dict[tuple, int] = {}
    for part in parts:
        key = (part.ref.path, part.ref.part)
        wanted[key] = wanted.get(key, 0) + part.quantity
    for part in parts:
        key = (part.ref.path, part.ref.part)
        if part.status in ("missing", "changed"):
            what = "is missing" if part.status == "missing" else "has changed"
            warn(f"file_{part.status}", f"the file of {part.name!r} {what}", part=part.id)
        if has_steps and part.id not in listed and key not in used_refs:
            warn("part_unused", f"no step uses {part.name!r}", part=part.id)
        total = wanted.pop(key, None)  # once per ref
        if total is not None and placed.get(key, total) != total:
            message = f"{part.name!r}: {total} listed, the assembly places {placed[key]}"
            warn("part_count", message, part=part.id)
    for item in doc["items"] if has_steps else []:
        total = used.get(item["id"])
        label = item["name"] or item.get("hardware_name") or item["id"]
        if total is None:
            warn("item_unused", f"no step uses {label!r}", item=item["id"])
        elif total != _exact(item["quantity"]):
            listed_n = _plain(_exact(item["quantity"]))
            message = f"{label!r}: {listed_n} listed, steps use {_plain(total)}"
            warn("item_count", message, item=item["id"])
    for cid, component in components.items() if has_steps else []:
        if cid not in named:
            warn("component_unused", f"no action adds or moves {component['name']!r} ({cid})")
    if left_out:
        more = f"{left_out + 1} more warnings are not shown"
        out[-1] = GuideWarning(code="more", message=more, where={})
    return out


async def _out(
    db: AsyncSession,
    actor: Actor,
    model: Model,
    targets: assemblies.Targets,
    row: RevisionGuide,
) -> GuideOut:
    doc = row.doc
    parts = []
    for p in doc["parts"]:
        found = await _resolve(targets, p["ref"], p.get("seen"))
        parts.append(
            GuidePartOut(
                **{k: v for k, v in p.items() if k != "seen"},
                status=found["status"],
                file_id=found.get("file_id"),
            )
        )
    catalogue = await _catalogue(db, doc, lock=False)
    items = []
    for item in doc["items"]:
        entry = catalogue.get(item["hardware_id"])
        data = {k: v for k, v in item.items() if k != "hardware_name"}
        data["name"] = item["name"] or (entry.name if entry else item.get("hardware_name"))
        items.append(GuideItemOut(**data, hardware=hardware.out(entry) if entry else None))
    components = await _components(db, row.revision_id)
    return GuideOut(
        version=row.version,
        revision_id=row.revision_id,
        notes=doc["notes"],
        parts=parts,
        items=items,
        tools=doc["tools"],
        sections=doc["sections"],
        warnings=_warnings(doc, parts, components, targets.files),
        can_edit=actor.can_write
        and actor.can_edit(model)
        and model.current_revision_id == row.revision_id,
    )


def is_empty(out: GuideOut) -> bool:
    """An empty document means "no guide"."""
    return not (out.notes or out.parts or out.items or out.tools or out.sections)


def no_guide(version_id: int, headers: dict | None = None) -> OpError:
    return OpError(
        status.HTTP_404_NOT_FOUND,
        "no_guide",
        f"version {version_id} has no assembly guide",
        headers,
    )


async def get_guide(
    db: AsyncSession, settings: Settings, actor: Actor, version_id: int
) -> GuideOut:
    """404 ``no_guide`` when none was ever written. An emptied one is returned
    (``is_empty``), so that its version can be updated."""
    model, revision = await readable_version(db, actor, version_id)
    row = await _row(db, revision.id)
    if row is None:
        raise no_guide(version_id)
    targets = await assemblies.version_targets(db, revision.id)
    return await _out(db, actor, model, targets, row)


# -- write ----------------------------------------------------------------


_EMPTY = {"parts": [], "items": [], "sections": []}


async def put_guide(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    body: bytes | dict,
    expected_version: int,
) -> GuideOut:
    """Create (``expected_version`` 0) or replace the current version's guide."""
    doc = parse_body(GuideIn, body)
    data = doc.model_dump(mode="json", exclude={"accept_changed"})
    _check_document(doc, data)
    if actor.revalidate is not None:
        await actor.revalidate(db)
    model, revision = await writable_version(db, actor, version_id)
    row = await _row(db, revision.id)
    assemblies.check_version(row.version if row else None, expected_version)
    targets = await assemblies.version_targets(db, revision.id)
    stored = row.doc if row else _EMPTY

    by_ref: dict[tuple, dict] = {}
    by_id: dict[tuple, dict] = {}
    for p in stored["parts"]:
        by_ref.setdefault(_ref(p["ref"]), p)
        by_id[(p["id"], *_ref(p["ref"]))] = p
    await assemblies.check_new_refs(
        targets,
        [
            (("parts", i, "ref"), p.ref.path, p.ref.part)
            for i, p in enumerate(doc.parts)
            if (p.ref.path, p.ref.part) not in by_ref
        ],
    )
    # The old entries too: their names may be what was read back.
    both = {"items": [*data["items"], *stored["items"]]}
    catalogue = await _catalogue(db, both, lock=True)
    components = await _components(db, revision.id)
    _check_new_uses(data, stored, components, targets.files, catalogue)

    for part in data["parts"]:
        ref = part["ref"]
        old = by_id.get((part["id"], *_ref(ref))) or by_ref.get(_ref(ref))
        if old is None:
            seen = await assemblies._snapshot(targets, ref)
        else:
            seen = old.get("seen")
            if doc.accept_changed and (await _resolve(targets, ref, seen))["status"] == "changed":
                seen = await assemblies._snapshot(targets, ref)
        part["seen"] = seen
    names = {i["hardware_id"]: i.get("hardware_name") for i in stored["items"]}
    before = {i["id"]: i for i in stored["items"]}
    for item in data["items"]:
        entry = catalogue.get(item["hardware_id"])
        old_name = names.get(item["hardware_id"])
        item["hardware_name"] = entry.name if entry else old_name
        # A name read back unchanged is not a custom name.
        shown = {item["hardware_name"], old_name}
        if was := before.get(item["id"]):
            old_entry = catalogue.get(was["hardware_id"])
            shown |= {was.get("hardware_name"), old_entry.name if old_entry else None}
        if item["hardware_id"] is not None and item["name"] in shown:
            item["name"] = None

    if row is None:
        row = RevisionGuide(revision_id=revision.id, version=1, doc=data)
        db.add(row)
    else:
        row.doc = data
        row.version += 1
        row.updated_at = func.now()
    row.updated_by_user_id = actor.user_id
    await db.flush()
    out = await _out(db, actor, model, targets, row)
    await db.commit()
    return out


# -- export ---------------------------------------------------------------


_CSV = (
    "type",
    "name",
    "quantity",
    "unit",
    "details",
    "material",
    "color",
    "file",
    "part",
    "brand",
    "part_number",
    "unit_cost",
    "line_cost",
    "url",
    "notes",
)


async def parts_csv(
    db: AsyncSession, settings: Settings, actor: Actor, version_id: int
) -> tuple[str, bytes]:
    """``(file name, content)``: everything needed, one table. Cells that a
    spreadsheet would run as a formula are quoted."""
    guide = await get_guide(db, settings, actor, version_id)
    if is_empty(guide):
        raise no_guide(version_id)
    rows = [
        {
            "type": "printed",
            "name": p.name,
            "quantity": p.quantity,
            "material": p.material,
            "color": p.color,
            "file": p.ref.path,
            "part": p.ref.part,
            "notes": p.print_notes,
        }
        for p in guide.parts
    ]
    for i in guide.items:
        cost = i.unit_cost
        rows.append(
            {
                "type": "bought",
                "name": i.name,
                "quantity": _plain(_exact(i.quantity)),
                "unit": i.unit,
                "details": i.details,
                "brand": i.hardware.brand if i.hardware else None,
                "part_number": i.hardware.part_number if i.hardware else None,
                "unit_cost": None if cost is None else _plain(_exact(cost)),
                "line_cost": None if cost is None else _plain(_exact(cost) * _exact(i.quantity)),
                "url": i.url,
                "notes": i.notes,
            }
        )
    rows += [{"type": "tool", "name": t.name, "notes": t.used_for} for t in guide.tools]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(_CSV)
    for r in rows:
        w.writerow([spool_csv._sanitize(v) if isinstance(v := r.get(c), str) else v for c in _CSV])
    model, _ = await readable_version(db, actor, version_id)
    return f"{model.name}-parts.csv", ("\ufeff" + buf.getvalue()).encode("utf-8", "replace")

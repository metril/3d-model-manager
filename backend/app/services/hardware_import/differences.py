"""The differences a person ticked: taken where they still may be, with what
they replaced written down, so that undo can put it back."""

from __future__ import annotations

import logging
from pathlib import PurePosixPath

import trimesh
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import HardwareFile, HardwareItem, HardwarePackFile, HardwareSource
from app.pipeline import hardware_cad as cad
from app.services import hardware, hardware_search, layout
from app.services.hardware_import import compare

logger = logging.getLogger(__name__)

_IDENTITY = ("category", "spec", "key", "name", "standard", "pack_kind")
_CAD = ("cad_file_id", "cad_name", "cad_by_user_id", "cad_state", "cad_pose", "cad_error")
_MODELS = {"item": HardwareItem, "source": HardwareSource, "credit": HardwareFile}


def take(session, settings, who, pack, found, row, item, source, spooled, made) -> None:
    """Only what the preview showed as different, and only if it still is."""
    candidate, planned = row.data["candidate"], row.data["plan"]
    now = compare.plan(found, who, candidate)
    taken: list[str] = []
    blocked = dict(planned["blocked"])
    undo = made.setdefault("taken", [])
    wanted = candidate["source"] or {}

    def change(what: str, holder, values: dict) -> None:
        before = {k: [getattr(holder, k), v] for k, v in values.items()}
        for k, v in values.items():
            setattr(holder, k, v)
        undo.append([what, holder.id, before])

    for name, (have, _) in planned["differences"].items():
        current = now["differences"].get(name)
        if current is None:
            continue  # as the pack has it by now
        if why := now["blocked"].get(name):
            blocked[name] = why
            continue
        if current[0] != have:
            blocked[name] = "changed since the preview"
            continue
        if name == "part":
            old = item.key
            change("item", item, {k: candidate[k] for k in _IDENTITY})
            found.by_key.pop(old, None)
            found.by_key[item.key] = item
            session.flush()
            for holder in (item, *item.sources):
                _fit_again(settings, item, holder)
        elif name.startswith("file "):
            if not _replace(session, settings, who, pack, item, source, name[5:], candidate,
                            spooled, made):  # fmt: skip
                blocked[name] = "the file could not be read"
                continue
        elif name == "standard":
            change("item", item, {"standard": candidate["standard"]})
            session.flush()
            for holder in (item, *item.sources):
                _fit_again(settings, item, holder)
        elif name == "notes":
            change("item", item, {"notes": candidate["notes"]})
        else:
            field = "notes" if name == "maker_notes" else name
            values = {field: wanted[field]}
            if field in ("brand", "part_number"):
                brand = wanted["brand"] if field == "brand" else source.brand
                number = wanted["part_number"] if field == "part_number" else source.part_number
                values["maker_key"] = hardware.maker_key(brand, number)
            change("source", source, values)
        taken.append(name)
    session.flush()
    row.data = {**row.data, "taken": [*row.data.get("taken", ()), *taken], "blocked": blocked}


def _fit_again(settings: Settings, item: HardwareItem, holder) -> None:
    """A new size may sit another way (as ``hardware.update`` does)."""
    if holder.cad_state != "ready" or holder.cad_pose["by"] != "auto":
        return
    blob, fmt = holder.cad_pose["blob"], layout.infer_blob_kind_format(holder.cad_name)[1]
    try:
        mesh = trimesh.load(cad.mesh_path(settings, blob), force="mesh", process=False)
        fit = cad.fit(mesh, hardware.shape_dict(item), fmt, hardware.known_sizes(item))
        holder.cad_pose = {**holder.cad_pose, **fit, "by": "auto", "faces": len(mesh.faces)}
    except OSError:
        logger.warning("could not fit the CAD file of entry %s again", item.id, exc_info=True)


def _replace(session, settings, who, pack, item, source, name, candidate, spooled, made) -> bool:
    """The pack's file in place of the one of that name, as an upload replaces
    it; the old one stays beside it under another name."""
    from app.services.hardware_import.run import _keep_blob

    f = next((f for f in candidate["files"] if f["name"] == name), None)
    if f is None or f.get("hash") not in spooled:
        return False
    holder = compare.holder_of(f, item, source, item.cad_file_id is not None)
    source_id = None if holder is item else holder.id
    old = session.scalar(
        select(HardwareFile).where(
            HardwareFile.hardware_id == item.id,
            HardwareFile.source_id.is_not_distinct_from(source_id),
            HardwareFile.name == name,
        )
    )
    if old is None:
        return False
    _keep_blob(session, settings, f, spooled[f["hash"]])
    path = PurePosixPath(name)
    spare = HardwareFile(
        hardware_id=item.id,
        source_id=source_id,
        name=str(path.with_name(f"{path.stem} (before {old.id}-{old.blob_hash[:6]}){path.suffix}")),
        blob_hash=old.blob_hash,
        size=old.size,
        kind=old.kind,
        source_url=old.source_url,
        license=old.license,
        added_by_user_id=old.added_by_user_id,
    )
    session.add(spare)
    credit = session.get(HardwarePackFile, old.id)
    was = None
    if credit is not None:
        was = [credit.pack, credit.licenses, credit.pose, credit.import_id]
        session.flush()
        kept_by = dict(zip(("pack", "licenses", "pose", "import_id"), was, strict=True))
        session.add(HardwarePackFile(file_id=spare.id, **kept_by))
    drawn = {k: getattr(holder, k) for k in _CAD}
    old.blob_hash, old.size, old.added_by_user_id = f["hash"], f["size"], who.user_id
    old.kind, old.cad_error = f["kind"], None
    old.source_url, old.license = f.get("source_url"), f.get("license")
    if credit is None:
        credit = HardwarePackFile(file_id=old.id)
        session.add(credit)
    credit.pack, credit.licenses, credit.pose = pack, f["licenses"], f["pose"]
    credit.import_id = session.info.get("hardware_import")
    if f["draw"] and holder.cad_file_id == old.id:
        old.cad_state = "pending"  # the old mesh is drawn meanwhile
        if holder.cad_state != "ready":
            holder.cad_state, holder.cad_pose, holder.cad_error = "pending", None, None
        made["convert"].append((item.id, old.id, f["hash"]))
    session.flush()
    kind = "item" if holder is item else "source"
    left = _said(old, credit)
    before = [spare.id, f["hash"], was, kind, holder.id, drawn, left]
    made["taken"].append(["file", old.id, before])
    return True


def untake(session: Session, taken: list, data: dict) -> dict[str, str]:
    """Puts back what ``take`` replaced, unless it has been changed or relied on
    since. Returns why something stays."""
    kept: dict[str, str] = {}
    for what, holder_id, before in reversed(taken):
        if what == "file":
            if why := _put_back(session, holder_id, *before):
                kept[f"file {session.get(HardwareFile, holder_id).name}"] = why
            continue
        holder = session.get(_MODELS[what], holder_id, with_for_update=True, populate_existing=True)
        if holder is None:
            continue
        if any(getattr(holder, k) != after for k, (_, after) in before.items()):
            kept["part" if "key" in before else next(iter(before))] = "changed since: kept"
            continue
        if "key" in before:
            why = _stays(session, holder, before)
            if why:
                kept["part"] = why
                continue
        for k, (was, _) in before.items():
            setattr(holder, k, was)
        if "key" in before or "standard" in before:
            columns = hardware_search.columns(
                holder.category,
                holder.spec,
                holder.name,
                holder.standard,
                [t for s in holder.sources for t in (s.brand, s.part_number)],
            )
            for k, v in columns.items():
                setattr(holder, k, v)
        session.flush()
    return kept


def _stays(session, item: HardwareItem, before: dict) -> str | None:
    creator = item.created_by_user_id
    if creator is not None and compare.is_used(session, item.id, creator):
        return "someone else's stock or guide uses this entry: kept"
    key = before["key"][0]
    other = select(HardwareItem.id).where(HardwareItem.key == key, HardwareItem.id != item.id)
    if session.scalar(other) is not None:
        return "another entry is that part now: kept"
    return None


def _said(file: HardwareFile, credit: HardwarePackFile | None) -> list:
    """What is said of a file, to see whether someone has said otherwise since."""
    packed = None if credit is None else [credit.pack, credit.licenses, credit.pose]
    return [file.source_url, file.license, packed]


def _put_back(
    session, file_id, spare_id, new_hash, credit_was, kind, holder_id, drawn, left=None
) -> str | None:
    file = session.get(HardwareFile, file_id, with_for_update=True)
    spare = session.get(HardwareFile, spare_id)
    if file is None or spare is None or file.blob_hash != new_hash:
        return None  # replaced or removed since
    credit = session.get(HardwarePackFile, file_id)
    if left is not None:
        now = _said(file, credit)
        if credit is None:  # a lost credit row is made again
            now[2] = left[2]
        if now != left:
            return "changed since: kept"
    holder = session.get(_MODELS[kind], holder_id, with_for_update=True, populate_existing=True)
    file.blob_hash, file.size, file.kind = spare.blob_hash, spare.size, spare.kind
    file.added_by_user_id, file.cad_state = spare.added_by_user_id, None
    file.source_url, file.license = spare.source_url, spare.license
    session.delete(spare)
    if credit is not None and credit_was is None:
        session.delete(credit)
    elif credit_was is not None:
        if credit is None:
            credit = HardwarePackFile(file_id=file_id)
            session.add(credit)
        credit.pack, credit.licenses, credit.pose = credit_was[:3]
        if len(credit_was) > 3:  # an import applied before this was noted has three
            credit.import_id = credit_was[3]
    if holder is not None and holder.cad_file_id == file_id:
        for k, v in drawn.items():
            setattr(holder, k, v)
    session.flush()

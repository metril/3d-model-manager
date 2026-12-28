"""What applying a row would do, against what the catalogue holds now. Shared by
the preview and the apply, so they cannot differ in what they mean."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import BigInteger, String, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from app.models import (
    HardwareFile,
    HardwareItem,
    HardwarePackEntry,
    HardwarePackFile,
    HardwareSource,
)
from app.services import hardware, hardware_shapes


@dataclass
class Who:
    user_id: int
    is_admin: bool

    def may_edit(self, holder) -> bool:
        return hardware.may_edit(holder, self.user_id, self.is_admin)


def any_of(column, values, kind=BigInteger):
    return column == func.any(literal(list(values), ARRAY(kind)))


@dataclass
class Found:
    """What a batch of candidates may match."""

    by_key: dict[str, HardwareItem]
    by_address: dict[tuple[str, str], tuple[HardwareItem, int | None]]
    files: dict[int, list[HardwareFile]]
    # entries someone else's stock or guides rely on: what they are stays
    used: set[int] = field(default_factory=set)
    packed: set[int] = field(default_factory=set)  # files a pack brought: under its licence


def is_used(session: Session, hardware_id: int, user_id: int) -> bool:
    stmts = hardware.used_by_others(hardware_id, user_id)
    return any(session.scalar(s) is not None for s in stmts)


def lookup(
    session: Session, pack: str, candidates: list[dict], user_id: int, lock: bool = False
) -> Found:
    addresses = {a for c in candidates if (a := address(c))}
    linked = []
    if addresses:
        stmt = select(HardwarePackEntry).where(
            HardwarePackEntry.pack == pack,
            any_of(HardwarePackEntry.row_key, {k for _, k in addresses}, String),
        )
        linked = [e for e in session.scalars(stmt) if (e.resource, e.row_key) in addresses]
    stmt = select(HardwareItem).where(
        any_of(HardwareItem.key, {c["key"] for c in candidates}, String)
        | any_of(HardwareItem.id, {e.hardware_id for e in linked})
    )
    if lock:
        stmt = stmt.order_by(HardwareItem.id).with_for_update(key_share=True)
    rows = list(session.scalars(stmt.execution_options(populate_existing=True)))
    ids = {r.id: r for r in rows}
    files: dict[int, list[HardwareFile]] = {}
    stmt = select(HardwareFile).where(any_of(HardwareFile.hardware_id, ids))
    for f in session.scalars(stmt):
        files.setdefault(f.hardware_id, []).append(f)
    found = Found(
        by_key={r.key: r for r in rows},
        by_address={
            (e.resource, e.row_key): (ids[e.hardware_id], e.source_id)
            for e in linked
            if e.hardware_id in ids
        },
        files=files,
    )
    stored = [f.id for same in files.values() for f in same]
    stmt = select(HardwarePackFile.file_id).where(any_of(HardwarePackFile.file_id, stored))
    found.packed = set(session.scalars(stmt))
    # asked only where a row says the entry is another size now
    corrected = set()
    for c in candidates:
        item, _ = found.by_address.get(address(c) or ("", ""), (None, None))
        if item is not None and item.key != c["key"]:
            corrected.add(item.id)
    found.used = {i for i in corrected if is_used(session, i, user_id)}
    return found


def address(candidate: dict) -> tuple[str, str] | None:
    if candidate.get("row_key") is None:
        return None
    return candidate["resource"], candidate["row_key"]


def target(found: Found, candidate: dict) -> tuple[HardwareItem | None, HardwareSource | None]:
    """The entry and maker the row is: by its address in the pack, else by sameness."""
    wanted = candidate.get("source")
    item, source_id = found.by_address.get(address(candidate) or ("", ""), (None, None))
    if item is None:
        item = found.by_key.get(candidate["key"])
    if item is None or not wanted:
        return item, None
    key = hardware.maker_key(wanted["brand"], wanted["part_number"])
    # a maker added in this batch has no id yet: no address names it
    source = next((s for s in item.sources if source_id and s.id == source_id), None)
    return item, source or next((s for s in item.sources if s.maker_key == key), None)


def holder_of(file: dict, item, source, has_drawn: bool):
    """Whose a file becomes. The entry's is drawn for every maker without one; a
    second maker's drawing of a part goes to that maker."""
    if file["of"] == "maker" or (file["draw"] and has_drawn and source is not None):
        return source
    return item


NOT_YOURS = "added by someone else"
SAID = {"source_url": "source", "license": "licence"}


def held(stored: list, f: dict, item, source, has_drawn: bool):
    """The stored file with these bytes: of whom it would go to, if one is."""
    holder = holder_of(f, item, source, has_drawn)
    source_id = None if holder is item or holder is None else holder.id
    same = [s for s in stored if s.blob_hash == f["hash"]]
    return next((s for s in same if s.source_id == source_id), same[0])


def owner(file: HardwareFile, item: HardwareItem):
    return next((s for s in item.sources if s.id == file.source_id), item)


def unsaid(file: HardwareFile, f: dict, packed: bool) -> dict:
    """What the pack says of these bytes and the stored file does not."""
    out = {}
    if f.get("source_url") and not file.source_url:
        out["source_url"] = f["source_url"]
    if f.get("license") and not (file.license or packed):
        out["license"] = f["license"]
    return out


def same_standard(one: str | None, other: str | None) -> bool:
    """However they are written."""

    def read(text: str | None):
        return set(hardware_shapes.standards(text)) or " ".join((text or "").lower().split())

    return read(one) == read(other)


def plan(found: Found, who: Who, candidate: dict) -> dict:
    """``source``: adds the maker; ``fill``: empty fields it fills; ``files``:
    names it adds; ``differences``: ``{field: [have, pack]}``, taken only when the
    person ticks them; ``blocked``: ``{field: why}`` of those that cannot be."""
    item, source = target(found, candidate)
    wanted = candidate.get("source")
    files = [f for f in candidate["files"] if not f.get("problem")]
    out: dict = {"source": False, "fill": [], "files": [], "differences": {}, "blocked": {}}
    if item is None:
        out["files"] = [f["name"] for f in files]
        out["source"] = wanted is not None
        return out

    def differs(name: str, have, new, why: str | None) -> None:
        out["differences"][name] = [have, new]
        if why:
            out["blocked"][name] = why

    def compare(name: str, have, new, holder, why: str | None = None) -> None:
        if new in (None, ""):
            return
        if have in (None, "") and who.may_edit(holder) and not why:
            out["fill"].append(name)
        elif have != new:
            differs(name, have, new, why if who.may_edit(holder) else NOT_YOURS)

    if item.key != candidate["key"]:
        why = None
        if not who.may_edit(item):
            why = NOT_YOURS
        elif item.id in found.used:
            why = "someone else's stock or guide uses this entry"
        elif found.by_key.get(candidate["key"]) not in (None, item):
            why = "another entry is already that part"
        differs("part", item.name, candidate["name"], why)
    elif (said := candidate.get("stated_standard")) and not same_standard(item.standard, said):
        # offered, never filled: it changes the sizes the head is drawn with
        why = None if who.may_edit(item) else NOT_YOURS
        differs("standard", item.standard, said, why)
    compare("notes", item.notes, candidate["notes"], item)
    out["source"] = wanted is not None and source is None
    if source is not None and wanted:
        key = hardware.maker_key(wanted["brand"], wanted["part_number"])
        clash = None
        if any(s is not source and s.maker_key == key for s in item.sources):
            clash = "another maker of this part has that brand and number"
        if key != source.maker_key:
            compare("brand", source.brand, wanted["brand"], source, clash)
        compare("part_number", source.part_number, wanted["part_number"], source, clash)
        for name in ("hole_mm", "url", "notes"):
            label = "maker_notes" if name == "notes" else name
            compare(label, getattr(source, name), wanted[name], source)
    stored = found.files.get(item.id, [])
    hashes = {f.blob_hash for f in stored}
    has_drawn = item.cad_file_id is not None
    for f in files:
        if f["hash"] in hashes:
            have = held(stored, f, item, source, has_drawn)
            if not (empty := unsaid(have, f, have.id in found.packed)):
                continue
            if who.may_edit(owner(have, item)):
                out["fill"] += [f"{SAID[k]} of {have.name}" for k in empty]
            else:
                out.setdefault("notes", []).append(
                    f"{have.name}: source and licence not filled in, {NOT_YOURS}"
                )
            continue
        holder = holder_of(f, item, source, has_drawn)
        if holder is None:
            if f["of"] != "maker" or wanted:  # the maker's, who is new
                out["files"].append(f["name"])
            continue
        source_id = None if holder is item else holder.id
        have = [s for s in stored if s.source_id == source_id and s.name == f["name"]]
        if have or not who.may_edit(holder):
            why = None if who.may_edit(holder) else NOT_YOURS
            differs(f"file {f['name']}", "kept" if have else None, "another", why)
        else:
            out["files"].append(f["name"])
    return out

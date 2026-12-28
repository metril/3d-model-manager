"""What applying a row would do, against what the catalogue holds now. Shared by
the preview and the apply, so they cannot differ in what they mean."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import BigInteger, String, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session

from app.models import HardwareFile, HardwareItem, HardwarePackEntry, HardwareSource
from app.services import hardware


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


def lookup(session: Session, pack: str, candidates: list[dict], lock: bool = False) -> Found:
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
    return Found(
        by_key={r.key: r for r in rows},
        by_address={
            (e.resource, e.row_key): (ids[e.hardware_id], e.source_id)
            for e in linked
            if e.hardware_id in ids
        },
        files=files,
    )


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
    source = next((s for s in item.sources if s.id == source_id), None)
    return item, source or next((s for s in item.sources if s.maker_key == key), None)


def holder_of(file: dict, item, source, has_drawn: bool):
    """Whose a file becomes. The entry's is drawn for every maker without one; a
    second maker's drawing of a part goes to that maker."""
    if file["of"] == "maker" or (file["draw"] and has_drawn and source is not None):
        return source
    return item


def plan(found: Found, who: Who, candidate: dict) -> dict:
    """``source``: adds the maker; ``fill``: empty fields it fills; ``files``:
    names it adds; ``differences``: ``{field: [have, pack]}``, never applied."""
    item, source = target(found, candidate)
    wanted = candidate.get("source")
    files = [f for f in candidate["files"] if not f.get("problem")]
    out: dict = {"source": False, "fill": [], "files": [], "differences": {}}
    if item is None:
        out["files"] = [f["name"] for f in files]
        out["source"] = wanted is not None
        return out

    def compare(name: str, have, new, holder) -> None:
        if new in (None, ""):
            return
        if have in (None, "") and who.may_edit(holder):
            out["fill"].append(name)
        elif have != new:
            out["differences"][name] = [have, new]

    if item.key != candidate["key"]:
        out["differences"]["part"] = [item.name, candidate["name"]]
    compare("notes", item.notes, candidate["notes"], item)
    out["source"] = wanted is not None and source is None
    if source is not None:
        for name in ("part_number", "hole_mm", "url", "notes"):
            label = "maker_notes" if name == "notes" else name
            compare(label, getattr(source, name), wanted[name], source)
    stored = found.files.get(item.id, [])
    hashes = {f.blob_hash for f in stored}
    has_drawn = item.cad_file_id is not None
    for f in files:
        if f["hash"] in hashes:
            continue
        holder = holder_of(f, item, source, has_drawn)
        if holder is None:
            if f["of"] != "maker" or wanted:  # the maker's, who is new
                out["files"].append(f["name"])
            continue
        source_id = None if holder is item else holder.id
        have = [s for s in stored if s.source_id == source_id and s.name == f["name"]]
        if have or not who.may_edit(holder):
            out["differences"][f"file {f['name']}"] = ["kept" if have else None, "another"]
        else:
            out["files"].append(f["name"])
    return out


def changes(planned: dict) -> bool:
    return any(planned[k] for k in ("source", "fill", "files", "differences"))

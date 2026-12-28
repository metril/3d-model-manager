"""The shared hardware catalogue: identity, names, search, and who may change
it. Callers hold no rules."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, get_args

import anyio
import trimesh
from fastapi import status
from sqlalchemy import (
    BigInteger,
    Float,
    String,
    and_,
    case,
    cast,
    column,
    func,
    literal,
    or_,
    select,
    true,
)
from sqlalchemy import (
    delete as sql_delete,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import (
    HardwareFile,
    HardwareItem,
    HardwarePack,
    HardwarePackEntry,
    HardwarePackFile,
    HardwareSource,
    HardwareStock,
    Model,
    ProjectItem,
    Revision,
    RevisionGuide,
    User,
)
from app.pipeline import hardware_cad
from app.schemas.hardware import (
    CadOut,
    CadPose,
    Category,
    HardwareAddOut,
    HardwareBatch,
    HardwareEntryIn,
    HardwareFileOut,
    HardwareGroup,
    HardwareGroupPage,
    HardwareKind,
    HardwareOut,
    HardwarePage,
    HardwarePatchIn,
    HardwareResult,
    HardwareSourceIn,
    HardwareSourceOut,
    HardwareSuggestion,
    PackRef,
    Shape,
    Spec,
    thread_form,
)
from app.schemas.hardware_import import DeleteItem, DeleteKept, DeleteOut
from app.services import (
    events,
    hardware_dimensions,
    hardware_search,
    hardware_shapes,
    hardware_typed,
    layout,
)
from app.services.assemblies import ValidationOpError, parse_body
from app.services.hardware_import import safety
from app.services.library import OpError
from app.services.mcp_guard import deny_over_mcp

_BATCH = 500  # rows of one insert
BATCH_LOCK = 0x4857504B  # one batch of an import, or one delete of many, at a time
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
    inch = hardware_search.is_inch(s.get("thread"))
    size = lambda *keys: " x ".join(hardware_search.length(s[k], inch) for k in keys)  # noqa: E731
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
            sizes = ("bore", "outside_diameter", "width")
            if all(s.get(k) for k in sizes):  # one number is made in several widths
                name = f"{name}, {size(*sizes)}"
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
            if s.get("drive") and s["head"] in ("countersunk", "pan"):
                return hardware_shapes.head_standard(s["head"], s["drive"])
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


NOT_MINE = "mine left out, so this is not only your stock: it needs the inventory scope."


def from_text(text: str) -> dict[str, Any]:
    """``build`` of a part given as its spec in JSON or as one says it."""
    if len(text) > 2000:
        raise OpError(422, "invalid", "spec is too long")
    if text.lstrip().startswith("{"):
        try:
            spec = json.loads(text)
        except (ValueError, RecursionError):
            raise OpError(422, "invalid", "spec is not JSON") from None
        return build_spec(spec)
    built, understood = _suggest(text)
    if not built:
        built = [one for one, _ in _maker_inserts(understood)]
    if len(built) != 1:
        read = f" (read: {json.dumps(understood)})" if understood else ""
        raise OpError(422, "invalid", f"not a certain size: say all of it, as 'm3x8 shcs'{read}")
    return built[0]


# -- search ---------------------------------------------------------------


def shape_of(row: HardwareItem) -> Shape | None:
    """How the row is drawn without a file: by its pack's recipe, else its spec."""
    if row.pack_kind and row.pack_kind.get("shape"):
        return Shape.model_validate(row.pack_kind["shape"])
    return hardware_shapes.shape(row.category, row.spec, row.standard)


def shape_dict(row: HardwareItem) -> dict | None:
    """The row's drawn form, as ``pipeline.hardware_mesh`` takes it."""
    shape = shape_of(row)
    return None if shape is None else shape.model_dump(mode="json")


def fit_hints(row: HardwareItem) -> dict:
    """What posing a file of this entry needs beside its drawn form."""
    return hardware_dimensions.fit_hints(row.category, row.spec, row.standard)


def _cad(
    row: HardwareItem, holder: Any, viewer: tuple[int, bool] | None, names: dict
) -> CadOut | None:
    """``holder``: the entry ``row``, or one of its sources."""
    if holder.cad_file_id is None:
        return None
    pose = holder.cad_pose
    mesh_url = length = None
    if holder.cad_state == "ready":
        length = hardware_cad.posed_length(pose)
        mesh_url = f"/api/hardware/{row.id}/cad/mesh?v={pose['blob'][:16]}"
        if holder is not row:
            mesh_url += f"&source_id={holder.id}"
    return CadOut(
        file_id=holder.cad_file_id,
        name=holder.cad_name,
        state=holder.cad_state,
        error=holder.cad_error,
        pose=pose and CadPose(**{k: pose[k] for k in ("unit", "rotation", "seat")}),
        pose_sure=bool(pose and pose["sure"]),
        size_differs=bool(pose and pose["size_differs"]),
        mesh_url=mesh_url,
        length=length,
        by=names.get(holder.cad_by_user_id),
        can_edit=viewer is not None and may_edit(holder, *viewer),
    )


def may_edit(holder: HardwareItem | HardwareSource, user_id: int, is_admin: bool) -> bool:
    """Who added the entry, or the maker, and admins."""
    return is_admin or holder.created_by_user_id == user_id


def drawn(row: HardwareItem, source_id: int | None) -> HardwareItem | HardwareSource:
    """Whose file is drawn where this maker is named: its own, else the entry's."""
    for s in row.sources if source_id is not None else ():
        if s.id == source_id and s.cad_state in ("ready", "pending"):
            return s
    return row


def out(
    row: HardwareItem,
    viewer: tuple[int, bool] | None = None,
    names: dict | None = None,
    files: list[HardwareFileOut] | None = None,
) -> HardwareOut:
    """``viewer``: ``(user id, is admin)``."""
    computed = (
        "shape",
        "cad",
        "files",
        "packs",
        "can_edit",
        "sources",
        "dimensions",
        "holes",
        "holes_note",
        "seat",
    )
    fields = [f for f in HardwareOut.model_fields if f not in computed]
    found = HardwareOut(**{f: getattr(row, f) for f in fields})
    found.shape = shape_of(row)
    found.cad = _cad(row, row, viewer, names or {})
    for source in row.sources:
        entry = source_out(source)
        entry.cad = _cad(row, source, viewer, names or {})
        found.sources.append(entry)
    drawn_ids = {row.cad_file_id, *(s.cad_file_id for s in row.sources)}
    found.files = [f.model_copy(update={"drawn": f.id in drawn_ids}) for f in files or []]
    found.dimensions = hardware_dimensions.dimensions(row.category, row.spec, row.standard)
    makers = [(maker(s), s.hole_mm) for s in row.sources if s.hole_mm is not None]
    found.holes = hardware_dimensions.holes(row.category, row.spec, makers, row.standard)
    found.holes_note = hardware_dimensions.unsourced(row.category, row.spec, found.holes)
    if found.shape is not None:
        found.seat = hardware_dimensions.seat(row.category, row.spec)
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
        select(HardwareFile, HardwarePackFile.licenses)
        .outerjoin(HardwarePackFile, HardwarePackFile.file_id == HardwareFile.id)
        .where(_in(HardwareFile.hardware_id, [r.id for r in rows]))
        .order_by(func.lower(HardwareFile.name), HardwareFile.id)
    )
    for f, licenses in await db.execute(stmt):
        entry = HardwareFileOut.model_validate(f, from_attributes=True)
        entry.licenses = safety.credits(licenses)
        files.setdefault(f.hardware_id, []).append(entry)
    holders = [*rows, *(s for r in rows for s in r.sources)]
    ids = {h.cad_by_user_id for h in holders if h.cad_by_user_id is not None}
    names = {}
    if ids:
        stmt = select(User.id, User.username).where(_in(User.id, ids))
        names = dict((await db.execute(stmt)).all())
    packs = await _packs(db, [r.id for r in rows])
    found = [out(r, viewer, names, files.get(r.id)) for r in rows]
    for one in found:
        one.packs = packs.get(one.id, [])
    return found


async def _packs(db: AsyncSession, ids: list[int]) -> dict[int, list[PackRef]]:
    stmt = (
        select(HardwarePackEntry, HardwarePack.descriptor)
        .outerjoin(HardwarePack, HardwarePack.name == HardwarePackEntry.pack)
        .where(_in(HardwarePackEntry.hardware_id, ids))
        .order_by(HardwarePackEntry.id)
    )
    out_: dict[int, list[PackRef]] = {}
    for row, meta in await db.execute(stmt):
        meta = meta or {}
        text = lambda k: meta.get(k) if isinstance(meta.get(k), str) else None  # noqa: B023,E731
        listed_ = lambda k: safety.credits(meta.get(k))  # noqa: B023,E731
        out_.setdefault(row.hardware_id, []).append(
            PackRef(
                name=row.pack,
                title=text("title"),
                version=row.version,
                source_id=row.source_id,
                licenses=row.licenses or listed_("licenses"),
                sources=row.sources or listed_("sources"),
                contributors=listed_("contributors"),
                homepage=text("homepage"),
                extra=row.extra or None,
            )
        )
    return out_


async def get(db: AsyncSession, hardware_id: int, viewer: tuple[int, bool] | None) -> HardwareOut:
    row = None
    if 0 < hardware_id < 2**63:
        row = await db.get(HardwareItem, hardware_id, populate_existing=True)
    if row is None:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such hardware")
    return (await listed(db, [row], viewer))[0]


def _columns(row: HardwareItem, sources: list[HardwareSource]) -> dict:
    """What search reads of an entry: written with it and with its makers."""
    makers = [t for s in sources for t in (s.brand, s.part_number)]
    return hardware_search.columns(row.category, row.spec, row.name, row.standard, makers)


def _in(column, values):
    """``column IN values`` of any number of them."""
    return column == func.any(literal(list(values), ARRAY(BigInteger)))


async def _locked_all(db: AsyncSession, ids: set[int]) -> list[HardwareItem]:
    """In id order, so that two changes cannot deadlock; their key stays shareable."""
    stmt = (
        select(HardwareItem)
        .where(_in(HardwareItem.id, ids))
        .order_by(HardwareItem.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return list(await db.scalars(stmt))


async def _reindex(db: AsyncSession, rows: list[HardwareItem]) -> None:
    """After their makers changed."""
    stmt = select(HardwareSource).where(_in(HardwareSource.hardware_id, [r.id for r in rows]))
    of: dict[int, list[HardwareSource]] = {}
    for s in await db.scalars(stmt.order_by(HardwareSource.id)):
        of.setdefault(s.hardware_id, []).append(s)
    for row in rows:
        for field, value in _columns(row, of.get(row.id, [])).items():
            setattr(row, field, value)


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


def _maker_inserts(understood: dict) -> list[tuple[dict, str]]:
    """``(built entry, note)`` of the listed inserts that fit a partly typed one."""
    if understood.get("category") != "insert" or understood.get("style") == "wood":
        return []
    found = hardware_dimensions.inserts(
        understood.get("thread", ""),
        understood.get("length"),
        understood.get("outside_diameter"),
    )
    out = []
    for length, od, makers in found:
        spec = {"category": "insert", "thread": understood["thread"], "length": length}
        note = f"A size {' and '.join(makers)} sell{'s' if len(makers) == 1 else ''}"
        out.append((build_spec(spec | {"outside_diameter": od}), note))
    return out


def suggestion(one: dict, note: str | None = None) -> HardwareSuggestion:
    """``one``: a built entry that the catalogue need not hold."""
    category, spec = one["category"], one["spec"]
    drawn = hardware_shapes.shape(category, spec, one["standard"])
    return HardwareSuggestion(
        spec=spec,
        name=one["name"],
        standard=one["standard"],
        shape=drawn,
        seat=hardware_dimensions.seat(category, spec) if drawn else None,
        note=note,
        dimensions=hardware_dimensions.dimensions(category, spec, one["standard"]),
        holes=(holes := hardware_dimensions.holes(category, spec, standard=one["standard"])),
        holes_note=hardware_dimensions.unsourced(category, spec, holes),
    )


async def suggestions(db: AsyncSession, q: str) -> tuple[list[HardwareSuggestion], dict]:
    """What the text names that no entry is, and what was understood of it."""
    found, understood = _in_tables(q)
    return await _unheld(db, found), {} if found else understood


async def _unheld(db: AsyncSession, found: list) -> list[HardwareSuggestion]:
    return [suggestion(one, note) for one, note in found if await _by_key(db, one["key"]) is None]


def _in_tables(q: str) -> tuple[list[tuple[dict, str | None]], dict]:
    """What the tables make of the text, in their order; an exact part has no note."""
    built, understood = _suggest(q)
    return [(one, None) for one in built] or _maker_inserts(understood), understood


async def of_size(db: AsyncSession, q: str) -> tuple[list, dict]:
    """Like ``suggestions``, but what the catalogue holds stands in its place as
    its entry, and the inserts people added of that thread follow."""
    found, understood = _in_tables(q)
    rows = [await _by_key(db, one["key"]) for one, _ in found]
    if understood.get("category") == "insert" and understood.get("style") != "wood":
        where = [HardwareItem.category == "insert"]
        spec = HardwareItem.spec
        if thread := understood.get("thread"):
            where.append(spec["thread"].astext == thread)
            for key in ("length", "outside_diameter"):
                if key in understood:
                    where.append(cast(spec[key].astext, Float) == understood[key])
            where.append(HardwareItem.id.not_in([r.id for r in rows if r is not None]))
            order = (HardwareItem.sort_key, HardwareItem.id)
            stmt = select(HardwareItem).where(*where).order_by(*order).limit(20)
            others = [r for r in await db.scalars(stmt) if r.spec.get("style") != "wood"]
        else:
            others = []
    else:
        others = []
    held = await listed(db, [r for r in rows if r is not None] + others, None)
    entries = iter(held)
    out = [
        suggestion(one, note) if row is None else next(entries)
        for (one, note), row in zip(found, rows, strict=True)
    ]
    out += list(entries)
    return out, {} if out else understood


_FILTERED = (
    "Nothing matches with these filters (mine: only what you have in stock); drop one. A "
    "standard part need not be in the catalogue: say its size in q, such as 'm3x8 shcs'."
)
_NOTHING = (
    "The catalogue has none. A standard part need not be in it: say its size in q, such as "
    "'m3x8 shcs', 'm3 nut', 'insert m3' or '608'."
)


@dataclass(frozen=True)
class Filters:
    """Narrowing by numbers; only entries that carry the value match."""

    thread: str | None = None
    head: str | None = None
    length_from: float | None = None
    length_to: float | None = None
    max_outside_diameter: float | None = None
    in_stock_of: int | None = None  # a user id
    cad_missing: bool = False  # no CAD file on the entry or a maker

    def where(self) -> list:
        spec = HardwareItem.spec
        length = cast(spec["length"].astext, Float)
        across = cast(
            func.coalesce(spec["outside_diameter"].astext, spec["diameter"].astext), Float
        )
        out = []
        if self.thread:
            out.append(spec["thread"].astext == thread_form(self.thread))
        if self.head:
            # an insert's usual style, heat-set, is left out of its spec
            usual = case((HardwareItem.category == "insert", "heat_set"))
            variant = func.coalesce(spec["head"].astext, spec["style"].astext, usual)
            out.append(variant == self.head.lower())
        if self.length_from is not None:
            out.append(length >= self.length_from)
        if self.length_to is not None:
            out.append(length <= self.length_to)
        if self.max_outside_diameter is not None:
            out.append(across <= self.max_outside_diameter)
        if self.in_stock_of is not None:
            mine = select(HardwareStock.hardware_id).where(
                HardwareStock.user_id == self.in_stock_of, HardwareStock.quantity > 0
            )
            out.append(HardwareItem.id.in_(mine))
        if self.cad_missing:
            cad = select(HardwareFile.id).where(
                HardwareFile.hardware_id == HardwareItem.id, HardwareFile.kind == "cad"
            )
            out.append(~cad.exists())
        return out


def _normal(value):
    """The one spelling custom kinds and labels are compared in. The database reads
    both sides of a comparison, so counts, lists and exports cannot disagree."""
    spaces = r"[\s\u00a0\u2007\u202f]+"
    return func.btrim(func.lower(func.regexp_replace(value, spaces, " ", "g")))


def _is_kind(kind: str):
    return _normal(HardwareItem.spec["kind"].astext) == _normal(literal(kind, String))


def matching(
    q: str | None, category: str | None, kind: str | None, filters: Filters
) -> tuple[list, list]:
    """``(where, order)`` of what a search matches. The list, the group counts and
    an export all narrow by this, so they cannot disagree."""
    query = hardware_search.words(q or "")
    words = [HardwareItem.search.like(hardware_search.like(w), escape="\\") for w in query]
    narrow = filters.where()
    if category:
        narrow.append(HardwareItem.category == category)
    if kind:
        narrow.append(_is_kind(kind))
    order = [HardwareItem.rank, HardwareItem.category, HardwareItem.sort_key, HardwareItem.id]
    if filters.length_to is not None:  # "the longest that fits"
        order.insert(0, cast(HardwareItem.spec["length"].astext, Float).desc())
    if pattern := hardware_search.exact(query):
        order.insert(0, HardwareItem.search.like(pattern, escape="\\").desc())
    # The entry that is the typed part comes first, whatever words it was said in.
    found, _ = _in_tables(q) if q else ([], {})
    if found and found[0][1] is None:
        held = HardwareItem.key == found[0][0]["key"]
        words = [or_(and_(*words), held)]
        order.insert(0, held.desc())
    return words + narrow, order


# -- groups ---------------------------------------------------------------

ONE_PAGE = 100  # parts: what a list asks for at once
_THREADED = ("screw", "nut", "washer", "insert", "standoff", "threaded_rod")


def _grouped() -> dict[str, Any]:
    """What makes a group, as columns: ``None`` is a part without it."""
    category = HardwareItem.category
    text = lambda name: HardwareItem.spec[name].astext  # noqa: E731
    return {
        "category": category,
        "kind": case((category == "custom", _normal(text("kind")))),
        "variant": case(
            (category == "screw", text("head")),
            (category.in_(("nut", "washer")), text("style")),
            (category == "insert", func.coalesce(text("style"), "heat_set")),
            (category == "standoff", text("ends")),
            (category == "magnet", text("shape")),
        ),
        "size": case(
            (category.in_(_THREADED), text("thread")),
            (category == "bearing", text("bore")),
            (category.in_(("pin", "rivet")), text("diameter")),
            (category.in_(("o_ring", "spacer")), text("inside_diameter")),
            (category == "spring", text("outside_diameter")),
            (category == "custom", _normal(text("label"))),
        ),
    }


def in_groups(category: str, kind: str | None, keys: list[str]):
    """The parts of these groups of one category, and of one kind of a custom one."""
    of = _grouped()
    identity = func.concat(of["variant"], "|", of["size"])
    where = [HardwareItem.category == category]
    where.append(identity == func.any(literal(list(keys), ARRAY(String))))
    if category == "custom":
        where.append(_is_kind(kind) if kind else HardwareItem.spec["kind"].astext.is_(None))
    return and_(*where)


def _inches(thread: str) -> float | None:
    """The diameter of an inch thread; None where the text does not give one."""
    if not hardware_search.is_inch(thread):
        return None
    if gauge := re.match(r"#(\d+)", thread):
        return 0.06 + 0.013 * int(gauge[1])
    parts = re.match(r"(?:(\d+)-(?=\d+/))?(\d+)(?:/(\d+))?", thread)
    if parts is None:
        return None
    whole, top, bottom = parts.groups()
    if bottom is not None and not int(bottom):  # "2/0 AWG" is a wire gauge
        return None
    return int(whole or 0) + int(top) / int(bottom or 1)


def _size_key(size: str | None, thread: bool = True) -> tuple:
    """M2, M2.5, M3, M10; inch threads by diameter; none last. Takes any text."""
    if size is None:
        return (2,)
    inches = _inches(size) if thread else None
    if inches is None:
        return (0, 0.0, hardware_search.natural(size))
    return (1, inches, hardware_search.natural(size))


def _group_order(group: HardwareGroup) -> tuple:
    return (
        get_args(Category).index(group.category),
        (group.kind or "").lower(),
        group.variant is None,
        group.variant or "",
        _size_key(group.size, group.category in _THREADED),
        group.kind_key or "",
        group.key,  # a last, unique word: pages neither repeat nor skip
    )


def _check(q: str | None, category: str | None, kind: str | None, filters: Filters) -> None:
    texts = (q, category, kind)
    if any("\x00" in v or len(v) > 200 for v in texts if v is not None):
        raise OpError(422, "invalid", "q, category and kind must be plain text of at most 200")
    if filters.head is not None and len(filters.head) > 40:
        raise OpError(422, "invalid", "head must be plain text of at most 40")
    if "\x00" in (filters.thread or "") + (filters.head or ""):
        raise OpError(422, "invalid", "thread and head must be plain text")


async def groups(
    db: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    kind: str | None = None,
    filters: Filters = Filters(),
    page_size: int = 100,
    cursor: str | None = None,
) -> HardwareGroupPage:
    """How many parts of each kind and size the same search and filters match."""
    _check(q, category, kind, filters)
    if not 1 <= page_size <= 200:
        raise OpError(422, "invalid", "page_size must be 1-200")
    if cursor is not None and not (cursor.isdecimal() and len(cursor) <= 9):
        raise OpError(422, "invalid", "cursor: a next_cursor")
    start = int(cursor or 0)
    where, _ = matching(q, category, kind, filters)
    spec = HardwareItem.spec
    columns = [column.label(name) for name, column in _grouped().items()]
    columns.append(HardwareItem.id.label("id"))
    columns += [spec["kind"].astext.label("spelled"), spec["label"].astext.label("label")]
    rows = select(*columns).where(*where).subquery()
    by = [rows.c[name] for name in _grouped()]
    stmt = select(
        *by,
        func.mode().within_group(rows.c.spelled),
        func.mode().within_group(rows.c.label),
        func.count(),
    ).group_by(*by)
    found = [
        HardwareGroup(
            category=of,
            kind=spelled if same is not None else None,
            kind_key=same,
            key=f"{variant or ''}|{size or ''}",
            variant=variant,
            size=label if of == "custom" else size,
            count=count,
        )
        for of, same, variant, size, spelled, label, count in await db.execute(stmt)
    ]
    found.sort(key=_group_order)
    page = HardwareGroupPage(
        groups=found[start : start + page_size], total=sum(g.count for g in found)
    )
    if page.total <= ONE_PAGE:  # one page of parts can then be split by group
        stmt = select(*by, func.array_agg(rows.c.id)).group_by(*by)
        ids = {(c, k, f"{v or ''}|{s or ''}"): i for c, k, v, s, i in await db.execute(stmt)}
        for group in page.groups:
            group.ids = ids.get((group.category, group.kind_key, group.key))
    if start + page_size < len(found):
        page.next_cursor = str(start + page_size)
    if start == 0:
        anywhere, _ = matching(q, category, kind, replace(filters, thread=None))
        thread = spec["thread"].astext
        held = await db.scalars(select(thread).where(*anywhere, thread.is_not(None)).distinct())
        page.threads = sorted(held, key=_size_key)
        page.kinds = await kinds(db, matching(q, None, None, filters)[0])
        page.suggested, page.understood = await _offered(db, q, page.total, category, filters)
    return page


async def _offered(
    db: AsyncSession, q: str | None, total: int, category: str | None, filters: Filters
) -> tuple[list[HardwareSuggestion], dict | None]:
    """``suggested`` and ``understood`` of a first page."""
    if filters.cad_missing:  # only entries lack a file: nothing is suggested beside them
        return [], None
    if q and filters.in_stock_of is None:
        found, understood = _in_tables(q)
        return await _unheld(db, found), None if found else understood or None
    if not (q or total or filters.in_stock_of) and category == "insert" and filters.thread:
        return (await suggestions(db, f"insert {filters.thread}"))[0], None
    return [], None


async def _page(
    db: AsyncSession,
    q: str | None,
    category: str | None,
    kind: str | None,
    filters: Filters,
    start: int,
    page_size: int,
    viewer: tuple[int, bool] | None,
    group: str | None = None,
    sort: str | None = None,
    after: int = 0,
) -> HardwarePage:
    where, order = matching(q, category, kind, filters)
    if group is not None:
        where.append(in_groups(category, kind, [group]))
    if sort == "length":
        length = cast(HardwareItem.spec["length"].astext, Float)
        order = [length, HardwareItem.sort_key, HardwareItem.id]
    total = await db.scalar(select(func.count()).select_from(HardwareItem).where(*where))
    stmt = select(HardwareItem).where(*where).order_by(*order).offset(start).limit(page_size)
    if filters.cad_missing:
        # Files arrive between two pages, so the next one starts after an id, not at a count.
        stmt = select(HardwareItem).where(*where, HardwareItem.id > after)
        stmt = stmt.order_by(HardwareItem.id).offset(start).limit(page_size + 1)
    rows = list(await db.scalars(stmt))
    more = len(rows) > page_size
    rows = rows[:page_size]
    page = HardwarePage(
        items=await listed(db, rows, viewer),
        total=total,
        print_allowance=hardware_dimensions.PRINT_ALLOWANCE,
    )
    if filters.cad_missing:
        if more:
            page.next_cursor = str(rows[-1].id)
    elif start + len(rows) < total:
        page.next_cursor = str(start + len(rows))
    if start == 0 and group is None:
        page.suggested, page.understood = await _offered(db, q, total, category, filters)
    if not total and not page.suggested:
        narrowed = filters.where() or category or kind
        page.hint = _FILTERED if narrowed else _NOTHING
    return page


async def search_many(
    db: AsyncSession,
    queries: list[str | None],
    *,
    category: str | None = None,
    kind: str | None = None,
    filters: Filters = Filters(),
    page: int = 1,
    page_size: int = 100,
    cursor: str | None = None,
    viewer: tuple[int, bool] | None = None,
    group: str | None = None,
    sort: str | None = None,
) -> list[HardwarePage]:
    """One page per query; ``cursor`` (with one query) is an earlier ``next_cursor``."""
    if not (1 <= page <= 1_000_000 and 1 <= page_size <= 200):
        raise OpError(422, "invalid", "page must be 1-1000000 and page_size 1-200")
    if not 1 <= len(queries) <= 20:
        raise OpError(422, "invalid", "q takes 1 to 20 searches")
    for q in queries:
        _check(q, category, kind, filters)
    if group is not None and not (category and "|" in group and len(group) <= 200):
        raise OpError(422, "invalid", "group: a group's key, with its category")
    if group is not None and "\x00" in group:
        raise OpError(422, "invalid", "group must be plain text")
    start = (page - 1) * page_size
    after = 0
    if cursor is not None:
        longest = 18 if filters.cad_missing else 9
        if len(queries) != 1 or not (cursor.isdecimal() and len(cursor) <= longest):
            raise OpError(422, "invalid", "cursor: a next_cursor, with its one q")
        start = int(cursor)
        if filters.cad_missing:
            start, after = 0, start
    return [
        await _page(db, q, category, kind, filters, start, page_size, viewer, group, sort, after)
        for q in queries
    ]


async def search(
    db: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    kind: str | None = None,
    filters: Filters = Filters(),
    page: int = 1,
    page_size: int = 100,
    cursor: str | None = None,
    viewer: tuple[int, bool] | None = None,
    group: str | None = None,
    sort: str | None = None,
) -> HardwarePage:
    pages = await search_many(
        db,
        [q],
        category=category,
        kind=kind,
        filters=filters,
        page=page,
        page_size=page_size,
        cursor=cursor,
        viewer=viewer,
        group=group,
        sort=sort,
    )
    return pages[0]


def maker_key(brand: str | None, part_number: str | None) -> str:
    """What makes two makers' entries one: case and extra spaces do not count."""
    return "|".join(" ".join((v or "").split()).lower() for v in (brand, part_number))


def maker(source: Any) -> str:
    """How a source is called; empty for none."""
    if source is None:
        return ""
    return " ".join(t for t in (source.brand, source.part_number) if t)


async def ensure_sources(
    db: AsyncSession, user_id: int, wanted: list[tuple[int, dict]]
) -> dict[tuple[int, str], int]:
    """``(entry id, maker_key) -> source id`` of ``(entry id, fields)``, making
    what is missing. The caller commits."""
    if not wanted:
        return {}
    rows: dict[tuple[int, str], dict] = {}
    for hardware_id, fields in wanted:
        key = maker_key(fields.get("brand"), fields.get("part_number"))
        row = {c: fields.get(c) for c in ("part_number", "hole_mm", "url", "notes")}
        row |= {"hardware_id": hardware_id, "maker_key": key, "created_by_user_id": user_id}
        rows.setdefault((hardware_id, key), row | {"brand": fields.get("brand") or ""})
    entries = await _locked_all(db, {h for h, _ in rows})
    ordered = [rows[k] for k in sorted(rows)]
    for i in range(0, len(ordered), _BATCH):
        stmt = insert(HardwareSource).values(ordered[i : i + _BATCH])
        await db.execute(stmt.on_conflict_do_nothing(index_elements=["hardware_id", "maker_key"]))
    found = await db.execute(
        select(HardwareSource.hardware_id, HardwareSource.maker_key, HardwareSource.id).where(
            _in(HardwareSource.hardware_id, {h for h, _ in rows})
        )
    )
    made = {(h, k): i for h, k, i in found if (h, k) in rows}
    await _reindex(db, entries)
    return made


def short(item: HardwareOut) -> dict[str, Any]:
    """What tells an entry apart; the name already carries the spec."""
    out = {k: v for k in ("id", "name", "notes") if (v := getattr(item, k)) is not None}
    keys = ("id", "brand", "part_number", "hole_mm")
    if item.sources:
        out["sources"] = [
            {k: v for k in keys if (v := getattr(s, k)) not in (None, "")}
            | ({"cad": s.cad.state} if s.cad else {})
            for s in item.sources
        ]
    if len(out.get("notes", "")) > 300:
        out["notes"] = out["notes"][:300] + "..."
    if item.cad:
        out["cad"] = item.cad.state
    if item.files:
        out["files"] = [f.model_dump(exclude_none=True) for f in item.files]
    if item.packs:
        keys = {"name", "version", "licenses", "source_id"}
        out["packs"] = [p.model_dump(include=keys, exclude_none=True) for p in item.packs]
    if item.cad and item.cad.state == "ready":
        out["pose_sure"] = item.cad.pose_sure
    return out


# -- write ----------------------------------------------------------------


async def _announce(settings: Settings, ids: list[int]) -> None:
    """After the commit: open pages reread what shows these entries."""
    await events.publish_event(settings.redis_url, {"type": "hardware.updated", "ids": ids})


async def kinds(db: AsyncSession, where: list | None = None) -> list[HardwareKind]:
    """What the catalogue holds: each built-in kind, and each free one as most
    often written (case and spaces aside), with how many entries; with ``where``,
    how many of them match it, none too."""
    spelled = HardwareItem.spec["kind"].astext
    count = func.count()
    if where is not None:
        count = count.filter(and_(true(), *where))
    stmt = select(HardwareItem.category, func.mode().within_group(spelled), count).group_by(
        HardwareItem.category, _normal(spelled)
    )
    found = [
        HardwareKind(category=category, kind=kind, count=count)
        for category, kind, count in await db.execute(stmt)
    ]
    return sorted(found, key=lambda k: (k.category, (k.kind or "").lower()))


async def _by_key(db: AsyncSession, key: str) -> HardwareItem | None:
    return await db.scalar(select(HardwareItem).where(HardwareItem.key == key))


async def entry_by_key(db: AsyncSession, key: str) -> HardwareOut | None:
    row = await _by_key(db, key)
    return None if row is None else (await listed(db, [row], None))[0]


async def add(
    db: AsyncSession,
    settings: Settings,
    user_id: int,
    body: bytes | dict,
    *,
    added_by_ai: bool = False,
    commit: bool = True,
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
            "notes": entry.notes,
            **hardware_search.columns(
                built["category"], built["spec"], built["name"], built["standard"]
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
    wanted_keys = HardwareItem.key == func.any(literal(list(keys), ARRAY(String)))
    ids = dict(
        (await db.execute(select(HardwareItem.key, HardwareItem.id).where(wanted_keys))).all()
    )
    makers = []
    for index, (built, entry) in good.items():
        fields = entry.model_dump(include={"brand", "part_number", "hole_mm"})
        if index not in results and any(v not in (None, "") for v in fields.values()):
            makers.append((ids[built["key"]], fields))
    before = set()
    if makers:
        stmt = select(HardwareSource.id).where(
            _in(HardwareSource.hardware_id, {i for i, _ in makers})
        )
        before = set(await db.scalars(stmt))
    made = await ensure_sources(db, user_id, makers)
    if commit:
        await db.commit()
    stmt = select(HardwareItem).where(wanted_keys)
    rows = {r.key: r for r in await db.scalars(stmt.execution_options(populate_existing=True))}
    for index, (built, _) in good.items():
        if index in results:
            continue
        key = built["key"]
        state = "added" if key in added and claim.get(key) == index else "exists"
        results[index] = HardwareResult(index=index, status=state, item=out(rows[key]))
    changed = {rows[key].id for key in added}
    changed |= {hardware_id for (hardware_id, _), i in made.items() if i not in before}
    if changed and commit:
        await _announce(settings, sorted(changed))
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


def used_by_others(hardware_id: int, user_id: int) -> tuple:
    """Two queries, a row from either: someone else has it in stock, or a guide of
    someone else's model or last written by someone else uses it."""
    theirs = select(HardwareStock.id).where(
        HardwareStock.hardware_id == hardware_id, HardwareStock.user_id != user_id
    )
    guides = (
        _guides_with(hardware_id)
        .join(Revision, Revision.id == RevisionGuide.revision_id)
        .join(Model, Model.id == Revision.model_id)
        .where(
            Model.created_by_user_id.is_distinct_from(user_id)
            | RevisionGuide.updated_by_user_id.is_distinct_from(user_id)
        )
    )
    return theirs.limit(1), guides.limit(1)


async def _used_by_others(db: AsyncSession, hardware_id: int, user_id: int) -> bool:
    for stmt in used_by_others(hardware_id, user_id):
        if await db.scalar(stmt) is not None:
            return True
    return False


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
    if patch.spec is not None and build(patch.spec)["spec"] != row.spec:
        # Sent back unchanged, an entry keeps the identity and name its pack gave it.
        data |= build(patch.spec) | {"pack_kind": None}
        other = await _by_key(db, data["key"])
        if other is not None and other.id != row.id:
            raise _taken()
        user_id, is_admin = viewer
        if data["key"] != row.key and not is_admin and await _used_by_others(db, row.id, user_id):
            raise OpError(
                status.HTTP_409_CONFLICT,
                "in_use",
                "someone else's guide or stock uses this entry, so what it is cannot change; "
                "add the other part as its own entry",
            )
    elif patch.spec is None and "spec" in patch.model_fields_set:
        raise ValidationOpError("invalid", [(("spec",), "cannot be empty: leave it out")])
    for field, value in data.items():
        setattr(row, field, value)
    for field, value in _columns(row, row.sources).items():
        setattr(row, field, value)
    again = []  # drawn files to convert anew
    if "spec" in data:
        for holder in (row, *row.sources):
            fitted = holder.cad_state == "ready" and holder.cad_pose["by"] == "auto"
            if fitted and (file := await _fit_again(db, settings, row, holder)):
                again.append((row.id, file.id, file.blob_hash))
    row.updated_at = func.now()
    try:
        await db.flush()
    except IntegrityError:
        raise _taken() from None
    await db.commit()
    if again:
        from app.services import hardware_cad as files  # imports this module

        for args in again:
            await files.queue(*args)
    await _announce(settings, [hardware_id])
    return await get(db, hardware_id, viewer)


async def _fit_again(
    db: AsyncSession, settings: Settings, row: HardwareItem, holder: HardwareItem | HardwareSource
) -> HardwareFile | None:
    """A new size may sit another way. The mesh is small; one that is gone is
    made again from its file, which is returned to be queued."""
    blob_hash, fmt = holder.cad_pose["blob"], layout.infer_blob_kind_format(holder.cad_name)[1]
    shape = shape_dict(row)

    path = hardware_cad.mesh_path(settings, blob_hash)
    if not await anyio.to_thread.run_sync(path.is_file):
        from app.services import hardware_cad as files  # imports this module

        return await files.draw_again(db, holder)

    def work() -> dict:
        mesh = trimesh.load(path, force="mesh", process=False)
        return hardware_cad.fit(mesh, shape, fmt, fit_hints(row)) | {
            "by": "auto",
            "faces": len(mesh.faces),
        }

    try:
        holder.cad_pose = {**holder.cad_pose, **await anyio.to_thread.run_sync(work)}
    except (OSError, ValueError):  # unreadable: it sits as it did
        logger.warning("could not fit the CAD file of entry %s again", row.id, exc_info=True)
    return None


async def _kept(db: AsyncSession, rows: list, viewer: tuple[int, bool]) -> dict[int, str]:
    """Of these entries (locked, to delete them), those that stay, and why."""
    why = {row.id: "not_yours" for row in rows if not may_edit(row, *viewer)}
    own = [row.id for row in rows if row.id not in why]
    if not own:
        return why
    items = func.jsonb_array_elements(RevisionGuide.doc["items"])
    item = items.table_valued(column("value", JSONB)).lateral()
    used = cast(item.c.value["hardware_id"].astext, BigInteger)
    stmt = select(used).select_from(RevisionGuide).join(item, true()).where(_in(used, own))
    why |= dict.fromkeys(await db.scalars(stmt.distinct()), "in_guide")
    stmt = select(HardwareStock.hardware_id).where(_in(HardwareStock.hardware_id, own))
    for hardware_id in await db.scalars(stmt.distinct()):
        why.setdefault(hardware_id, "in_stock")
    return why


_PAGE = 100  # names of a preview at a time


async def delete_many(
    db: AsyncSession,
    settings: Settings,
    viewer: tuple[int, bool],
    where: list,
    *,
    preview: bool,
    digest: str | None = None,
    start: int = 0,
) -> DeleteOut:
    """Every entry ``where`` names that may go; the rest stay. ``preview`` changes
    nothing and lists them; a delete takes its ``digest`` and refuses (409) when
    what would go is no longer that. ``where`` empty is the whole catalogue: the
    caller refuses a choice that names nothing."""
    deny_over_mcp()
    if not preview and digest is None:
        raise OpError(422, "invalid", "digest: preview with count first and send its digest")
    stmt = select(
        HardwareItem.id, HardwareItem.created_by_user_id, HardwareItem.key, HardwareItem.name
    )
    stmt = stmt.where(*where).order_by(HardwareItem.id)
    if not preview:
        # An import's undo locks entries in its own order: wait for its batch first.
        await db.execute(select(func.pg_advisory_xact_lock(BATCH_LOCK)))
        stmt = stmt.with_for_update()  # as ``delete`` locks one, and in id order
    rows = (await db.execute(stmt)).all()
    kept = await _kept(db, rows, viewer)
    gone = [row.id for row in rows if row.id not in kept]
    # What each is, too: an entry edited since is not the one that was confirmed.
    shown = json.dumps([(row.id, row.key, row.name) for row in rows if row.id not in kept])
    seen = hashlib.sha256(shown.encode()).hexdigest()
    out = DeleteOut(deleted=len(gone), kept=DeleteKept(**Counter(kept.values())), digest=seen)
    if preview:
        listed = select(func.count(ProjectItem.hardware_id.distinct()))
        out.on_parts_lists = await db.scalar(listed.where(_in(ProjectItem.hardware_id, gone)))
        # What goes first, then what stays; each as the catalogue lists them.
        stmt = select(HardwareItem.id, HardwareItem.name)
        stmt = stmt.where(_in(HardwareItem.id, [row.id for row in rows])).order_by(
            _in(HardwareItem.id, kept),
            HardwareItem.rank,
            HardwareItem.category,
            HardwareItem.sort_key,
            HardwareItem.id,
        )
        found = await db.execute(stmt.offset(start).limit(_PAGE))
        out.items = [DeleteItem(id=i, name=name, why=kept.get(i)) for i, name in found]
        if start + _PAGE < len(rows):
            out.next = start + _PAGE
    elif digest != seen:
        raise OpError(status.HTTP_409_CONFLICT, "changed", "what would be deleted has changed")
    elif gone:
        await db.execute(sql_delete(HardwareItem).where(_in(HardwareItem.id, gone)))
        await db.commit()
        await _announce(settings, gone)
    return out


async def delete(
    db: AsyncSession, settings: Settings, viewer: tuple[int, bool], hardware_id: int
) -> None:
    deny_over_mcp()
    # The lock holds off guide writes (they share-lock what they name).
    row = await _locked(db, hardware_id)
    _require_own(row, viewer)
    match (await _kept(db, [row], viewer)).get(row.id):
        case "in_guide":
            raise OpError(status.HTTP_409_CONFLICT, "in_use", "an assembly guide uses this entry")
        case "in_stock":
            raise OpError(status.HTTP_409_CONFLICT, "in_use", "someone has this entry in stock")
    await db.delete(row)
    await db.commit()
    await _announce(settings, [hardware_id])


# -- makers ---------------------------------------------------------------


def source_out(row: HardwareSource) -> HardwareSourceOut:
    return HardwareSourceOut.model_validate(row, from_attributes=True)


def _same_maker() -> OpError:
    return OpError(status.HTTP_409_CONFLICT, "exists", "this maker is listed already")


def _named(brand: str | None, part_number: str | None) -> None:
    if not maker_key(brand, part_number).strip("|"):
        raise ValidationOpError("invalid", [(("brand",), "needs a brand or a part_number")])


async def add_source(
    db: AsyncSession, settings: Settings, user_id: int, hardware_id: int, body: bytes | dict
) -> HardwareSourceOut:
    fields = parse_body(HardwareSourceIn, body).model_dump()
    _named(fields["brand"], fields["part_number"])
    entry = await _locked(db, hardware_id)
    row = HardwareSource(
        **fields | {"brand": fields["brand"] or ""},
        hardware_id=hardware_id,
        maker_key=maker_key(fields["brand"], fields["part_number"]),
        created_by_user_id=user_id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        raise _same_maker() from None
    result = source_out(row)
    await _reindex(db, [entry])
    await db.commit()
    await _announce(settings, [hardware_id])
    return result


async def _own_source(
    db: AsyncSession, can_change: Callable[[int | None], bool], hardware_id: int, source_id: int
) -> HardwareSource:
    await _locked(db, hardware_id)
    row = None
    if 0 < source_id < 2**63:
        row = await db.get(HardwareSource, source_id, with_for_update=True, populate_existing=True)
    if row is None or row.hardware_id != hardware_id:
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", "no such maker of this entry")
    if not can_change(row.created_by_user_id):
        message = "only the person who added this maker or an admin can change it"
        raise OpError(status.HTTP_403_FORBIDDEN, "not_owner", message)
    return row


async def update_source(
    db: AsyncSession,
    settings: Settings,
    can_change: Callable[[int | None], bool],
    hardware_id: int,
    source_id: int,
    body: bytes | dict,
) -> HardwareSourceOut:
    patch = parse_body(HardwareSourceIn, body).model_dump(exclude_unset=True)
    row = await _own_source(db, can_change, hardware_id, source_id)
    if "brand" in patch:
        patch["brand"] = patch["brand"] or ""
    for field, value in patch.items():
        setattr(row, field, value)
    _named(row.brand, row.part_number)
    row.maker_key = maker_key(row.brand, row.part_number)
    try:
        await db.flush()
    except IntegrityError:
        raise _same_maker() from None
    result = source_out(row)
    await _reindex(db, [await _locked(db, hardware_id)])
    await db.commit()
    await _announce(settings, [hardware_id])
    return result


async def delete_source(
    db: AsyncSession,
    settings: Settings,
    can_change: Callable[[int | None], bool],
    hardware_id: int,
    source_id: int,
) -> None:
    deny_over_mcp()
    row = await _own_source(db, can_change, hardware_id, source_id)
    used = await db.scalar(
        select(RevisionGuide.id)
        .where(RevisionGuide.doc["items"].contains([{"source_id": row.id}]))
        .limit(1)
    )
    if used is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "an assembly guide names this maker")
    stocked = select(HardwareStock.id).where(HardwareStock.source_id == row.id).limit(1)
    if await db.scalar(stocked) is not None:
        raise OpError(status.HTTP_409_CONFLICT, "in_use", "someone has this maker's in stock")
    await db.delete(row)  # its files go with it
    await db.flush()
    await _reindex(db, [await _locked(db, hardware_id)])
    await db.commit()
    await _announce(settings, [hardware_id])


class ItemSpecs:
    """Turns the ``spec`` of a guide write's items into the ``hardware_id`` of
    its entry, adding what the catalogue lacks, in the write's own transaction:
    a write that fails adds nothing. ``announce`` once it is committed."""

    def __init__(
        self, settings: Settings, user_id: int, *, may_add: bool, added_by_ai: bool = False
    ) -> None:
        self.settings, self.user_id = settings, user_id
        self.may_add, self.added_by_ai = may_add, added_by_ai
        self.added: list[int] = []

    async def resolve(self, db: AsyncSession, items: list) -> None:
        """``items``: ``GuideItem`` models or their dumps, changed in place."""
        asked = [(item, spec) for item in items if (spec := _field(item, "spec")) is not None]
        if not asked:
            return
        if not self.may_add:
            message = "an item's spec adds to the catalogue: needs a key with the inventory scope"
            raise OpError(403, "missing_scope", message)
        entries = []
        for item, spec in asked:
            if _field(item, "hardware_id") is not None:
                raise OpError(422, "invalid", "an item takes hardware_id or spec, not both")
            entries.append({"spec": from_text(spec)["spec"] if isinstance(spec, str) else spec})
        done = await add(
            db,
            self.settings,
            self.user_id,
            {"items": entries},
            added_by_ai=self.added_by_ai,
            commit=False,
        )
        for (item, _), result in zip(asked, done.results, strict=True):
            if result.item is None:
                message = f"item {_field(item, 'id')!r}: spec: {result.error}"
                raise OpError(422, "invalid", message)
            if isinstance(item, dict):
                item["spec"], item["hardware_id"] = None, result.item.id
            else:
                item.spec, item.hardware_id = None, result.item.id
            if result.status == "added":
                self.added.append(result.item.id)

    async def announce(self) -> None:
        if self.added:
            await _announce(self.settings, sorted(self.added))


def _field(item, name: str):
    return item[name] if isinstance(item, dict) else getattr(item, name)

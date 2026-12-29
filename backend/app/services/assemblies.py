"""Assemblies: validation, references into a version's files, and status.

Every function takes an ``Actor``, does its own checks and raises ``OpError``
(``services.library_ops``); the session routes, the library routes and MCP
hold no rules.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

import anyio
from fastapi import status
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models import (
    Derivative,
    File,
    Revision,
    RevisionAssembly,
)
from app.models.enums import DerivativeKind, DerivativeStatus
from app.pipeline import glb_bounds
from app.schemas.assemblies import (
    MAX_BODY,
    MAX_GROUP_DEPTH,
    MAX_PLACEMENTS,
    AssemblyColorsIn,
    AssemblyIn,
    AssemblyOut,
    ComponentOut,
    FilePartsOut,
    PartOut,
)
from app.services import blob_parts, derivatives, layout, library
from app.services.library import OpError
from app.services.library_ops import Actor, readable_version, writable_version

_MAX_ERRORS = 20
# A read may add what else it depends on after a dot.
_IF_MATCH = re.compile(r'"v([1-9][0-9]{0,8})(?:\.[0-9a-f]{1,32})?"')
_DIRS = re.compile(r"/(?:[^'\"\n:]*/)+")


class ValidationOpError(OpError):
    """422 whose ``errors[].loc`` are JSON pointers into the request body."""

    def __init__(self, code: str, errors: list[tuple[tuple, str]]) -> None:
        self.errors = [{"loc": _pointer(loc), "msg": _safe(msg)} for loc, msg in errors]
        detail = "; ".join(f"{e['loc'] or '/'}: {e['msg']}" for e in self.errors)
        super().__init__(status.HTTP_422_UNPROCESSABLE_CONTENT, code, detail)


def _safe(value: str) -> str:
    """Client text that may be echoed: bounded and encodable."""
    return value[:200].encode("utf-8", "replace").decode()


def _pointer(loc: tuple) -> str:
    return "".join("/" + _safe(str(p)).replace("~", "~0").replace("/", "~1") for p in loc)


def parse_body[T: BaseModel](schema: type[T], body: bytes | dict, limit: int = MAX_BODY) -> T:
    """The request body, from raw JSON (REST) or a dict (MCP), size checked."""
    try:
        if isinstance(body, bytes):
            size = len(body)
            # A large body is decoded with a callback, which lets other
            # threads (the event loop) run in between.
            hook = (lambda o: o) if size > MAX_BODY else None
            data = json.loads(body, object_hook=hook) if size <= limit else None
        else:
            data = body
            size = len(json.dumps(body, ensure_ascii=False).encode("utf-8", "surrogatepass"))
    except (ValueError, TypeError, RecursionError):
        raise ValidationOpError("invalid", [((), "not valid JSON")]) from None
    if size > limit:
        message = f"the request is larger than {limit >> 20} MiB"
        raise ValidationOpError("invalid", [((), message)])
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_input=False, include_context=False)
        raise ValidationOpError(
            "invalid", [(e["loc"], e["msg"]) for e in errors[:_MAX_ERRORS]]
        ) from None


# -- preconditions --------------------------------------------------------


def expected_version(if_match: str | None, if_none_match: str | None) -> int:
    """``If-Match: "v<n>"`` gives n, ``If-None-Match: *`` gives 0."""
    if if_match is not None and if_none_match is not None:
        raise ValidationOpError("invalid", [((), "send If-Match or If-None-Match, not both")])
    if if_match is not None:
        if match := _IF_MATCH.fullmatch(if_match.strip()):
            return int(match[1])
        raise OpError(
            status.HTTP_412_PRECONDITION_FAILED, "version_mismatch", "If-Match does not match"
        )
    if if_none_match is not None and if_none_match.strip() == "*":
        return 0
    raise OpError(
        status.HTTP_428_PRECONDITION_REQUIRED,
        "precondition_required",
        "send If-Match to update or If-None-Match: * to create",
    )


def check_version(current: int | None, expected: int) -> None:
    if (current or 0) == expected:
        return
    detail = (
        "there is nothing to update; use If-None-Match: *"
        if current is None
        else f"the current version is {current}"
    )
    raise OpError(
        status.HTTP_412_PRECONDITION_FAILED,
        "version_mismatch",
        detail,
        None if current is None else {"ETag": f'"v{current}"'},
    )


# -- references -----------------------------------------------------------


@dataclass
class Targets:
    """The files of one version, and their parts, read once."""

    db: AsyncSession
    files: dict[str, File]
    _parts: dict[str, tuple[str, dict[str, blob_parts.Part]]] = field(default_factory=dict)

    async def parts(self, blob_hash: str) -> tuple[str, dict[str, blob_parts.Part]]:
        if blob_hash not in self._parts:
            info = await blob_parts.get_parts(self.db, blob_hash)
            self._parts[blob_hash] = info.status, {p.key: p for p in info.parts}
        return self._parts[blob_hash]


async def version_targets(db: AsyncSession, revision_id: int) -> Targets:
    """Read after any model lock, so that a concurrent rename is seen."""
    rows = await db.scalars(
        select(File)
        .where(File.revision_id == revision_id)
        .options(selectinload(File.blob))
        .execution_options(populate_existing=True)
    )
    return Targets(db, {f.rel_path: f for f in rows if not layout.is_snapshot_path(f.rel_path)})


async def check_new_refs(targets: Targets, refs: list[tuple[tuple, str, str | None]]) -> None:
    """``refs``: ``(location, path, part)`` not stored before. Each must exist
    (422 ``unknown_ref``) and its parts be ready (409 ``parts_pending``)."""
    errors: list[tuple[tuple, str]] = []
    pending: list[str] = []
    for loc, path, part in refs:
        file = targets.files.get(path)
        if file is None:
            errors.append(((*loc, "path"), f"no file {path!r} in this version"))
        elif part is None:
            continue
        elif not blob_parts.is_multi_part_format(file.blob.format):
            errors.append(((*loc, "part"), f"{path!r} has no parts; use part null"))
        else:
            state, parts = await targets.parts(file.blob_hash)
            if state == "pending":
                pending.append(path)
            elif part not in parts:
                why = f"no part {part!r} in {path!r}"
                errors.append(((*loc, "part"), why if state == "ok" else f"{why} (parts: {state})"))
    if errors:
        raise ValidationOpError("unknown_ref", errors[:_MAX_ERRORS])
    if pending:
        raise OpError(
            status.HTTP_409_CONFLICT,
            "parts_pending",
            f"parts of {_safe(pending[0])!r} are not ready; retry later",
            {"Retry-After": "10"},
        )


async def _resolve(targets: Targets, ref: dict, seen: dict | None) -> dict:
    file = targets.files.get(ref["path"])
    if file is None:
        return {"status": "missing"}
    out = {"file_id": file.id, "blob_hash": file.blob_hash, "format": file.blob.format.value}
    same_blob = seen is not None and seen["blob_hash"] == file.blob_hash
    if ref["part"] is None:
        if file.blob.format not in library._GLB_FORMATS:
            return {**out, "status": "missing"}
        return {**out, "status": "ok" if same_blob else "changed"}
    state, parts = await targets.parts(file.blob_hash)
    if state == "pending":
        return {**out, "status": "pending"}
    part = parts.get(ref["part"])
    if part is None:
        return {**out, "status": "missing"}
    same = same_blob or (seen is not None and seen["fingerprint"] == part.fingerprint)
    return {**out, "status": "ok" if same else "changed", "node": part.node, "bbox": part.bbox}


async def _snapshot(targets: Targets, ref: dict) -> dict:
    """What a reference pointed at when it was written. Never a blob
    reference for the sweep."""
    file = targets.files[ref["path"]]
    fingerprint = None
    if ref["part"] is not None:
        _, parts = await targets.parts(file.blob_hash)
        fingerprint = parts[ref["part"]].fingerprint
    return {"blob_hash": file.blob_hash, "fingerprint": fingerprint}


# -- document rules -------------------------------------------------------


def _duplicates(items: list, attr: str, where: str) -> list[tuple[tuple, str]]:
    seen: set[str] = set()
    errors = []
    for i, item in enumerate(items):
        value = getattr(item, attr)
        if value in seen:
            errors.append(((where, i, attr), f"duplicate {attr} {value!r}"))
        seen.add(value)
    return errors


def _check_groups(doc: AssemblyIn) -> list[tuple[tuple, str]]:
    parents = {g.id: g.parent for g in doc.groups}
    errors = []
    for i, group in enumerate(doc.groups):
        node, visited = group.id, set()
        while node is not None and node not in visited and node in parents:
            visited.add(node)
            node = parents[node]
        if group.parent is not None and group.parent not in parents:
            errors.append((("groups", i, "parent"), f"unknown group {group.parent!r}"))
        elif node is not None and node in visited:
            errors.append((("groups", i, "parent"), "groups must not form a cycle"))
        elif len(visited) > MAX_GROUP_DEPTH:
            errors.append((("groups", i, "parent"), f"groups nest at most {MAX_GROUP_DEPTH} deep"))
    return errors


def _check_document(doc: AssemblyIn) -> None:
    errors = [
        *_duplicates(doc.groups, "id", "groups"),
        *_duplicates(doc.components, "id", "components"),
        *_duplicates(doc.views, "id", "views"),
        *_duplicates(doc.views, "name", "views"),
        *_check_groups(doc),
    ]
    if not doc.components and (doc.groups or doc.views):
        errors.append((("components",), "at least one component is needed"))
    groups = {g.id for g in doc.groups}
    for i, component in enumerate(doc.components):
        if component.group is not None and component.group not in groups:
            errors.append((("components", i, "group"), f"unknown group {component.group!r}"))
    if sum(len(c.placements) for c in doc.components) > MAX_PLACEMENTS:
        errors.append((("components",), f"at most {MAX_PLACEMENTS} placements in all"))
    components = {c.id for c in doc.components}
    for i, view in enumerate(doc.views):
        moved: set[str] = set()
        for j, move in enumerate(view.moves):
            loc = ("views", i, "moves", j, "component")
            if move.component not in components:
                errors.append((loc, f"unknown component {move.component!r}"))
            elif move.component in moved:
                errors.append((loc, f"{move.component!r} already moves in this view"))
            moved.add(move.component)
    if errors:
        raise ValidationOpError("invalid", errors[:_MAX_ERRORS])


# -- read and write -------------------------------------------------------


async def _row(db: AsyncSession, revision_id: int) -> RevisionAssembly | None:
    return await db.scalar(
        select(RevisionAssembly)
        .where(RevisionAssembly.revision_id == revision_id)
        .execution_options(populate_existing=True)
    )


def is_empty(out: AssemblyOut) -> bool:
    """An empty document means "no assembly"."""
    return not out.components and not out.views


async def _whole_boxes(db: AsyncSession, settings: Settings, hashes: set[str]) -> dict:
    """The box of each converted whole file, by blob."""
    if not hashes:
        return {}
    ready = await db.scalars(
        select(Derivative.blob_hash).where(
            Derivative.blob_hash.in_(hashes),
            Derivative.kind == DerivativeKind.GLB,
            Derivative.status == DerivativeStatus.OK,
        )
    )
    paths = {h: derivatives.derivative_path(settings, h, DerivativeKind.GLB) for h in ready}
    return await anyio.to_thread.run_sync(
        lambda: {h: glb_bounds.print_space_bbox(path) for h, path in paths.items()}
    )


async def _out(targets: Targets, settings: Settings, row: RevisionAssembly) -> AssemblyOut:
    resolved = [
        (c, await _resolve(targets, c["ref"], c.get("seen"))) for c in row.doc["components"]
    ]
    boxes = await _whole_boxes(
        targets.db,
        settings,
        {r["blob_hash"] for c, r in resolved if c["ref"]["part"] is None and "blob_hash" in r},
    )
    components = [
        ComponentOut(
            **{k: v for k, v in c.items() if k != "seen"},
            **({"bbox": boxes.get(r.get("blob_hash"))} if c["ref"]["part"] is None else {}),
            **r,
        )
        for c, r in resolved
    ]
    return AssemblyOut(
        version=row.version,
        revision_id=row.revision_id,
        groups=row.doc["groups"],
        components=components,
        views=row.doc["views"],
    )


async def get_assembly(
    db: AsyncSession, settings: Settings, actor: Actor, version_id: int
) -> AssemblyOut:
    """404 ``no_assembly`` when none was ever written. An emptied one is
    returned (``is_empty``), so that its version can be updated."""
    _, revision = await readable_version(db, actor, version_id)
    row = await _row(db, revision.id)
    if row is None:
        raise OpError(
            status.HTTP_404_NOT_FOUND, "no_assembly", f"version {version_id} has no assembly"
        )
    return await _out(await version_targets(db, revision.id), settings, row)


def layout_hash(components: list[dict]) -> str:
    """Changes when a part is added, taken out or moved; names and views do not."""
    layout = sorted(
        (c["id"], c["ref"]["path"], c["ref"]["part"] or "", c["placements"]) for c in components
    )
    return hashlib.sha256(json.dumps(layout, sort_keys=True).encode()).hexdigest()


async def put_assembly(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    body: bytes | dict,
    expected_version: int,
) -> AssemblyOut:
    """Create (``expected_version`` 0) or replace the current version's
    assembly. 412 on a stale version."""
    doc = parse_body(AssemblyIn, body)
    _check_document(doc)
    if actor.revalidate is not None:
        await actor.revalidate(db)
    _, revision = await writable_version(db, actor, version_id)
    row = await _row(db, revision.id)
    check_version(row.version if row else None, expected_version)
    targets = await version_targets(db, revision.id)

    stored = row.doc["components"] if row else []
    by_ref: dict[tuple, dict] = {}
    by_id: dict[tuple, dict] = {}
    for c in stored:
        key = (c["ref"]["path"], c["ref"]["part"])
        by_ref.setdefault(key, c)
        by_id[(c["id"], *key)] = c
    await check_new_refs(
        targets,
        [
            (("components", i, "ref"), c.ref.path, c.ref.part)
            for i, c in enumerate(doc.components)
            if (c.ref.path, c.ref.part) not in by_ref
        ],
    )

    data = doc.model_dump(mode="json", exclude={"accept_changed"})
    for component in data["components"]:
        ref = component["ref"]
        key = (ref["path"], ref["part"])
        old = by_id.get((component["id"], *key)) or by_ref.get(key)
        if old is None:
            seen = await _snapshot(targets, ref)
        else:
            seen = old.get("seen")
            if doc.accept_changed and (await _resolve(targets, ref, seen))["status"] == "changed":
                seen = await _snapshot(targets, ref)
        component["seen"] = seen

    if row is None:
        row = RevisionAssembly(revision_id=revision.id, version=1, doc=data)
        db.add(row)
    else:
        row.doc = data
        row.version += 1
        row.updated_at = func.now()
    row.updated_by_user_id = actor.user_id
    row.layout_hash = layout_hash(data["components"])
    await db.flush()
    out = await _out(targets, settings, row)
    await db.commit()
    return out


async def set_colors(
    db: AsyncSession,
    settings: Settings,
    actor: Actor,
    version_id: int,
    body: bytes | dict,
) -> AssemblyOut:
    """Set the colours of some components of the current version's assembly; the
    rest stays. Merged under the model lock, which ``put_assembly`` takes too."""
    colors = parse_body(AssemblyColorsIn, body).colors
    if actor.revalidate is not None:
        await actor.revalidate(db)
    _, revision = await writable_version(db, actor, version_id)
    row = await _row(db, revision.id)
    if row is None:
        raise OpError(
            status.HTTP_404_NOT_FOUND, "no_assembly", f"version {version_id} has no assembly"
        )
    known = {c["id"] for c in row.doc["components"]}
    if unknown := [i for i in colors if i not in known]:
        raise ValidationOpError(
            "unknown_component",
            [(("colors", i), f"unknown component {i!r}") for i in unknown[:_MAX_ERRORS]],
        )
    components = [
        {**c, "color": colors[c["id"]]} if c["id"] in colors else c for c in row.doc["components"]
    ]
    row.doc = {**row.doc, "components": components}
    row.version += 1
    row.updated_at = func.now()
    row.updated_by_user_id = actor.user_id
    await db.flush()
    out = await _out(await version_targets(db, revision.id), settings, row)
    await db.commit()
    return out


# -- parts ----------------------------------------------------------------


async def live_file(db: AsyncSession, actor: Actor, file_id: int) -> tuple[File, Revision]:
    """A file of a live model, or 404."""
    file = await library.get_live_file(db, file_id) if 0 < file_id < 2**63 else None
    if file is None or layout.is_snapshot_path(file.rel_path):
        raise OpError(status.HTTP_404_NOT_FOUND, "not_found", f"file {file_id} not found")
    _, revision = await readable_version(db, actor, file.revision_id)
    return file, revision


async def get_file_parts(
    db: AsyncSession, settings: Settings, actor: Actor, file_id: int
) -> FilePartsOut:
    file, _ = await live_file(db, actor, file_id)
    info = await blob_parts.get_parts(db, file.blob_hash)
    # Tool errors name server paths: keep only the file names.
    error = _DIRS.sub("", info.error)[:300] if info.error else None
    return FilePartsOut(
        status=info.status,
        error=error,
        parts=[PartOut(**p.model_dump(exclude={"node", "fingerprint"})) for p in info.parts],
    )

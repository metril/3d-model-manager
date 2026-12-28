"""``get_hardware``: what a designer needs of each part asked for, with the
requests that fetch its CAD."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.mcp_tools import guide_answers
from app.services import hardware, hardware_dimensions, transfer_tickets
from app.services.key_auth import KeyAuth
from app.services.library import OpError

_PLACEHOLDER = "Bearer <your key>"


class Links:
    """Download requests: with a key the person's own header serves them all,
    a signed-in connection gets a ticket for each."""

    def __init__(self, settings: Settings, auth: KeyAuth, origin: str) -> None:
        self.settings, self.auth = settings, auth
        self.base = f"{origin}/api/ext/v2/library/hardware"

    def request(self, path: str, target: list) -> dict[str, str]:
        out = {"url": f"{self.base}/{path}"}
        if self.auth.kind != "key":
            ticket = transfer_tickets.mint(self.settings, self.auth.key.id, target)
            out["authorization"] = f"Bearer {ticket}"
        return out

    def cad(self, part: int | str) -> dict[str, dict]:
        out = {}
        for fmt in ("step", "stl"):
            path = f"{part}/shape.{fmt}"
            if isinstance(part, str):
                path = f"shape.{fmt}?spec={quote(part, safe='')}"
            out[fmt] = self.request(path, transfer_tickets.hardware_shape_target(part, fmt))
        return out

    def file(self, hardware_id: int, file_id: int) -> dict[str, str]:
        target = transfer_tickets.hardware_download_target(hardware_id, file_id)
        return self.request(f"{hardware_id}/files/{file_id}", target)


def _sizes(values: dict) -> dict:
    return {name: size.model_dump(mode="json") for name, size in values.items()}


def _part(found: Any, asked: Any, links: Links) -> dict:
    """``found``: a ``HardwareOut`` or a ``HardwareSuggestion``."""
    entry_id = getattr(found, "id", None)
    category, spec = found.spec.get("category") or found.category, found.spec
    out: dict[str, Any] = {"asked": asked}
    if entry_id is None:
        out["in_catalogue"] = False
    else:
        out["id"] = entry_id
    out |= {"name": found.name, "spec": spec}
    if found.standard:
        out["standard"] = found.standard
    if note := getattr(found, "note", None):
        out["note"] = note
    out["dimensions"] = _sizes(found.dimensions)
    out["holes"] = _sizes(found.holes)
    if found.holes_note:
        out["holes_note"] = found.holes_note
    if found.shape is not None:
        part = entry_id
        if part is None:
            part = json.dumps(spec, ensure_ascii=False, separators=(",", ":"))
        out["seat"] = found.seat
        out["cad"] = links.cad(part)
        if proportion := hardware_dimensions.estimated(category, spec):
            out["cad"]["estimated"] = f"{proportion}: drawn by proportion, not a standard"
    if files := getattr(found, "files", None):
        out["files"] = [
            {"id": f.id, "name": f.name, "kind": f.kind, "size": f.size}
            | ({"drawn": True} if f.drawn else {})
            | links.file(entry_id, f.id)
            for f in files
        ]
    if sources := getattr(found, "sources", None):
        out["makers"] = [
            {"source_id": s.id, "maker": hardware.maker(s)}
            | ({} if s.hole_mm is None else {"hole_mm": s.hole_mm})
            for s in sources
        ]
    return out


async def _find(db: AsyncSession, asked: int | str | dict) -> list[Any] | dict:
    """The entry or the typed parts asked for, else why not."""
    try:
        if isinstance(asked, int):
            return [await hardware.get(db, asked, None)]
        if isinstance(asked, str) and not asked.lstrip().startswith("{"):
            found, understood = await hardware.suggestions(db, asked)
            if found:
                return found
            page = await hardware.search(db, q=asked, page_size=5)
            # A typed size the catalogue holds: exactly that entry.
            if (entry := await hardware.entry_of(db, asked)) is not None:
                return [entry]
            said = "say all of it, as 'm3x8 shcs', 'm3 nut', '608' or 'magnet 6x3'"
            out: dict[str, Any] = {"error": f"not a certain size: {said}"}
            if understood:
                out["understood"] = understood
            if page.items:
                out["matches"] = [{"id": i.id, "name": i.name} for i in page.items]
                out["matches_total"] = page.total
            return out
        built = (
            hardware.from_text(asked)
            if isinstance(asked, str)
            else hardware.build_spec(asked.get("spec", asked))
        )
    except OpError as exc:
        return {"error": str(exc.detail)}
    entry = await hardware.entry_by_key(db, built["key"])
    return [entry or hardware.suggestion(built)]


async def get(
    db: AsyncSession, parts: list[int | str | dict], cursor: str | None, links: Links
) -> str:
    """As many of ``parts`` as fit one answer, from ``cursor`` on."""
    if cursor is not None and not (cursor.isdecimal() and len(cursor) <= 9):
        raise OpError(422, "invalid", "cursor: a next_cursor of an earlier answer")
    start = int(cursor or 0)
    out: dict[str, Any] = {
        "print_allowance": hardware_dimensions.PRINT_ALLOWANCE.model_dump(mode="json"),
        "cad_is": "mm, seat at 0, axis +z out of the hole, simplified (no threads)",
    }
    if links.auth.kind == "key":
        out["download"] = {"method": "GET", "headers": {"Authorization": _PLACEHOLDER}}
    else:
        out["download"] = {"method": "GET", "headers": "Authorization of each url"}
    out["parts"] = []
    used = len(guide_answers.dumps(out))
    for n in range(start, len(parts)):
        found = await _find(db, parts[n])
        if isinstance(found, dict):
            entries = [{"asked": parts[n]} | found]
        else:
            entries = [_part(f, parts[n], links) for f in found]
        size = len(guide_answers.dumps(entries))
        if n > start and used + size > guide_answers.BUDGET:
            out["next_cursor"] = str(n)
            break
        used += size
        out["parts"] += entries
    return guide_answers.dumps(out)

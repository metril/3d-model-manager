"""One row of a table becomes a candidate: a catalogue spec with its maker,
files and extras, or the reason it is refused (FORMAT.md sections 3 and 4). A
plain list is read with nothing but the kinds' own words."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from app.schemas.assemblies import _check_url
from app.schemas.hardware import HardwareEntryIn
from app.services import hardware, hardware_search, hardware_typed
from app.services.assemblies import parse_body
from app.services.hardware_import.kinds import UNITS, Kind, app_kinds, calc
from app.services.hardware_import.package import Column, Table
from app.services.library import OpError

COMMON = {
    "kind": ("type of part",),
    "brand": ("maker", "manufacturer", "make"),
    "part_number": ("part no", "sku", "mpn", "article"),
    "standard": (),
    "hole": (),
    "notes": ("note", "comment", "remarks"),
    "url": ("link",),
    "quantity": ("qty", "count", "pcs", "amount"),
    "cad": ("cad file", "model", "step"),
    "files": ("file", "datasheet", "picture"),
}
TEXT = {"item", "name", "part", "description", "what", "size", "type", "hardware", "text"}
_THREAD = re.compile(
    r"\bm\s?\d+(?:\.\d+)?(?:\s*[x×]\s*0?\.\d+|\s*[x×]\s*1(?:\.\d+)?(?=\s*(?:x|×)))?"
    r"|\bst\d+(?:\.\d+)?|#?\d+(?:/\d+)?-\d+\b(?![a-z])",
    re.I,
)
_NUMBER = re.compile(
    r"(?<![a-wyz\d.])(\d+/\d+|\d*\.?\d+)\s*(mm|cm|inch|in|\")?(?=\s|x|×|,|$)", re.I
)
_MEASURE = re.compile(r"(-?\d+/\d+|-?\d*\.?\d+(?:e-?\d+)?)\s*(mm|cm|inch|in|ft|m|\")?", re.I)
_CODE = re.compile(r"\b(?:mr\s?)?\d{3,4}(?:[\s-]?(?:2rs|zz|2z|rs))?\b", re.I)
_HEAD_UNIT = re.compile(r"(?:[(\[]\s*(mm|cm|in|inch|m|ft)\s*[)\]]|_(mm|in))\s*$", re.I)


def squash(text: str) -> str:
    return re.sub(r"[^a-z0-9/.#]+", " ", str(text).lower()).strip()


def _say(word: str) -> re.Pattern:
    body = re.escape(squash(word)).replace(r"\ ", r"\s?")
    return re.compile(rf"(?<![a-z0-9]){body}(?:s|es)?(?![a-z0-9])")


def heading(name: str, kinds: dict[str, Kind]) -> str | None:
    """What a heading of a plain list means."""
    s = squash(_HEAD_UNIT.sub("", re.sub(r"[(\[].*", "", name)))
    if s in TEXT:
        return "text"
    for common, aliases in COMMON.items():
        if s == common.replace("_", " ") or s in aliases:
            return common
    for kind in kinds.values():
        for n, f in kind.fields.items():
            words = (n.replace("_", " "), f.get("title", ""), *f.get("aliases", ()))
            if s and s in map(squash, words):
                return n
    return None


def is_header(row: list[str]) -> bool:
    return any(heading(cell, app_kinds()) for cell in row)


@dataclass
class Read:
    """A row read: ``candidate`` or ``reason``."""

    candidate: dict | None = None
    reason: str | None = None
    label: str = ""  # shown for the row
    kind: str = ""
    notes: list[str] = field(default_factory=list)


class Refused(Exception):
    pass


class Reader:
    def __init__(
        self,
        kinds: dict[str, Kind],
        mapping: dict | None = None,
        profile: bool = False,
        guessed: dict[str, str] | None = None,
    ):
        self.kinds, self.profile = kinds, profile
        mapping = mapping or {}
        self.columns: dict[str, str | None] = mapping.get("columns") or {}
        self.set: dict[str, Any] = mapping.get("set") or {}
        self.units: dict[str, str] = mapping.get("units") or {}
        self._words: dict[str, str] = {}
        for kind in kinds.values():
            for word in (kind.id, *kind.words):
                self._words.setdefault(squash(word.replace("_", " ")), kind.id)
        self._guessed: dict[str, str | None] = dict(guessed or {})
        self.read_as: dict[str, str | None] = {}  # how each column was read

    def _column(self, table: Table, known: dict[str, Column], name: str) -> Column:
        column = known.get(name)
        if column is None:
            if table.guess:
                if name not in self._guessed:
                    self._guessed[name] = heading(name, self.kinds)
                column = Column(name, self._guessed[name])
            else:
                column = Column(name, name)
        if name in self.columns:
            column = Column(name, self.columns[name], column.unit, column.values)
        if column.unit is None and table.guess and (found := _HEAD_UNIT.search(name)):
            column = Column(name, column.field, found[1] or found[2], column.values)
        if unit := self.units.get(name):
            column = replace(column, unit=unit)
        self.read_as[name] = column.field
        return column

    def read(self, table: Table, known: dict[str, Column], raw: dict) -> Read:
        out = Read()
        try:
            self._read(table, known, raw, out)
        except Refused as exc:
            out.reason = str(exc)[:500]
        except OpError as exc:
            out.reason = str(exc.detail)[:500]
        if not out.label:
            out.label = ", ".join(str(v) for v in raw.values() if v not in (None, ""))[:200]
        return out

    def _read(self, table: Table, known: dict, raw: dict, out: Read) -> None:
        given: dict[str, tuple[Any, Column]] = {}  # target: value, column
        texts: list[str] = []
        files: list[tuple[str, str, str]] = []  # path, "cad"|"files", "entry"|"maker"
        extra: dict[str, Any] = {}
        maker_notes = None
        for name, value in raw.items():
            if isinstance(value, str):
                value = value.replace("\x00", "").strip()
                if self.profile and value[:1] == "'" and value[1:2] in ("=", "+", "-", "@"):
                    value = value[1:]  # the mark of a CSV export
            if value is None or value == "" or (isinstance(value, str) and value in table.missing):
                continue
            column = self._column(table, known, str(name))
            self._check(column, value)
            if column.values and str(value) in column.values:
                value = column.values[str(value)]
            target = column.field
            if target is None:
                extra[column.custom or column.name] = value
            elif target == "text":
                texts.append(str(value))
            elif target in ("cad", "files"):
                of = "maker" if column.of == "maker" else "entry"
                paths = str(value).split(";") if target == "files" else [str(value)]
                files += [(p.strip(), target, of) for p in paths if p.strip()]
            elif target == "notes" and column.of == "maker":
                maker_notes = str(value)
            elif target not in given:
                given[target] = (value, column)
        for target, value in {**table.set, **self.set}.items():
            if target not in given and value not in (None, ""):
                given[target] = (value, Column(target, target))
        text = " ".join(texts)
        out.label = " ".join(t for t in (text, str(given.get("part_number", ("",))[0])) if t)[:200]
        kind, word, values = self._kind(given, text)
        out.kind = kind.id if kind.id != "custom" else word
        common: dict[str, tuple[Any, Column]] = {}
        fields: dict[str, Any] = {}
        for target, (value, column) in given.items():
            if target in kind.fields and target != "kind":  # the kind's own comes first
                self._put(fields, extra, kind, target, value, column)
            elif target in COMMON:
                common[target] = (value, column)
            elif kind.id == "custom" and column.field is not None:
                fields.setdefault("fields", {})[column.custom or target] = value
            else:
                extra[column.name] = value
        for name, value in values.items():
            fields.setdefault(name, value)
        if text:
            self._sizes(kind, text, fields)
        self._build(kind, word, fields, common, extra, maker_notes, out)
        out.candidate["files"] = [
            {"path": p, "role": role, "of": of} for p, role, of in dict.fromkeys(files)
        ]
        out.label = out.candidate["name"]

    @staticmethod
    def _check(column: Column, value: Any) -> None:
        """The constraints of the pack's own Table Schema."""
        c = column.constraints
        if "enum" in c and str(value) not in map(str, c["enum"]):
            raise Refused(f"{column.name}: {str(value)[:80]!r} is not one of the values allowed")
        for limit, low in (("minimum", True), ("maximum", False)):
            if limit in c:
                try:
                    number, bound = float(value), float(c[limit])
                except (TypeError, ValueError):
                    raise Refused(f"{column.name}: {str(value)[:80]!r} is not a number") from None
                if (number < bound) if low else (number > bound):
                    raise Refused(f"{column.name}: {value} is outside the {limit} {c[limit]}")

    def _kind(self, given: dict, text: str) -> tuple[Kind, str, dict]:
        """``(kind, the word for it, values read from the text)``."""
        custom = self.kinds["custom"]
        if "kind" in given:
            if given["kind"][1].custom == "free":  # an export's: the word is only a word
                return custom, " ".join(str(given["kind"][0]).split())[:40], {}
            word = " ".join(str(given["kind"][0]).split())
            found = self._words.get(squash(word.replace("_", " ")))
            if found is None:
                return custom, word[:40], {}
            kind = self.kinds[found]
            return (
                kind,
                word[:40] if found == "custom" else kind.title,
                self._options(kind, text)[2],
            )
        notes = str(given.get("notes", ("",))[0])
        if hit := self._by_words(text):
            kind, values = hit
            if notes and (more := self._by_words(f"{text} {notes}")) and more[0] is kind:
                values = more[1] | values
            return kind, kind.title, values
        # "M3x8 socket head": a typed size says the kind without its word.
        understood = hardware_typed.read(text)[1]
        if (category := understood.pop("category", None)) in self.kinds:
            return self.kinds[category], self.kinds[category].title, understood
        if not text:
            raise Refused("which kind of part is it? Name it in a column kind")
        if _THREAD.search(text):
            raise Refused(f"which kind of part is {text[:80]!r}? It names a size, not the part")
        return custom, text[:40], {"label": text[:80]} if len(text) > 40 else {}

    def _options(self, kind: Kind, text: str) -> tuple[int, int, dict]:
        """``(longest kind word, length of option words, values)`` found in ``text``."""
        s = squash(text)
        hits = [m[0] for w in kind.words if (m := _say(w).search(s))] if s else []
        values: dict[str, Any] = {}
        own, left = 0, s
        for n, f in kind.fields.items():
            found = [
                (len(m[0]), str(o["value"]), m[0])
                for o in (f.get("options", ()) if s else ())
                for w in (
                    str(o["value"]).replace("_", " "),
                    o.get("label", ""),
                    *o.get("aliases", ()),
                )
                if w and (m := _say(w).search(left))
            ]
            if found:
                size, value, used = max(found)
                values[n] = value
                own += size
                left = left.replace(used, " ", 1)  # one word fills one field
        return max(map(len, hits), default=0), own, values

    def _by_words(self, text: str) -> tuple[Kind, dict] | None:
        best = None
        for kind in self.kinds.values():
            if kind.id == "custom" or not text:
                continue
            hit, own, values = self._options(kind, text)
            if hit and (best is None or (hit, own) > best[0]):
                best = (hit, own), kind, values
        return best and (best[1], best[2])

    @staticmethod
    def _put(fields, extra, kind: Kind, target: str, value: Any, column: Column) -> None:
        f = kind.fields[target]
        unit = f.get("unit")
        if f.get("type") in ("number", "integer") and unit in (None, "mm"):
            if isinstance(value, str) and (found := _MEASURE.fullmatch(value.strip())):
                said = (found[2] or column.unit or "mm").lower()
                number = _number(found[1])
                value = number * UNITS.get(said, 1) if unit == "mm" else number
                if unit == "mm" and said not in UNITS:
                    extra[column.name] = value
                    return
            elif column.unit and unit == "mm" and isinstance(value, int | float):
                if column.unit.lower() not in UNITS:
                    extra[column.name] = value
                    return
                value *= UNITS[column.unit.lower()]
        elif unit and column.unit and column.unit != unit:
            extra[column.name] = value
            return
        if kind.id == "custom" and target == "size" and isinstance(value, str):
            parts = [p for p in re.split(r"\s*[x×]\s*|\s+", value) if p]
            scale = UNITS.get((column.unit or "mm").lower(), 1)
            try:
                value = [float(p) * scale for p in parts]
            except ValueError:
                value = None
            if not value or len(value) != 3:
                extra[column.name] = " ".join(parts)
                return
        fields[target] = value

    def _sizes(self, kind: Kind, text: str, fields: dict) -> None:
        """The thread, the bearing number and the sizes said without a name, in
        the order of the kind's fields."""
        rest = text
        for n, f in kind.fields.items():
            pattern = {"thread": _THREAD, "bearing_code": _CODE}.get(f.get("format"))
            if pattern and n not in fields and (m := pattern.search(rest)):
                fields[n] = m[0]
                rest = rest.replace(m[0], " ", 1)
        if kind.id == "custom":
            return
        numbers = [
            _number(a) * UNITS[(u or "mm").lower()] for a, u in _NUMBER.findall(rest.lower())
        ]
        names = kind.names(fields)
        for n, f in kind.fields.items():
            sized = numbers and f.get("type") == "number" and n not in fields
            required = f.get("constraints", {}).get("required")
            if sized and required and kind.holds(f.get("when"), names):
                fields[n] = numbers.pop(0)

    def _build(self, kind, word, fields, common, extra, maker_notes, out: Read) -> None:
        def take(name: str) -> str | None:
            if name not in common:
                return None
            return str(common[name][0]).strip() or None

        hole = None
        if "hole" in common:
            value, column = common["hole"]
            found = _MEASURE.fullmatch(str(value).strip())
            unit = found and (found[2] or column.unit or "mm").lower()
            if not found or unit not in UNITS:
                extra[column.name] = value
            else:
                hole = round(_number(found[1]) * UNITS[unit], 4)
        url = take("url")
        if url is not None:
            try:
                _check_url(url)
            except ValueError:
                extra["url"], url = url, None
                out.notes.append("url is not an http or https address: kept, not linked")
        quantity = None
        if "quantity" in common:
            try:
                quantity = round(float(common["quantity"][0]), 2)
            except (TypeError, ValueError):
                extra["quantity"] = common["quantity"][0]
            if quantity is not None and not 0 < quantity < 1e9:
                quantity = None
        pack_kind = None
        try:
            if ":" in kind.id:
                spec, pack_kind = self._pack_spec(kind, fields)
            elif kind.id == "custom":
                spec = _free_spec(word, fields, extra)
            else:
                spec = self._app_spec(kind, fields, extra, out)
        except (ValueError, TypeError) as exc:
            raise Refused(str(exc)[:500]) from None
        brand, number = take("brand"), take("part_number")
        entry = parse_body(
            HardwareEntryIn,
            {"spec": spec, "brand": brand, "part_number": number, "hole_mm": hole,
             "notes": take("notes")},
        )  # fmt: skip
        built = hardware.build(entry.spec)
        if pack_kind:
            values = pack_kind["values"]
            built["key"] = kind.key(values)
            built["name"] = kind.name(values)
            built["standard"] = kind.standard(values)
        if built["standard"] is None and (standard := take("standard")):
            built["standard"] = standard[:40]
        source = None
        if any(v is not None for v in (entry.brand, entry.part_number, entry.hole_mm, url)):
            source = {
                "brand": entry.brand or "",
                "part_number": entry.part_number,
                "hole_mm": entry.hole_mm,
                "url": url,
                "notes": maker_notes and maker_notes[:2000],
            }
        elif maker_notes:
            extra["maker_notes"] = maker_notes
        out.candidate = {
            **built,
            "pack_kind": pack_kind,
            "notes": entry.notes,
            "source": source,
            "quantity": quantity,
            "extra": {str(k)[:200]: v for k, v in extra.items()},
        }

    def _app_spec(self, kind: Kind, fields: dict, extra: dict, out: Read) -> dict:
        values = kind.read(fields)
        for name, value in values.items():
            options = kind.fields[name].get("options")
            if options and value not in [o["value"] for o in options]:
                # Kept as written: the entry is a free part of this kind.
                out.notes.append(f"{name} {value!r} is not a known one: kept as a free part")
                return _free_spec(kind.title, values, extra)
        return {"category": kind.id, **values}

    @staticmethod
    def _pack_spec(kind: Kind, fields: dict) -> tuple[dict, dict]:
        if kind.unknown:
            raise Refused("this kind needs a newer version of the app")
        values = kind.read(fields)
        shown = {
            n: v
            if isinstance(v, int | float) and not isinstance(v, bool)
            else kind.show(n, v)[:100]
            for n, v in values.items()
            if n not in ("material", "finish")
        }
        spec = {"category": "custom", "kind": kind.title, "fields": _distinct(shown) or None}
        for name in ("material", "finish"):
            if name in values:
                spec[name] = str(values[name])[:40]
        return spec, {"id": kind.id, "values": values, "shape": kind.shape(values)}


def _number(text: str) -> float:
    if "/" in text:
        return calc(text.lstrip("-"), {}) * (-1 if text.startswith("-") else 1)
    return float(text)


def _distinct(fields: dict) -> dict:
    out: dict[str, Any] = {}
    seen: set[str] = set()
    for name, value in fields.items():
        short = " ".join(str(name).split())[:40] or "value"
        n = 2
        while short.lower() in seen:
            short, n = f"{short[:36]} {n}", n + 1
        seen.add(short.lower())
        out[short] = value
    return out


def _free_spec(word: str, fields: dict, extra: dict) -> dict:
    """A part of a kind nobody defined: its columns are its fields."""
    spec: dict[str, Any] = {"category": "custom", "kind": word[:40] or "Part"}
    rest = dict(fields.get("fields") or {})
    for name, value in fields.items():
        if name in ("material", "finish"):
            spec[name] = str(value)[:40]
        elif name == "label":
            spec["label"] = str(value)[:80]
        elif name == "size" and isinstance(value, list):
            spec["size"] = value
        elif name not in ("fields", "kind"):
            rest[name] = value
    kept = {}
    for name, value in rest.items():
        number = None
        if (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            or isinstance(value, str)
            and re.fullmatch(r"-?(?:0|[1-9]\d{0,5})(\.\d+)?", value)
        ):
            number = float(value)
        if number is not None and abs(number) <= 100_000:
            kept[name] = int(number) if number.is_integer() else number
            continue
        if isinstance(value, bool):
            value = "yes" if value else "no"
        text = (
            value
            if isinstance(value, str)
            else hardware_search.num(value)
            if number
            else str(value)
        )
        if len(text) > 100 or len(str(name)) > 40:
            extra[str(name)] = text
        kept[name] = text[:100]
    if kept:
        spec["fields"] = _distinct(kept)
    return spec

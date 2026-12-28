"""One row of a table becomes a candidate: a catalogue spec with its maker,
files and extras, or the reason it is refused (FORMAT.md sections 3 and 4). A
plain list is read with nothing but the kinds' own words."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from app.schemas.assemblies import _check_url
from app.schemas.hardware import HardwareEntryIn, thread_form
from app.services import hardware, hardware_search, hardware_typed
from app.services.assemblies import parse_body
from app.services.hardware_import.kinds import UNITS, Kind, app_kinds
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
_CODE = re.compile(r"\b(?:mr\s?)?\d{3,4}(?:[\s-]?(?:2rs|zz|2z|rs))?\b", re.I)
_UNIT_WORDS = {
    **dict.fromkeys(("mm", "millimeter", "millimeters", "millimetre", "millimetres"), "mm"),
    **dict.fromkeys(("cm", "centimeter", "centimeters", "centimetre", "centimetres"), "cm"),
    **dict.fromkeys(("m", "meter", "meters", "metre", "metres"), "m"),
    **dict.fromkeys(("in", "inch", "inches", "zoll", '"', "″", "”", "''"), "in"),
    **dict.fromkeys(("ft", "foot", "feet"), "ft"),
}
_BRACKET = re.compile(r"[(\[]([^()\[\]]{0,40})[)\]]\s{0,9}$")
# "Length in", "Length, in", "Length/in", "length_mm"
_TAIL = re.compile(
    r"(?:[,/_]\s?|\s)(mm|cm|in|inch|inches|zoll|millimet(?:er|re)s?)\.?\s{0,9}$", re.I
)


def _head_unit(name: str) -> tuple[str, str | None]:
    """``(the heading without its unit, the unit)``; "?word" for a bracket that
    may be a unit nobody here knows."""
    name = name[:200].rstrip()
    if found := _BRACKET.search(name):
        word = found[1].strip().lower()
        word = word.removeprefix("in ") if word != "in" else word
        unit = _UNIT_WORDS.get(word) or _UNIT_WORDS.get(word.rstrip("."))
        return name[: found.start()], unit or (f"?{word}" if word else None)
    if found := _TAIL.search(name):
        return name[: found.start()], _UNIT_WORDS[found[1].lower()]
    return name, None


def squash(text: str) -> str:
    return re.sub(r"[^a-z0-9/.#]+", " ", str(text).lower()).strip()


def _say(word: str) -> re.Pattern:
    body = re.escape(squash(word)).replace(r"\ ", r"\s?")
    return re.compile(rf"(?<![a-z0-9]){body}(?:s|es)?(?![a-z0-9])")


def heading(name: str, kinds: dict[str, Kind]) -> str | None:
    """What a heading of a plain list means."""
    whole = re.sub(r"[(\[].*", "", name[:200])
    return _meant(squash(whole), kinds) or _meant(squash(_head_unit(name)[0]), kinds)


def _meant(s: str, kinds: dict[str, Kind]) -> str | None:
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
        own: set[str] | None = None,
    ):
        """``own``: the pack kinds whose words count in free text here."""
        self.kinds, self.profile, self.own = kinds, profile, own or set()
        self._inexact = False  # a plain list: a size without a unit is read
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
        if column.unit is None and table.guess and (unit := _head_unit(name)[1]):
            column = Column(name, column.field, unit, column.values)
        if unit := self.units.get(name):
            column = replace(column, unit=unit)
        # A pack's own key column names its rows: kept, and not an unknown column.
        if column.field is not None or name not in table.key:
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
        self._inexact = table.guess
        for name, value in raw.items():
            if isinstance(value, str):
                value = value.replace("\x00", "").strip()
                value = self._unmarked(value)
            if value is None or value == "" or (isinstance(value, str) and value in table.missing):
                continue
            column = self._column(table, known, str(name))
            name = self._unmarked(str(name))
            column = replace(column, name=self._unmarked(column.name))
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
        said = hardware_typed.decimal_commas(text)
        kind, word, values = self._kind(given, said)
        out.kind = kind.id if kind.id != "custom" else word
        thread = str(given.get("thread", ("",))[0]) or (_THREAD.search(said[:500]) or [""])[0]
        thread = thread_form(thread[:60]) if thread else None
        common: dict[str, tuple[Any, Column]] = {}
        fields: dict[str, Any] = {}
        for target, (value, column) in given.items():
            if target in kind.fields and target != "kind":  # the kind's own comes first
                self._put(fields, extra, kind, target, value, column, thread)
            elif target in COMMON:
                common[target] = (value, column)
            elif kind.id == "custom" and column.field is not None:
                fields.setdefault("fields", {})[column.custom or target] = value
            else:
                extra[column.name] = value
        for name, value in values.items():
            fields.setdefault(name, value)
        if text:
            self._sizes(kind, said[:500], fields)
        self._build(kind, word, fields, common, extra, maker_notes, out)
        out.candidate["files"] = [
            {"path": p, "role": role, "of": of} for p, role, of in dict.fromkeys(files)
        ]
        out.label = out.candidate["name"]

    def _unmarked(self, text: str) -> str:
        """Without the mark a CSV export puts before what a spreadsheet would run."""
        marked = self.profile and text[:1] == "'" and text.lstrip("'")[:1] in ("=", "+", "-", "@")
        return text[1:] if marked else text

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
        # the app's kinds always win; a pack's words count only where it is read
        for packs in (False, True):
            for kind in self.kinds.values():
                if kind.id == "custom" or not text or (":" in kind.id) is not packs:
                    continue
                if packs and kind.id not in self.own:
                    continue
                hit, own, values = self._options(kind, text)
                if hit and (best is None or (hit, own) > best[0]):
                    best = (hit, own), kind, values
            if best:
                break
        return best and (best[1], best[2])

    def _put(
        self, fields, extra, kind: Kind, target: str, value: Any, column: Column, thread
    ) -> None:
        f = kind.fields[target]
        unit = f.get("unit")
        if f.get("type") in ("number", "integer") and unit in (None, "mm"):
            if unit == "mm":
                value = self._mm(value, column, thread)
                if value is None:
                    extra[column.name] = column.unit
                    return
            elif isinstance(value, str) and (found := hardware_typed.measure(value)):
                value = found[0]
        elif unit and column.unit and column.unit != unit:
            extra[column.name] = value
            return
        if kind.id == "custom" and target == "size" and isinstance(value, str):
            parts = [p for p in re.split(r"\s*[x×]\s*|\s+", value) if p]
            scale = UNITS.get((column.unit or "mm").lower(), 1)
            parts = [hardware_typed.decimal_commas(p) for p in parts]
            try:
                value = [float(p) * scale for p in parts]
            except ValueError:
                value = None
            if not value or len(value) != 3:
                extra[column.name] = " ".join(parts)
                return
        fields[target] = value

    def _mm(self, value: Any, column: Column, thread: str | None) -> Any:
        """A cell of a length, in mm; what is no number is returned as it is."""
        said, fraction = (column.unit or "").lower(), False
        if said.startswith("?"):
            raise Refused(
                f"{column.name}: what unit is {said[1:]!r}? Say it in the mapping (units)"
            )
        if isinstance(value, str):
            if not (found := hardware_typed.measure(value)):
                return value
            number, own, fraction = found
            said = own or said
        elif isinstance(value, int | float) and not isinstance(value, bool):
            number = value
        else:
            return value
        if not said:
            said = "mm" if not (fraction or self._inexact) else None
            said = said or hardware_typed.is_certain(number, fraction, thread)
            if said is None:
                raise Refused(f"{column.name}: is {str(value)[:40]} mm or inches? Say the unit")
        return number * UNITS[said] if said in UNITS else value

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
        understood = hardware_typed.read(text[:200])[1]
        typed = {
            n: understood[n]
            for n, f in kind.fields.items()
            if f.get("type") == "number" and n in understood
        }
        if understood.get("category") == kind.id and typed:
            names = kind.names(fields)
            for n, v in typed.items():
                if n not in fields and kind.holds(kind.fields[n].get("when"), names):
                    fields[n] = v
            return
        thread = next(
            (thread_form(str(fields[n])) for n, f in kind.fields.items()
             if f.get("format") == "thread" and n in fields),
            None,
        )  # fmt: skip
        numbers = hardware_typed.numbers(rest, thread)
        names = kind.names(fields)
        for n, f in kind.fields.items():
            sized = numbers and f.get("type") == "number" and n not in fields
            required = f.get("constraints", {}).get("required")
            if sized and required and kind.holds(f.get("when"), names):
                if (found := numbers.pop(0)) is None:
                    break  # which unit cannot be told: nothing after it either
                fields[n] = found[0] * UNITS[found[1]]

    def _build(self, kind, word, fields, common, extra, maker_notes, out: Read) -> None:
        def take(name: str) -> str | None:
            if name not in common:
                return None
            return str(common[name][0]).strip() or None

        hole = None
        if "hole" in common:
            value, column = common["hole"]
            found = self._mm(value, column, None)
            if isinstance(found, int | float) and not isinstance(found, bool):
                hole = round(found, 4)
            else:
                extra[column.name] = value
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
        stated = (take("standard") or "")[:40] or None
        if stated:  # what the file states wins over a guess
            built["standard"] = stated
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
            "stated_standard": stated,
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

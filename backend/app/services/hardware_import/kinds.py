"""Kinds as data (FORMAT.md section 4): values, identity, name, standard and
shape of a definition. The app's own are in ``app/data/hardware_kinds.json``."""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import jsonschema

from app.schemas.hardware import _bearing_code, thread_form
from app.services import hardware_search

INCH = 25.4
UNITS = {"mm": 1, "cm": 10, "m": 1000, "in": INCH, "inch": INCH, '"': INCH, "ft": 12 * INCH}
TYPES = ("string", "number", "integer", "boolean", "array", "object")
FORMATS = {"thread": thread_form, "bearing_code": _bearing_code}
_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,30}:[a-z0-9][a-z0-9_.-]{0,30}")
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?|\.\d+)|([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)?)|([-+*/(),]))")
_STEPS, _POINTS, _EXPRESSION, _FAR = 1000, 5000, 200, 100_000  # FORMAT.md 7.6


class Bad(Exception):
    pass


def thread_parts(text: str) -> dict[str, Any]:
    """``system, size, d`` (mm) of a thread; nothing for a text that is not one."""
    if m := re.match(r"(M|ST)(\d+(?:\.\d+)?)", text):
        return {"system": m[1], "size": m[0], "d": max(float(m[2]), 0.3)}
    if m := re.match(r"#([0-9]+)-", text):
        return {"system": "#", "size": "#" + m[1], "d": (0.060 + 0.013 * int(m[1])) * INCH}
    if m := re.match(r"(\d+)(?:/([1-9]\d*))?-\d", text):
        d = max(int(m[1]) / int(m[2] or 1) * INCH, 0.3)
        return {"system": "in", "size": text.split("-")[0], "d": d}
    return {}


def calc(text: Any, names: dict) -> float:
    """``+ - * / ( ) min max`` over numbers and names; its own parser, never eval."""
    if isinstance(text, int | float):
        return float(text)
    if not isinstance(text, str) or len(text) > _EXPRESSION:
        raise Bad("not an expression")
    todo, pos = [], 0
    while text[pos:].strip():
        m = _TOKEN.match(text, pos)
        if not m:
            raise Bad(text)
        todo.append(m.groups())
        pos = m.end()
    todo.append((None, None, "end"))
    at = 0

    def take() -> tuple:
        nonlocal at
        at += 1
        return todo[at - 1]

    def expect(sign: str) -> None:
        if take()[2] != sign:
            raise Bad(text)

    def atom() -> float:
        number, name, sign = take()
        if number:
            return float(number)
        if sign == "-":
            return -atom()
        if sign == "(":
            value = total()
            expect(")")
            return value
        if name in ("min", "max") and todo[at][2] == "(":
            take()
            a = total()
            expect(",")
            b = total()
            expect(")")
            return (min if name == "min" else max)(a, b)
        if name and isinstance(names.get(name), int | float):
            return float(names[name])
        raise Bad(text)

    def product() -> float:
        value = atom()
        while todo[at][2] in ("*", "/"):
            if take()[2] == "*":
                value *= atom()
            elif by := atom():
                value /= by
            else:
                raise Bad("division by 0")
        return value

    def total() -> float:
        value = product()
        while todo[at][2] in ("+", "-"):
            value = value + product() if take()[2] == "+" else value - product()
        return value

    out = total()
    expect("end")
    if not math.isfinite(out) or abs(out) > _FAR:
        raise Bad("out of range")
    return out


def plain(value: Any) -> Any:
    """Numbers written the one way, inside lists and objects too."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        number = float(hardware_search.num(value))
        return int(number) if number.is_integer() else number
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    return value


class Kind:
    def __init__(self, data: dict, tables: dict | None = None):
        self.data, self.tables = data, tables or {}
        self.id: str = data["id"]
        self.fields: dict[str, dict] = {f["name"]: f for f in data["fields"]}
        self.title: str = data["title"]
        self.words = [w for w in (self.title, data.get("plural"), *data.get("aliases", ())) if w]
        # A newer version of the app is needed to read it (FORMAT.md section 5).
        self.unknown = data.get("seat") not in ("into", "onto", None) or any(
            f.get("type", "string") not in TYPES or f.get("format") not in (None, *FORMATS)
            for f in self.fields.values()
        )

    def names(self, values: dict) -> dict:
        out = {n: f["default"] for n, f in self.fields.items() if "default" in f} | values
        for n, f in self.fields.items():
            if f.get("format") == "thread" and isinstance(values.get(n), str):
                out |= {f"{n}.{k}": v for k, v in thread_parts(values[n]).items()}
            if isinstance(values.get(n), list):
                out |= {f"{n}.{i}": v for i, v in enumerate(values[n])}
        return out

    @staticmethod
    def holds(when: dict | None, names: dict) -> bool:
        return all(
            names.get(k) in v if isinstance(v, list) else names.get(k) == v
            for k, v in (when or {}).items()
        )

    def case(self, cases: Any, names: dict) -> dict | None:
        if isinstance(cases, str):
            return {"text": cases}
        return next((c for c in cases or [] if self.holds(c.get("when"), names)), None)

    def value(self, name: str, raw: Any) -> Any:
        """One value as stored. Raises ``ValueError``."""
        f = self.fields[name]
        kind = f.get("type", "string")
        if kind in ("number", "integer"):
            try:
                number = float(raw)
            except (TypeError, ValueError):
                number = math.nan
            if not math.isfinite(number):
                raise ValueError(f"{name}: {str(raw)[:80]!r} is not a number")
            return plain(number)
        if kind == "boolean":
            word = str(raw).strip().lower()
            if word in ("true", "yes", "1", "x"):
                return True
            if word in ("false", "no", "0"):
                return False
            raise ValueError(f"{f.get('title', name)} must be yes or no")
        if kind in ("array", "object"):
            try:
                found = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                raise ValueError(f"{name}: {str(raw)[:80]!r} is not JSON") from None
            return plain(found)
        if f.get("format") and len(str(raw)) > 200:
            raise ValueError(f"{name}: {str(raw)[:80]!r} is too long")
        value = FORMATS.get(f.get("format"), lambda t: " ".join(t.split()))(str(raw))
        for option in f.get("options", ()):  # the value, its label or an alias
            words = (str(option["value"]), option.get("label", ""), *option.get("aliases", ()))
            if value.lower() in (w.lower() for w in words if w):
                return option["value"]
        return value

    def read(self, raw: dict) -> dict:
        """Values as stored: normalised, defaults and empty ones left out."""
        out: dict[str, Any] = {}
        for n, f in self.fields.items():
            if (v := raw.get(n)) is None or v == "":
                continue
            v = self.value(n, v)
            if v != f.get("default") and v != "":
                out[n] = v
        for group in self.data.get("interchangeable", ()):
            if all(g in out for g in group):
                out |= zip(group, sorted((out[g] for g in group), reverse=True), strict=True)
        names = self.names(out)
        for n, f in self.fields.items():
            constraints = f.get("constraints", {})
            if not self.holds(f.get("when"), names):
                out.pop(n, None)
            elif constraints.get("required") and n not in out:
                raise ValueError(f"needs {f.get('title', n).lower()}")
            elif (
                n in out
                and "exclusiveMinimum" in constraints
                and not (out[n] > constraints["exclusiveMinimum"])
            ):
                raise ValueError(f"{f.get('title', n)} must be more than 0")
        return out

    def key(self, values: dict) -> str:
        parts = []
        for n in sorted(values):
            if self.fields[n].get("identity") is False:
                continue
            v = values[n]
            if isinstance(v, dict | list):
                v = json.dumps(plain(v), sort_keys=True).lower()
            elif isinstance(v, str):
                v = " ".join(v.lower().split())
            else:
                v = hardware_search.num(v)
            parts.append(f"{n}={v}".replace("|", "/"))
        return "|".join([self.id, *parts])

    def show(self, name: str, v: Any) -> str:
        f = self.fields.get(name, {})
        if v is True:
            return f.get("title", name).lower()
        if isinstance(v, list):
            return " x ".join(self.show(name, x) for x in v)
        if isinstance(v, int | float):
            return hardware_search.num(v)
        options = f.get("options", ())
        return next((o["label"] for o in options if o["value"] == v and "label" in o), str(v))

    def name(self, values: dict) -> str:
        case = self.case(self.data.get("name"), self.names(values))
        text = case["text"] if case else self.title
        inch = any(
            f.get("format") == "thread" and hardware_search.is_inch(values.get(n))
            for n, f in self.fields.items()
        )

        def said(n: str) -> str:
            v = values[n]
            if inch and self.fields.get(n, {}).get("unit") == "mm" and isinstance(v, int | float):
                return hardware_search.length(v, True)
            return self.show(n, v)

        def fill(part: str) -> str:
            return re.sub(
                r"\{(\w+)\}",
                lambda m: said(m[1]) if m[1] in values else "?",
                part,
            )

        # Split first, fill after: a value that holds [ or { is only text.
        out = "".join(
            fill(part)
            if i % 2 == 0 or all(n in values for n in re.findall(r"\{(\w+)\}", part))
            else ""
            for i, part in enumerate(re.split(r"\[([^\[\]]*)\]", text[:500]))
        )
        return out[:300]

    def standard(self, values: dict) -> str | None:
        case = self.case(self.data.get("standard"), self.names(values))
        return case["text"][:40] if case else None

    def shape(self, values: dict) -> dict | None:
        """The app's ``Shape``, or ``None``: draw its CAD file or a box."""
        try:
            names = self.names(values)
            case = self.case(self.data.get("shape"), names)
            if case is None:
                return None
            for number, step in enumerate(case.get("let", ())):
                if number >= _STEPS:
                    raise Bad("too many steps")
                if "table" in step:
                    table = self.tables[step["table"]]
                    if row := table["rows"].get(str(names.get(step["by"]))):
                        names |= zip(table["columns"], row, strict=False)
                    else:
                        names |= {k: calc(e, names) for k, e in step["else"].items()}
                else:
                    for k, e in step.items():
                        names[k] = calc(e, names)
            solids = case["solids"]
            if len(solids) > _STEPS:
                raise Bad("too many solids")
            if sum(len(s.get("points", ())) for s in solids) > _POINTS:
                raise Bad("too many points")
            out = [self._solid(s, lambda e: calc(e, names)) for s in solids]
        except (Bad, KeyError, TypeError, ValueError, AttributeError, RecursionError):
            return None
        zs: list[float] = []
        for s in out:
            if s["kind"] == "box":
                zs += [s["z"] - s["size"][2] / 2, s["z"] + s["size"][2] / 2]
            else:
                zs += [z for _, z in s["profile"]]
        if not zs:
            return None
        tone = self.data.get("tone")
        tone = tone if tone in ("steel", "dark", "brass", "magnet") else "steel"
        return {"length": round(max(zs) - min(zs), 4), "solids": out, "tone": tone}

    @staticmethod
    def _solid(s: dict, c) -> dict:
        def r4(v: float) -> float:
            return round(v, 4) + 0.0

        if s["solid"] == "box":
            x, y, z = (c(v) for v in s["size"])
            return {"kind": "box", "size": [r4(x), r4(y), r4(z)], "z": r4(c(s["from"]) + z / 2)}
        sides = s.get("sides", 32)
        if sides not in (4, 6, 32):
            raise Bad("sides")
        corner = 1 if sides == 32 else 1 / math.cos(math.pi / sides)
        if s["solid"] == "bar":
            hole, r = c(s.get("hole", 0)) / 2, c(s["across"]) / 2
            a, b = c(s["from"]), c(s["to"])
            points = [(hole, a), (r, a), (r, b), (hole, b)]
        elif s["solid"] == "lathe":
            hole = c(s.get("hole", 0))
            points = [(c(r), c(z)) for r, z in s["points"]]
        else:
            raise Bad(str(s["solid"]))
        profile: list[list[float]] = []
        for r, z in points:
            p = [r4(r if r <= hole else r * corner), r4(z)]
            if not profile or profile[-1] != p:
                profile.append(p)
        return {
            "kind": "lathe",
            "profile": profile,
            "sides": sides,
            "round": r4(hole) if hole and sides != 32 else None,
        }


@lru_cache(maxsize=1)
def _validators() -> tuple:
    path = Path(__file__).resolve().parents[2] / "data" / "hardware_pack_profile.json"
    definitions = json.loads(path.read_text(encoding="utf-8"))["definitions"]
    return tuple(
        jsonschema.Draft7Validator({"$ref": f"#/definitions/{n}", "definitions": definitions})
        for n in ("kind", "sizeTable")
    )


def definition_problem(data: Any, tables: dict | None = None) -> str | None:
    """Why a pack's definition is not taken: by the format's own schema, so
    that no part of the app meets one it cannot read."""
    if not isinstance(data, dict):
        return "is not an object"
    kid = data.get("id")
    if not isinstance(kid, str) or not _ID.fullmatch(kid):
        return "needs an id like namespace:word; ids without a namespace are the app's"
    kind, table = _validators()
    checks = [(kind, data), *((table, t) for t in (tables or {}).values())]
    for validator, value in checks:
        if error := jsonschema.exceptions.best_match(validator.iter_errors(value)):
            where = ".".join(str(p) for p in error.absolute_path) or "it"
            return f"is not as the format says at {where[:80]}: {error.message[:120]}"
    if len(data["title"]) > 40:
        return "needs a title of at most 40 characters"
    return None


def change_problem(old: dict, new: dict) -> str | None:
    """What a newer definition may not do (FORMAT.md 4.3)."""
    if old.get("seat") != new.get("seat"):
        return "changes the seat"
    had = {f["name"]: f for f in old["fields"]}
    has = {f["name"]: f for f in new["fields"]}
    for name, f in had.items():
        if name not in has:
            return f"removes the field {name}"
        for part in ("type", "unit", "format", "default", "identity", "when"):
            if f.get(part) != has[name].get(part):
                return f"changes the {part} of {name}"
    for name, f in has.items():
        if name not in had and f.get("constraints", {}).get("required"):
            return f"adds the required field {name}"
    if old.get("interchangeable") != new.get("interchangeable"):
        return "changes which sizes are interchangeable"
    return None


@lru_cache(maxsize=1)
def app_kinds() -> dict[str, Kind]:
    path = Path(__file__).resolve().parents[2] / "data" / "hardware_kinds.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k["id"]: Kind(k, data.get("tables", {})) for k in data["kinds"]}

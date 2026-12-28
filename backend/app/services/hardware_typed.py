"""A part read from a line of text: "m3x8 shcs", "608 bearing", "insert m3 4 4.6".
Only what is certain, as a wrong part is worse than none: a word that is not
understood, a number that could mean two things and a size no such part has all
mean no suggestion. Each number keeps its own unit and label (od, id). Pure and
quick enough for thousands of rows."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.schemas.hardware import COARSE_PITCH, _bearing_code, thread_form
from app.services.hardware_shapes import BEARINGS, SHIELDED_WIDTH, diameter

_BORES = {code: rest for code, *rest in BEARINGS}
# word or phrase: the fields it gives (longest first wins)
_PHRASES: dict[str, dict[str, Any]] = {}


def _say(fields: dict, *phrases: str) -> None:
    _PHRASES.update(dict.fromkeys(phrases, fields))


def _screw(head: str, *phrases: str) -> None:
    _say({"category": "screw", "head": head}, *phrases)


_screw("socket", "socket head cap screw", "socket head screw", "socket head cap", "socket head")
_screw("socket", "socket", "shcs", "din912", "iso4762", "cap screw", "allen")
_screw("button", "button head", "button", "bhcs", "iso7380")
_screw("countersunk", "countersunk head", "countersunk", "csk", "fhcs", "flat head")
_screw("countersunk", "din7991", "iso10642")
_screw("pan", "pan head", "pan", "din7985")
_screw("cheese", "cheese head", "cheese", "din84")
_screw("low_profile", "low profile socket head", "low profile", "low head", "din7984")
_screw("flange", "hex flange", "din6921")
_screw("button_flange", "button flange", "flanged button")
_screw("thumb", "thumb screw", "thumb")
_screw("set", "set screw", "grub screw", "grub", "headless", "din913", "iso4026")
_say({"category": "screw", "head": "hex"}, "hex head", "din933", "iso4017", "hex bolt")
_say({"category": "screw"}, "screw", "bolt", "machine screw")
_say({"hex": True}, "hex", "hexagon")  # a head, or a nut's style
_say({"category": "nut", "style": "lock"}, "lock nut", "nylock", "nyloc", "din985")
# the ring of a lock nut, not what the part is made of
_say({"category": "nut", "style": "lock"}, "nylon lock nut", "nylon insert lock nut")
_say({"category": "nut", "style": "lock"}, "nylon insert nut")
_say({}, "nylon insert")
_say({"category": "nut", "style": "square"}, "square nut", "din557")
_say({"category": "nut", "style": "square_thin"}, "thin square nut", "din562")
_say({"category": "nut", "style": "flange"}, "flange nut", "din6923")
_say({"category": "nut", "style": "t_slot"}, "t slot nut", "t nut", "t-nut", "t-slot nut")
_say({"category": "nut", "style": "hex"}, "hex nut", "din934", "iso4032")
_say({"category": "nut"}, "nut")
_say({"category": "washer", "style": "large"}, "large washer", "fender washer", "iso7093")
_say({"category": "washer", "style": "spring"}, "spring washer", "lock washer", "din127")
_say({"category": "washer", "style": "flat"}, "flat washer", "din125", "iso7089")
_say({"category": "washer"}, "washer")
_say({"category": "insert", "style": "wood"}, "wood insert", "rampa")
_say({"category": "insert"}, "insert", "heat set insert", "heat-set insert", "threaded insert")
_say({"category": "standoff"}, "standoff", "spacer standoff")
_say({"ends": "male_female"}, "male female", "male-female", "m-f")
_say({"ends": "female_female"}, "female female", "female-female", "f-f")
_say({"category": "threaded_rod"}, "threaded rod", "rod", "stud", "din975", "din976")
_say({"category": "pin"}, "dowel pin", "pin", "dowel", "din7", "iso2338")
_say({"category": "o_ring"}, "o-ring", "o ring", "oring")
_say({"category": "spacer"}, "spacer", "sleeve", "bushing")
_say({"category": "bearing"}, "bearing", "ball bearing")
_say({"category": "magnet", "shape": "disc"}, "disc magnet", "magnet")
_say({"category": "magnet", "shape": "block"}, "block magnet")
_say({"material": "steel A2"}, "a2", "steel a2", "a2 steel")
_say({"material": "steel A4"}, "a4", "steel a4", "a4 steel")
_say({"material": "brass"}, "brass")
_say({"material": "nylon"}, "nylon")
_say({"finish": "black oxide"}, "black oxide")
_say({"self_tapping": True}, "self tapping", "self-tapping")
_say({}, "heat set", "heat-set", "metric")
_LONGEST = max(len(p.split()) for p in _PHRASES)

# the sizes a kind takes after its thread, in the order they are said
_SIZES = {
    "screw": ("length",),
    "insert": ("length", "outside_diameter"),
    "standoff": ("length",),
    "threaded_rod": ("length",),
    "pin": ("diameter", "length"),
    "o_ring": ("inside_diameter", "section"),
    "spacer": ("inside_diameter", "outside_diameter", "length"),
    "bearing": (),
    "nut": (),
    "washer": (),
}
# a word that says which size its number is
_LABELS = {
    "od": "outside_diameter",
    "id": "inside_diameter",
    "dia": "diameter",
    "diameter": "diameter",
    "ø": "diameter",
    "length": "length",
    "long": "length",
    "thick": "thickness",
}
_THREADS = (
    r"\bm ?\d+(?:\.\d+)?(?: ?x ?(?:0\.\d+|[12](?:\.\d+)?)(?![\d/.]| ?(?:mm|in\b|\")))?",
    r"\bst ?\d+(?:\.\d+)?",
    r"#\d+-\d+|(?<![\d.])\d+/\d+-\d+|(?<![\d./-])\d{1,2}-(?:2[048]|3[26]|4[048])(?![\d/])",
)
_NUMBER = re.compile(r"(?:(\d+)\+)?(\d+/[1-9]\d*|\d+(?:\.\d+)?|\.\d+)(mm|in|inch|inches|\")?")
_UNITS = ("mm", "in", "inch", "inches", '"')
_SEALS = ("zz", "2rs", "rs", "2z", "z")
_STRENGTH = (4.6, 4.8, 5.8, 8.8, 10.9, 12.9)  # classes of steel, not sizes
_MOST_INCHES = 6  # a bare number above it could be millimetres


@dataclass
class _Num:
    value: float
    unit: str | None  # "mm", "in" or not said
    fraction: bool
    label: str | None = None


def decimal_commas(text: str) -> str:
    """ "2,5" as "2.5"; a comma that could as well part a list or three zeros
    stays, and the text is then not certain."""

    def point(m: re.Match) -> str:
        whole, part = m.groups()
        sure = len(part) == 1 or len(part) == 2 and (whole == "0" or part in ("25", "75"))
        return f"{whole}.{part}" if sure else m[0]

    return re.sub(r"(?<![\d.,])(\d+),(\d+)(?![\d.,])", point, text)


_MEASURE = re.compile(
    r"(-)?(?:(\d{1,9})[+ -])?(\d{1,9}/[1-9]\d{0,8}|\d{1,30}(?:\.\d{1,30})?(?:e-?\d{1,3})?"
    r"|\.\d{1,30})\s*(mm|cm|inches|inch|in|ft|m|\")?"
)


def measure(text: str) -> tuple[float, str | None, bool] | None:
    """``(number, unit or None, written as a fraction)`` of one size:
    "1 1/2", '1-1/2"', "3/4", "2,5", "10 mm"."""
    if len(text) > 60:
        return None
    text = decimal_commas(text.strip().lower().replace("″", '"'))
    if not (found := _MEASURE.fullmatch(text)):
        return None
    minus, whole, number, unit = found.groups()
    top, _, bottom = number.partition("/")
    value = float(top) / float(bottom) if bottom else float(top)
    value += int(whole or 0)
    return -value if minus else value, unit, bool(bottom)


def is_certain(value: float, fraction: bool, thread: str | None) -> str | None:
    """The unit of a size said without one; ``None`` when it could be either."""
    metric = bool(thread) and thread.startswith(("M", "ST"))
    if thread and not metric:
        return "in" if fraction or value <= _MOST_INCHES else None
    if fraction:
        return None if metric else "in"
    return "mm"


_LOOSE = re.compile(
    r"(?<![a-wyz\d./])(?:(\d{1,9})[ +-])?(\d{1,9}/\d{1,9}|\d{0,30}\.?\d{1,30})"
    r"\s*(mm|cm|inch|in|\")?(?=\s|x|×|,|$)",
    re.I,
)


def numbers(text: str, thread: str | None) -> list[tuple[float, str] | None]:
    """The sizes in a text of words not all known, as ``(number, unit)``;
    ``None`` for one whose unit cannot be told."""
    out: list[tuple[float, str] | None] = []
    for whole, number, unit in _LOOSE.findall(decimal_commas(text.lower())):
        top, _, bottom = number.partition("/")
        if bottom and not float(bottom):
            continue
        value = (float(top) / float(bottom) if bottom else float(top)) + int(whole or 0)
        unit = unit or is_certain(value, bool(bottom), thread)
        out.append(None if unit is None else (value, unit))
    return out


def _split(text: str) -> tuple[str, str | None]:
    """The text ready to be cut into words, and its thread."""
    left = " ".join(text.lower().replace("×", "x").replace("″", '"').split())
    left = decimal_commas(left)
    left = re.sub(r",(?!\d)|(?<!\d),", " ", left)
    left = re.sub(r"\b(din|iso)[ -]?(?=\d)", r"\1", left)
    thread = None
    for pattern in _THREADS:
        if match := re.search(pattern, left):
            found = match[0]
            thread = thread_form(found)
            size, _, pitch = thread.partition("x")
            coarse = COARSE_PITCH.get(size)
            if coarse and pitch and float(pitch) > coarse:  # that is a length
                found = found[: found.index("x")].rstrip()
                thread = size
            end = match.start() + len(found)
            left = f"{left[: match.start()]} | {left[end:]}"
            break
    left = re.sub(r"(?<![a-z])x(?![a-z])|(?<=mm)x|(?<=in)x", " x ", left)
    left = re.sub(r"\b(od|id|dia)(?=[.\d])|ø", lambda m: f"{m[1] or 'ø'} ", left)
    left = re.sub(r"(?<=\d)(od|id)\b", r" \1", left)
    left = re.sub(r"(?<![\d./])(\d+)(?: |-)(?=\d+/\d+(?![\d-]))", r"\1+", left)
    return left, thread


def read(text: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """``(spec, understood)``: the spec when the text says all of it and nothing
    else, and the fields made out either way (to fill a form in)."""
    if len(text) > 200:
        return None, {}
    left, thread = _split(text)
    found: dict[str, Any] = {} if thread is None else {"thread": thread}
    sure = True
    tokens = left.split()
    said: list[_Num | str | None] = []  # numbers and labels; None parts them
    at = 0
    while at < len(tokens):
        token = tokens[at]
        for size in range(min(_LONGEST, len(tokens) - at), 0, -1):
            fields = _PHRASES.get(" ".join(tokens[at : at + size]))
            if fields is None:
                continue
            for key, value in fields.items():
                sure = sure and found.get(key, value) == value
                found[key] = value
            said.append(None)
            at += size
            break
        else:
            at += 1
            code = _bearing_code(token).partition("-")[0]
            if match := _NUMBER.fullmatch(token):
                whole, number, unit = match.groups()
                top, _, bottom = number.partition("/")
                value = float(top) / float(bottom) if bottom else float(top)
                if unit is None and at < len(tokens) and tokens[at] in _UNITS:
                    unit, at = tokens[at], at + 1
                unit = unit and ("mm" if unit == "mm" else "in")
                if unit is None and at < len(tokens) and tokens[at] in _SEALS and code in _BORES:
                    found["code"] = _bearing_code(f"{token} {tokens[at]}")
                    at += 1
                else:
                    said.append(_Num(value + int(whole or 0), unit, bool(bottom)))
            elif token in _LABELS:
                said.append(token)
            elif token in ("x", "|"):
                said.append(None)
            elif re.fullmatch(r"n(?:3[0-9]|4[0-9]|5[0-5])", token):
                found["grade"] = token.upper()
                said.append(None)
            else:
                if code in _BORES:
                    if at < len(tokens) and tokens[at] in _SEALS:  # "mr105 zz"
                        token, at = f"{token} {tokens[at]}", at + 1
                    found["code"] = _bearing_code(token)
                else:
                    sure = False
                said.append(None)
    sure = _label(said) and sure
    numbers = [n for n in said if isinstance(n, _Num)]
    return _finish(found, numbers, sure)


def _label(said: list) -> bool:
    """Give each label its number: the one before or the one after it, the same
    way for the whole text. ``False`` when that cannot be told."""

    def free(i: int) -> bool:
        return 0 <= i < len(said) and isinstance(said[i], _Num) and said[i].label is None

    sure = True

    def give(i: int, to: int) -> None:
        nonlocal sure
        if free(to):
            said[to].label = _LABELS[said[i]]
        else:
            sure = False

    labels = [i for i, t in enumerate(said) if isinstance(t, str)]
    for i in [i for i in labels if said[i] == "long"]:  # "10 long"
        give(i, i - 1 if free(i - 1) else i + 1)
    others = [i for i in labels if said[i] != "long"]
    sides = {(-1 if free(i - 1) else 1) for i in others if free(i - 1) != free(i + 1)}
    sure = sure and len(sides) < 2
    side = sides.pop() if len(sides) == 1 else None
    for i in others:
        if free(i - 1) and free(i + 1):
            sure = sure and side is not None
            give(i, i + (side or -1))
        else:
            give(i, i - 1 if free(i - 1) else i + 1)
    return sure


def _finish(found: dict, numbers: list[_Num], sure: bool):
    hex_ = found.pop("hex", False)
    # A bearing's number alone ("608") is the bearing; "608 mm" is a size.
    alone = numbers[0] if len(numbers) == 1 and not (found or hex_) else None
    if sure and alone and alone.unit is None and f"{alone.value:g}" in _BORES:
        found["code"] = f"{numbers.pop().value:g}"
    category = found.get("category")
    if category is None and ("head" in found or hex_):
        category = found["category"] = "screw"
    if category == "screw" and hex_:
        found.setdefault("head", "hex")
    if category == "nut":
        found.setdefault("style", "hex")
    elif category == "washer":
        found.setdefault("style", "flat")
    if "code" in found or category == "bearing":
        sure = sure and category in (None, "bearing")
        category = found["category"] = "bearing"
        # "608 bearing": the number is the code
        first = f"{numbers[0].value:g}" if numbers else None
        if "code" not in found and first in _BORES and numbers[0].unit is None:
            found["code"] = first
            del numbers[0]
        base, shield, _ = found.get("code", "").partition("-")
        if sizes := _BORES.get(base):
            found |= dict(zip(("bore", "outside_diameter", "width"), sizes, strict=True))
            if shield:
                found["width"] = SHIELDED_WIDTH.get(base, found["width"])
    sure = sure and ("grade" not in found or category == "magnet")
    if category == "magnet":
        keys = ("diameter", "thickness")
        if found.get("shape") == "block":
            keys = ("length", "width", "thickness")
    else:
        keys = _SIZES.get(category, ())
    sure = _sizes(found, keys, numbers) and sure and category is not None
    needs = {"screw": ("head", "thread"), "nut": ("thread",), "washer": ("thread",)}
    needs |= {"insert": ("thread",), "standoff": ("thread", "ends")}
    needs |= {"threaded_rod": ("thread",), "bearing": ("code", "bore")}
    sure = sure and all(k in found for k in needs.get(category, ()))
    extra = {"thread"} - set(needs.get(category, ()))
    sure = sure and not (extra & set(found)) and _possible(category, found)
    return (dict(found) if sure else None), found


def _sizes(found: dict, keys: tuple, numbers: list[_Num]) -> bool:
    """The numbers into ``keys``, in mm: the labelled ones first, the rest in
    order. ``False`` when they are not one each, or a unit cannot be told."""
    thread = found.get("thread")
    metric = bool(thread) and thread.startswith(("M", "ST"))
    inches = not metric and (bool(thread) or any(n.fraction or n.unit == "in" for n in numbers))
    sure = len(numbers) == len(keys)
    taken: dict[str, _Num] = {}
    for n in numbers:
        if n.label:
            sure = sure and n.label in keys and n.label not in taken
            taken[n.label] = n
    open_ = [k for k in keys if k not in taken]
    taken |= dict(zip(open_, (n for n in numbers if not n.label), strict=False))
    threaded = found.get("category") in ("screw", "nut", "washer", "threaded_rod")
    for key in keys:
        if (n := taken.get(key)) is None:
            continue
        unit = n.unit
        if unit is None:
            sure = sure and not (metric and n.fraction)
            sure = sure and not (inches and n.value > _MOST_INCHES)
            sure = sure and not (threaded and n.value in _STRENGTH)
            unit = "in" if inches else "mm"
        if n.unit is None and (metric and n.fraction or inches and n.value > _MOST_INCHES):
            continue  # not even a guess to fill a form with
        found[key] = round(n.value * 25.4, 4) if unit == "in" else n.value
    return sure


def _possible(category: str, s: dict) -> bool:
    """Whether there is such a part."""
    keys = ("length", "width", "thickness", "diameter", "section")
    keys += ("inside_diameter", "outside_diameter")
    if not all(0.3 <= s[k] <= 10_000 for k in keys if k in s):
        return False
    d = diameter(s["thread"]) if "thread" in s else None
    length = s.get("length")
    match category:
        case "screw" if d:
            return 1 <= length <= max(40 * d, 100)
        case "standoff" if d:
            return 2 <= length <= 200
        case "threaded_rod" if d:
            return length >= 2 * d
        case "insert" if d:
            return 1.2 * d <= s["outside_diameter"] <= 4 * d and length <= 6 * d
        case "pin":
            return length >= s["diameter"]
        case "spacer":
            return s["inside_diameter"] < s["outside_diameter"]
        case "o_ring":
            return s["section"] <= min(1.5 * s["inside_diameter"], 15)
        case "magnet" if s.get("shape") == "disc":
            return s["diameter"] >= 1
    return True

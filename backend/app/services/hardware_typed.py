"""A part read from a line of text: "m3x8 shcs", "608 bearing", "insert m3 4 4.6".
Only what is certain: a word that is not understood means no suggestion. Pure and
quick enough for thousands of rows."""

from __future__ import annotations

import re
from typing import Any

from app.schemas.hardware import _bearing_code, thread_form
from app.services.hardware_shapes import BEARINGS, SHIELDED_WIDTH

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
_say({}, "long", "heat set", "heat-set", "metric")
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
_NUMBER = r"(?:\d+(?:\.\d+)?(?:/\d+)?)"
_THREADS = (
    r"\bm ?\d+(?:\.\d+)?(?: ?x ?(?:0\.\d+|[12]\.\d+)(?![\d/]))?",
    r"\bst ?\d+(?:\.\d+)?",
    r"#\d+-\d+|(?<![\d.])\d+/\d+-\d+|(?<![\d./])\d{1,2}-(?:2[048]|3[26]|4[048])(?!\d)",
)


def _number(text: str) -> float:
    top, _, bottom = text.partition("/")
    return float(top) / float(bottom) if bottom and float(bottom) else float(top)


def read(text: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """``(spec, understood)``: the spec when the text says all of it and nothing
    else, and the fields made out either way (to fill a form in)."""
    if len(text) > 200:
        return None, {}
    left = " ".join(text.lower().replace("×", "x").replace(",", " ").split())
    left = re.sub(r"\b(din|iso)[ -]?(?=\d)", r"\1", left)
    found: dict[str, Any] = {}
    sure = True
    for pattern in _THREADS:
        if match := re.search(pattern, left):
            found["thread"] = thread_form(match[0])
            left = f"{left[: match.start()]} | {left[match.end() :]}"
            break
    inch = "thread" in found and not found["thread"].startswith(("M", "ST"))
    left = re.sub(r"(?<=\d) ?mm\b", " ", left)
    left = re.sub(r"(?<![a-z])x(?![a-z])|(?<=\d)x(?=\d)|\||\bod\b|\bid\b", " ", left)
    tokens = left.split()
    numbers: list[float] = []
    at = 0
    while at < len(tokens):
        for size in range(min(_LONGEST, len(tokens) - at), 0, -1):
            fields = _PHRASES.get(" ".join(tokens[at : at + size]))
            if fields is None:
                continue
            for key, value in fields.items():
                sure = sure and found.get(key, value) == value
                found[key] = value
            at += size
            break
        else:
            if re.fullmatch(_NUMBER, tokens[at]):
                numbers.append(_number(tokens[at]))
            elif (code := _bearing_code(tokens[at])).partition("-")[0] in _BORES:
                found["code"] = code
            else:
                sure = False
            at += 1
    return _finish(found, numbers, inch, sure)


def _finish(found: dict, numbers: list[float], inch: bool, sure: bool):
    hex_ = found.pop("hex", False)
    # A bearing's number alone ("608") is the bearing.
    if sure and not (found or hex_) and len(numbers) == 1 and f"{numbers[0]:g}" in _BORES:
        found["code"] = f"{numbers.pop():g}"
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
        category = found["category"] = "bearing"
        # "608 bearing": the number is the code
        if "code" not in found and numbers and f"{numbers[0]:g}" in _BORES:
            found["code"] = f"{numbers.pop(0):g}"
        base, shield, _ = found.get("code", "").partition("-")
        if sizes := _BORES.get(base):
            found |= dict(zip(("bore", "outside_diameter", "width"), sizes, strict=True))
            if shield:
                found["width"] = SHIELDED_WIDTH.get(base, found["width"])
    if category == "magnet":
        keys = ("diameter", "thickness")
        if found.get("shape") == "block":
            keys = ("length", "width", "thickness")
    else:
        keys = _SIZES.get(category, ())
    for key, value in zip(keys, numbers, strict=False):
        found[key] = round(value * 25.4, 4) if inch else value
    sure = sure and category is not None and len(numbers) == len(keys)
    needs = {"screw": ("head", "thread"), "nut": ("thread",), "washer": ("thread",)}
    needs |= {"insert": ("thread",), "standoff": ("thread", "ends")}
    needs |= {"threaded_rod": ("thread",), "bearing": ("code", "bore")}
    sure = sure and all(k in found for k in needs.get(category, ()))
    extra = {"thread"} - set(needs.get(category, ()))
    sure = sure and not (extra & set(found))
    return (dict(found) if sure else None), found

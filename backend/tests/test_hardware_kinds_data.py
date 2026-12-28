"""``data/hardware_kinds.json`` against the code: the same part has the same key,
name, standard and drawn shape whether the app or the data builds it."""

from __future__ import annotations

import itertools
import json
import re

import pytest

from app.schemas.hardware import HardwareEntryIn
from app.services import hardware, hardware_shapes
from app.services.hardware_import.kinds import app_kinds

_THREADS = [
    "M2", "M2.5", "M3", "m 3 x 0.50", "M3x0.35", "M4", "M5", "M6", "M8", "M10", "M12",
    "M16", "ST2.2", "4-40", "#8-32", "1/4-20",
]  # fmt: skip
_EXTRA = [{}, {"material": "steel  A2"}, {"material": "Brass", "finish": "black|x"}]
_LENGTHS = [4, 4.7625, 8.0, 12.5, 30, 38.1]


def _mix(**axes):
    return [dict(zip(axes, v, strict=True)) for v in itertools.product(*axes.values())]


_SAMPLES = {
    "screw": _mix(head=["socket", "button", "countersunk", "pan", "hex", "set"], thread=_THREADS,
                  length=_LENGTHS, self_tapping=[False, True], drive=[None, "torx"]),
    "nut": _mix(style=["hex", "lock", "square", "square_thin", "flange", "t_slot"],
                thread=_THREADS),
    "washer": _mix(style=["flat", "large", "spring"], thread=_THREADS),
    "insert": _mix(thread=_THREADS, length=[4, 5.7, 6.35], outside_diameter=[4.6, 9, 9.525]),
    "standoff": _mix(ends=["male_female", "female_female"], thread=_THREADS, length=[3, 19.05]),
    "magnet": _mix(shape=["disc"], diameter=[6, 10.5], thickness=[2], grade=[None, "N42"])
    + _mix(shape=["block"], length=[10, 20], width=[15], thickness=[3]),
    "bearing": [
        {"code": c, "bore": 8, "outside_diameter": 22, "width": 7}
        for c in ("608", "608 2rs", "6082RS", "mr 105", "6002RS")
    ],
    "custom": [
        {"kind": "Clip"},
        {"kind": "Hinge", "label": "Left  one", "size": (10, 5, 2.5)},
        {"kind": "Foot", "fields": {"Force N": 3, "Colour": "Red"}},
    ],
}  # fmt: skip


@pytest.mark.parametrize("category", _SAMPLES)
def test_the_data_builds_what_the_app_builds(category):
    kind = app_kinds()[category]
    wrong = []
    for sample, extra in itertools.product(_SAMPLES[category], _EXTRA):
        spec = {k: v for k, v in (sample | extra).items() if v is not None}
        body = {"spec": {"category": category, **spec}}
        app = hardware.build(HardwareEntryIn.model_validate(body).spec)
        values = kind.read(spec)
        key = app["key"]
        if category == "custom" and kind.key(values) != key:  # 10.0 inside lists is 10
            key = re.sub(r"(\d)\.0\b", r"\1", key)
        shape = hardware_shapes.shape(category, app["spec"])
        solids = [s.model_dump() for s in shape.solids] if shape else None
        for s in solids or []:  # a point written twice in a row is one point
            if "profile" in s:
                p = s["profile"]
                s["profile"] = [x for i, x in enumerate(p) if i == 0 or x != p[i - 1]]
        made = kind.shape(values)
        for what, ours, theirs in (
            ("key", key, kind.key(values)),
            # "steel  A2" is kept as typed by the app; the format has one space
            ("name", " ".join(app["name"].split()), kind.name(values)),
            ("standard", app["standard"], kind.standard(values)),
            ("shape", json.dumps(solids), json.dumps(made and made["solids"])),
        ):
            if ours != theirs:
                wrong.append((what, ours, theirs))
    assert not wrong, wrong[:3]


@pytest.mark.parametrize("drive", ["hex", "torx", "phillips", "pozidriv", "slotted"])
@pytest.mark.parametrize("head", ["countersunk", "pan"])
def test_the_data_goes_by_the_drive_as_the_app_does(head, drive):
    spec = {"head": head, "thread": "M4", "length": 10, "drive": drive}
    body = {"spec": {"category": "screw", **spec}}
    app = hardware.build(HardwareEntryIn.model_validate(body).spec)
    kind = app_kinds()["screw"]
    values = kind.read(spec)
    assert kind.standard(values) == app["standard"]
    ours = hardware_shapes.shape("screw", app["spec"]).solids[0].model_dump()["profile"]
    theirs = kind.shape(values)["solids"][0]["profile"]
    assert max(r for r, _ in theirs) == pytest.approx(max(r for r, _ in ours))


# kinds and heads the app's own forms do not build: they must be drawn and named
_NEWER = [
    ("screw", {"head": h, "thread": "M4", "length": 10})
    for h in ("cheese", "low_profile", "flange", "button_flange", "thumb")
] + [
    ("screw", {"head": "shoulder", "thread": "M4", "length": 8, "shoulder_diameter": 5,
               "shoulder_length": 10}),
    ("insert", {"style": "wood", "thread": "M6", "length": 13, "outside_diameter": 10}),
    ("threaded_rod", {"thread": "M8", "length": 1000}),
    ("pin", {"diameter": 3, "length": 16}),
    ("spring", {"outside_diameter": 8, "wire": 0.8, "length": 20, "rate": 1.2}),
    ("o_ring", {"inside_diameter": 10, "section": 2, "material": "NBR"}),
    ("rivet", {"head": "dome", "diameter": 3.2, "length": 8}),
    ("spacer", {"inside_diameter": 3.2, "outside_diameter": 6, "length": 10}),
]  # fmt: skip


@pytest.mark.parametrize("category,spec", _NEWER)
def test_newer_kinds_are_named_and_drawn(category, spec):
    kind = app_kinds()[category]
    values = kind.read(spec)
    assert kind.shape(values), values
    assert "?" not in kind.name(values) and kind.key(values).startswith(f"{category}|")

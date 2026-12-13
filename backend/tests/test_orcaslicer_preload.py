"""orca_preload (docker/orcaslicer/root/app): spec validation + conf rewrite against a
fixture profile tree and a conf shaped like the production OrcaSlicer.conf."""

import importlib.util
import json
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "docker/orcaslicer/root/app/orca_preload.py"
A1M4 = "Bambu Lab A1 mini 0.4 nozzle"
A1M_COMPAT = [A1M4, "Bambu Lab A1 mini 0.6 nozzle"]


@pytest.fixture
def op():
    spec = importlib.util.spec_from_file_location("orca_preload", SRC)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _w(d: Path, **j) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{j['name']}.json").write_text(json.dumps(j))


@pytest.fixture
def tree(tmp_path):
    bbl, user = tmp_path / "BBL", tmp_path / "user"
    m, f = bbl / "machine", bbl / "filament"
    _w(m, name="fdm_a1m", instantiation="false", printer_model="Bambu Lab A1 mini")
    _w(m, name=A1M4, inherits="fdm_a1m", instantiation="true")
    _w(m, name="Bambu Lab A1 mini 0.2 nozzle", inherits="fdm_a1m", instantiation="true")
    _w(f, name="Generic PLA @base", filament_id="GFL99", instantiation="false")
    _w(
        f,
        name="Generic PLA @BBL A1M",
        inherits="Generic PLA @base",
        instantiation="true",
        compatible_printers=A1M_COMPAT,
    )
    _w(
        f,
        name="Generic PLA @BBL A1M 0.2 nozzle",
        inherits="Generic PLA @base",
        instantiation="true",
        compatible_printers=["Bambu Lab A1 mini 0.2 nozzle"],
    )
    _w(
        f,
        name="Generic PLA",
        inherits="Generic PLA @base",
        instantiation="true",
        compatible_printers=["Bambu Lab X1 0.4 nozzle"],
    )
    _w(f, name="Bambu PLA Basic @base", filament_id="GFA00", instantiation="false")
    _w(
        f,
        name="Bambu PLA Basic @BBL A1M",
        inherits="Bambu PLA Basic @base",
        instantiation="true",
        compatible_printers=A1M_COMPAT,
    )
    _w(
        f,
        name="Generic PETG @BBL A1M",
        inherits="Generic PETG @base",
        instantiation="true",
        compatible_printers=A1M_COMPAT,
    )
    _w(f, name="Generic PETG @base", filament_id="GFG99", instantiation="false")
    return bbl, user


def conf() -> dict:
    """Shaped like the production conf: several machines, 5 filaments, flush data."""
    return {
        "app": {"version": "2.4.2"},
        "models": [{"model": "Bambu Lab A1 mini", "nozzle_diameter": "0.2;0.4", "vendor": "BBL"}],
        "filaments": ["Generic PLA @BBL A1M"],
        "presets": {"filaments": None, "machine": "Bambu Lab X1 Carbon 0.4 nozzle"},
        "orca_presets": [
            {"machine": "Bambu Lab X1 Carbon 0.4 nozzle", "filament": "Generic PLA"},
            {
                "machine": A1M4,
                "process": "0.20mm Standard @BBL A1M",
                "curr_bed_type": "3",
                "extruder_ams_count": "1#0|4#0,1#0|4#0",
                "filament": "Elegoo PLA+ @System",
                "filament_01": "Elegoo PLA+ @System",
                "filament_02": "Elegoo PLA+ @System",
                "filament_colors": "#000000,#FFFFFF,#FF0000",
                "filament_multi_colors": "#000000,#FFFFFF,#FF0000",
                "filament_color_types": "1,1,1",
                "flush_multiplier": "1.000000",
                "flush_volumes_matrix": "0|1|1|0|1|1|0|1|1",
                "flush_volumes_vector": "140|140|140|140|140|140",
            },
        ],
    }


def spec(*slots, model="A1 mini", nozzle=0.4) -> dict:
    return {"printer_model": model, "nozzle_mm": nozzle, "slots": list(slots)}


def slot(n, color, idx="GFL99", mat="PLA") -> dict:
    return {"slot": n, "tray_info_idx": idx, "material": mat, "color": color}


def test_validate_spec_sanitises(op) -> None:
    ok = op.validate_spec(
        spec(
            slot(1, "#ffffff"),
            slot(0, "#161616"),
            slot(2, None, mat=""),
            slot(3, "bad", "x!", "PLA"),
        )
    )
    assert [s["slot"] for s in ok["slots"]] == [0, 1, 3]  # ordered, empty tray dropped
    assert ok["slots"][1]["color"] == "#FFFFFF"
    assert ok["slots"][2] == {"slot": 3, "tray_info_idx": "", "material": "PLA", "color": None}


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "x",
        {},
        spec(),
        spec(slot(0, "#000000"), model="../../etc"),
        spec(slot(0, "#000000"), nozzle=0),
        spec(slot(0, "#000000"), nozzle=True),
        spec(slot(0, "#000000"), nozzle="0.4"),
        {"printer_model": "A1 mini", "nozzle_mm": 0.4, "slots": "x"},
        spec("nope"),
        spec({"slot": "0", "color": "#000000"}),
        spec(*[slot(i, "#000000") for i in range(17)]),
    ],
)
def test_validate_spec_rejects(op, bad) -> None:
    assert op.validate_spec(bad) is None


def test_apply_sets_machine_filaments_and_colors(op, tree) -> None:
    c = conf()
    s = op.validate_spec(spec(slot(0, "#161616"), slot(1, "#FFFFFF", "GFA00", "PLA")))
    assert op.apply(c, s, *tree) is True
    assert c["presets"]["machine"] == A1M4
    e = c["orca_presets"][1]
    assert e["filament"] == "Generic PLA @BBL A1M"
    assert e["filament_01"] == "Bambu PLA Basic @BBL A1M"
    assert "filament_02" not in e  # stale extra slot removed
    assert e["filament_colors"] == e["filament_multi_colors"] == "#161616,#FFFFFF"
    assert e["filament_color_types"] == "1,1"
    assert e["process"] == "0.20mm Standard @BBL A1M" and e["extruder_ams_count"]
    assert "flush_volumes_matrix" not in e and "flush_volumes_vector" not in e  # count changed
    assert c["orca_presets"][0] == conf()["orca_presets"][0]  # other machines untouched
    assert "Bambu PLA Basic @BBL A1M" in c["filaments"]  # made visible


def test_apply_keeps_flush_data_when_colors_same(op, tree) -> None:
    c = conf()
    s = op.validate_spec(spec(slot(0, "#000000"), slot(1, "#FFFFFF"), slot(2, "#FF0000")))
    assert op.apply(c, s, *tree)
    assert c["orca_presets"][1]["flush_volumes_matrix"] == "0|1|1|0|1|1|0|1|1"


def test_apply_drops_flush_data_when_colors_change(op, tree) -> None:
    c = conf()
    s = op.validate_spec(spec(slot(0, "#111111"), slot(1, "#222222"), slot(2, "#333333")))
    assert op.apply(c, s, *tree)
    assert "flush_volumes_matrix" not in c["orca_presets"][1]


def test_apply_prefers_machine_compatible_preset(op, tree) -> None:
    c = conf()
    assert op.apply(
        c, op.validate_spec(spec(slot(0, "#111111"), nozzle=0.2, model="A1 mini")), *tree
    )
    e = next(e for e in c["orca_presets"] if e["machine"] == "Bambu Lab A1 mini 0.2 nozzle")
    assert e["filament"] == "Generic PLA @BBL A1M 0.2 nozzle"  # created entry, 0.2 variant
    assert c["models"][0]["nozzle_diameter"] == "0.2;0.4"
    assert c["presets"]["machine"] == "Bambu Lab A1 mini 0.2 nozzle"


def test_apply_falls_back_to_generic_by_material(op, tree) -> None:
    c = conf()
    s = op.validate_spec(spec(slot(0, "#111111", "UNKNOWN9", "PETG")))
    assert op.apply(c, s, *tree)
    assert c["orca_presets"][1]["filament"] == "Generic PETG @BBL A1M"


def test_apply_user_preset_wins(op, tree) -> None:
    bbl, user = tree
    _w(user / "filament", name="My PLA", inherits="Generic PLA @BBL A1M")
    c = conf()
    assert op.apply(c, op.validate_spec(spec(slot(0, "#111111"))), bbl, user)
    assert c["orca_presets"][1]["filament"] == "My PLA"


def test_apply_adds_model_and_nozzle(op, tree) -> None:
    c = conf()
    c["models"] = []
    assert op.apply(c, op.validate_spec(spec(slot(0, "#111111"))), *tree)
    assert c["models"] == [
        {"model": "Bambu Lab A1 mini", "nozzle_diameter": "0.4", "vendor": "BBL"}
    ]


@pytest.mark.parametrize(
    "bad",
    [
        spec(slot(0, "#111111"), model="Nonexistent"),
        spec(slot(0, "#111111"), nozzle=0.9),
        spec(slot(0, "#111111", "ZZZ", "Mystery")),  # no slot resolves
    ],
)
def test_apply_unresolvable_leaves_conf_untouched(op, tree, bad) -> None:
    c = conf()
    assert op.apply(c, op.validate_spec(bad), *tree) is False
    assert c == conf()


def test_apply_missing_profile_dirs(op, tmp_path) -> None:
    c = conf()
    assert (
        op.apply(
            c, op.validate_spec(spec(slot(0, "#111111"))), str(tmp_path / "x"), str(tmp_path / "y")
        )
        is False
    )
    assert c == conf()


def test_apply_drops_only_the_unresolvable_slot(op, tree) -> None:
    c = conf()
    s = op.validate_spec(
        spec(slot(0, "#111111"), slot(1, "#222222", "ZZZ", "Mystery"), slot(2, "#333333"))
    )
    assert op.apply(c, s, *tree) is True
    e = c["orca_presets"][1]
    assert e["filament"] == e["filament_01"] == "Generic PLA @BBL A1M"
    assert "filament_02" not in e
    assert e["filament_colors"] == "#111111,#333333"

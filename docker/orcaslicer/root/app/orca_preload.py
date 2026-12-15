"""Preload a printer's loaded filaments into OrcaSlicer.conf (stdlib only).

The api sends ``{"printer_model", "nozzle_mm", "slots": [{"slot", "tray_info_idx",
"material", "color"}]}`` with /open. ``validate_spec`` sanitises it (the launcher runs as
root and the body is untrusted); ``apply`` rewrites an already-parsed conf dict while Orca
is stopped: the printer preset, and that machine's ``orca_presets`` entry (filament,
filament_01.., colours). Presets are matched by ``filament_id`` (following ``inherits``) and
``compatible_printers``, falling back to the generic preset for the material. Slots with no
usable preset are dropped; if none resolve the conf is left untouched (``apply`` returns False).
"""

import json
import os
import re

BBL_DIR = "/opt/orcaslicer/resources/profiles/BBL"
USER_DIR = "/config/.config/OrcaSlicer/user/default"
MAX_SLOTS = 16
DEFAULT_COLOR = "#26A69A"  # Orca's own placeholder
_IDX = re.compile(r"^[A-Za-z0-9_.-]{1,16}$")
_MATERIAL = re.compile(r"^[A-Za-z0-9+_. -]{1,24}$")
_BRAND = re.compile(r"^[A-Za-z0-9+_.()/ -]{1,64}$")
_PRESET = re.compile(r"^[^\x00-\x1f\x7f]{1,128}$")
_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_MODEL = re.compile(r"^[A-Za-z0-9 +_.-]{1,48}$")
_FILAMENT_KEY = re.compile(r"^filament_\d\d$")


def validate_spec(raw) -> dict | None:
    """The sanitised spec, or None when absent/invalid/empty."""
    if not isinstance(raw, dict):
        return None
    model, nozzle, slots = raw.get("printer_model"), raw.get("nozzle_mm"), raw.get("slots")
    if not isinstance(model, str) or not _MODEL.match(model.strip()):
        return None
    if isinstance(nozzle, bool) or not isinstance(nozzle, (int, float)) or not 0.1 <= nozzle <= 2:
        return None
    if not isinstance(slots, list) or not 1 <= len(slots) <= 64:
        return None
    clean = []
    for s in slots:
        if not isinstance(s, dict):
            return None
        slot = s.get("slot")
        if isinstance(slot, bool) or not isinstance(slot, int):
            return None
        preset = s.get("orca_preset")
        preset = preset.strip() if isinstance(preset, str) and _PRESET.match(preset.strip()) else ""
        idx, mat, color = s.get("tray_info_idx"), s.get("material"), s.get("color")
        idx = idx if isinstance(idx, str) and _IDX.match(idx) else ""
        mat = mat if isinstance(mat, str) and _MATERIAL.match(mat) else ""
        color = color.upper() if isinstance(color, str) and _COLOR.match(color) else None
        brand = s.get("sub_brand")
        brand = brand.strip() if isinstance(brand, str) and _BRAND.match(brand.strip()) else ""
        if mat or color:  # an empty tray has neither
            entry = {"slot": slot, "tray_info_idx": idx, "material": mat, "color": color}
            if brand:
                entry["sub_brand"] = brand
            if preset:
                entry["orca_preset"] = preset
            clean.append(entry)
    clean.sort(key=lambda s: s["slot"])
    if not clean or len(clean) > MAX_SLOTS:
        return None
    return {"printer_model": model.strip(), "nozzle_mm": float(nozzle), "slots": clean}


def _scan(directory: str, user: bool) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return out
    for fn in names:
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(directory, fn), encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("name"), str):
            d["_user"] = user
            out[d["name"]] = d
    return out


def _chain(name: str, profiles: dict[str, dict]):
    seen: set[str] = set()
    while name in profiles and name not in seen:
        seen.add(name)
        yield profiles[name]
        inh = profiles[name].get("inherits")
        if not isinstance(inh, str):
            return
        name = inh


def _inherited(name: str, profiles: dict[str, dict], key: str):
    for d in _chain(name, profiles):
        if key in d:
            return d[key]
    return None


def _compatible(name: str, profiles: dict[str, dict], machine: str) -> bool:
    cp = _inherited(name, profiles, "compatible_printers")
    return not cp or machine in cp  # empty/absent = every printer


def resolve_machine(model: str, nozzle: float, machines: dict[str, dict]) -> tuple[str, str] | None:
    """(machine preset name, its printer_model) for a printer model + nozzle, or None."""
    base = model.removeprefix("Bambu Lab ").strip()
    name = f"Bambu Lab {base} {nozzle:g} nozzle"
    d = machines.get(name)
    if d is None or d.get("instantiation") == "false":
        return None
    pm = _inherited(name, machines, "printer_model")
    return name, pm if isinstance(pm, str) and pm else f"Bambu Lab {base}"


def _norm(name: str) -> str:
    """A preset name without its ``@printer`` suffix, lower-cased and single-spaced."""
    return " ".join(name.split(" @")[0].lower().split())


def pick_filament(slot: dict, machine: str, profiles: dict[str, dict]) -> str | None:
    """Best preset for a tray: same ``filament_id`` and compatible, else a preset named like the
    tray's sub-brand, else the generic one for its material (variants such as PETG-CF kept)."""
    usable = [
        n
        for n, d in profiles.items()
        if d.get("instantiation") != "false" and _compatible(n, profiles, machine)
    ]
    exact = slot.get("orca_preset")
    if exact and exact in usable:
        return exact
    idx = slot["tray_info_idx"]
    cands = [n for n in usable if idx and _inherited(n, profiles, "filament_id") == idx]
    brand = _norm(slot.get("sub_brand") or "")
    if not cands and brand:
        cands = [n for n in usable if _norm(n) == brand]
    material = slot["material"]
    if not cands and material:
        for mat in dict.fromkeys([material, re.split(r"[-+ ]", material)[0]]):
            generic = re.compile(rf"^Generic {re.escape(mat)}( @.*)?$", re.IGNORECASE)
            cands = [n for n in usable if generic.match(n)]
            if cands:
                break
    if not cands:
        return None
    return min(cands, key=lambda n: (not profiles[n]["_user"], len(n), n))


def apply(conf: dict, spec: dict, bbl_dir: str = BBL_DIR, user_dir: str = USER_DIR) -> bool:
    """Write the spec into ``conf`` in place. False (conf untouched) if it can't be resolved."""
    machines = _scan(os.path.join(bbl_dir, "machine"), False)
    found = resolve_machine(spec["printer_model"], spec["nozzle_mm"], machines)
    if found is None:
        return False
    machine, printer_model = found
    filaments = _scan(os.path.join(bbl_dir, "filament"), False)
    filaments.update(_scan(os.path.join(user_dir, "filament"), True))
    # A slot that can't be resolved is dropped; the rest still apply (none: leave the conf).
    resolved = [(s, pick_filament(s, machine, filaments)) for s in spec["slots"]]
    resolved = [(s, n) for s, n in resolved if n is not None]
    if not resolved:
        return False
    slots = [s for s, _ in resolved]
    names: list[str] = [n for _, n in resolved]  # type: ignore[misc]

    entries = conf.get("orca_presets")
    if not isinstance(entries, list):
        entries = conf["orca_presets"] = []
    entry = next((e for e in entries if isinstance(e, dict) and e.get("machine") == machine), None)
    if entry is None:
        entry = {
            "curr_bed_type": "3",
            "extruder_ams_count": "1#0|4#0,1#0|4#0",
            "machine": machine,
        }
        entries.append(entry)
    old_colors = str(entry.get("filament_colors", ""))
    for k in [k for k in entry if _FILAMENT_KEY.match(k)]:
        del entry[k]
    entry["filament"] = names[0]
    for i, n in enumerate(names[1:], 1):
        entry[f"filament_{i:02d}"] = n
    colors = ",".join(s["color"] or DEFAULT_COLOR for s in slots)
    entry["filament_colors"] = colors
    entry["filament_multi_colors"] = colors
    entry["filament_color_types"] = ",".join("1" for _ in names)
    if old_colors != colors:  # Orca recomputes the purge volumes for the new filaments
        entry.pop("flush_volumes_matrix", None)
        entry.pop("flush_volumes_vector", None)

    conf.setdefault("presets", {})["machine"] = machine
    # A preset that is not installed is invisible in Orca: make the printer and filaments visible.
    models = conf.get("models")
    if not isinstance(models, list):
        models = conf["models"] = []
    nozzle = f"{spec['nozzle_mm']:g}"
    m = next((m for m in models if isinstance(m, dict) and m.get("model") == printer_model), None)
    if m is None:
        models.append({"model": printer_model, "nozzle_diameter": nozzle, "vendor": "BBL"})
    else:
        have = [x for x in str(m.get("nozzle_diameter", "")).split(";") if x]
        if nozzle not in have:
            m["nozzle_diameter"] = ";".join(sorted({*have, nozzle}, key=float))
    installed = conf.get("filaments")
    if not isinstance(installed, list):
        installed = conf["filaments"] = []
    for n in names:
        if n not in installed:
            installed.append(n)
    return True


def _first(v):
    """Orca stores most filament values as one-element lists of strings."""
    if isinstance(v, list):
        v = v[0] if v else None
    return v if isinstance(v, str) and v else None


def _temp(v) -> int | None:
    try:
        return int(float(_first(v)))
    except (TypeError, ValueError):
        return None


def user_filaments(user_dir: str = USER_DIR, bbl_dir: str = BBL_DIR) -> list[dict]:
    """The user's own filament presets (not system ones), for the app's spool form:
    ``{name, filament_id, setting_id, inherits, filament_type, colour, nozzle_min, nozzle_max}``.
    ``filament_id`` is the one a spool stores as ``tray_info_idx`` (inherited from the parent
    preset when the user preset has none). Presets without an id are skipped."""
    profiles = _scan(os.path.join(bbl_dir, "filament"), False)  # system parents resolve inherits
    profiles.update(_scan(os.path.join(user_dir, "filament"), True))
    out = []
    for name in sorted(n for n, d in profiles.items() if d["_user"]):
        d = profiles[name]
        fid = _inherited(name, profiles, "filament_id")
        if not isinstance(fid, str) or not fid:
            continue
        out.append(
            {
                "name": name,
                "filament_id": fid,
                "setting_id": d.get("setting_id")
                if isinstance(d.get("setting_id"), str)
                else None,
                "inherits": d.get("inherits")
                if isinstance(d.get("inherits"), str)
                else None,
                "filament_type": _first(_inherited(name, profiles, "filament_type")),
                "colour": _first(_inherited(name, profiles, "default_filament_colour")),
                "nozzle_min": _temp(
                    _inherited(name, profiles, "nozzle_temperature_range_low")
                ),
                "nozzle_max": _temp(
                    _inherited(name, profiles, "nozzle_temperature_range_high")
                ),
            }
        )
    return out

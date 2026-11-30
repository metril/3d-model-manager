"""AMS hardware variants: detection (module name, ``info`` bits) and capabilities."""

from __future__ import annotations

# type -> (display model, slots, humidity, temperature, drying)
_CATALOG: dict[str, tuple[str, int, bool, bool, bool]] = {
    "ams": ("AMS", 4, True, True, False),
    "ams_lite": ("AMS Lite", 4, False, False, False),
    "ams_2_pro": ("AMS 2 Pro", 4, True, True, True),
    "ams_ht": ("AMS HT", 1, True, True, True),
}
_MODULE_PREFIX = {"ams": "ams", "ams_f1": "ams_lite", "n3f": "ams_2_pro", "n3s": "ams_ht"}
_INFO_BITS = {1: "ams", 2: "ams_lite", 3: "ams_2_pro", 4: "ams_ht"}
ALL_FEATURES = {"humidity": True, "temperature": True, "drying": True}


def type_from_module(name: str | None) -> str | None:
    """Module name (``ams/0``, ``ams_f1/0``, ``n3f/0``, ``n3s/128``) -> AMS type."""
    return _MODULE_PREFIX.get(str(name or "").split("/", 1)[0])


def detect_type(module_name: str | None, info: object, unit_id: int | None) -> str | None:
    """Module name first, then ``info`` bits 0-3, then id >= 128 (AMS HT)."""
    found = type_from_module(module_name)
    if found:
        return found
    try:
        found = _INFO_BITS.get(int(str(info), 16) & 0xF)
    except (TypeError, ValueError):
        found = None
    if found:
        return found
    return "ams_ht" if unit_id is not None and unit_id >= 128 else None


def describe(ams_type: str | None) -> dict:
    """``type``/``model``/``slots``/``features``; unknown -> all features true."""
    entry = _CATALOG.get(ams_type or "")
    if entry is None:
        return {"type": None, "model": None, "slots": None, "features": dict(ALL_FEATURES)}
    model, slots, hum, temp, dry = entry
    return {
        "type": ams_type,
        "model": model,
        "slots": slots,
        "features": {"humidity": hum, "temperature": temp, "drying": dry},
    }

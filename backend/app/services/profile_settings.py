"""Resolved settings view/edit for slicer profiles (E1): inheritance chain
(user -> parent -> system root), override writes, comparison."""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SlicerProfile
from app.models.enums import ProfileKind, ProfileSource
from app.services.profile_sections import KNOWN_KEYS, OTHER, section_for

# Identity/bookkeeping keys: not user-editable settings.
META_KEYS = frozenset(
    {"name", "inherits", "include", "from", "instantiation", "setting_id", "version", "type"}
)
_MAX_DEPTH = 16


def is_system(profile: SlicerProfile) -> bool:
    """Vendor/bundled presets are read-only; user-owned and cloud rows are editable."""
    if profile.source is ProfileSource.SYNCED:
        return True
    return profile.source is ProfileSource.IMPORT and profile.cloud_source is None


async def parent_chain(db: AsyncSession, profile: SlicerProfile) -> list[SlicerProfile]:
    """Ancestors nearest-first, following ``data['inherits']`` by (kind, name)."""
    chain: list[SlicerProfile] = []
    seen = {profile.id}
    cur = profile
    while len(chain) < _MAX_DEPTH:
        name = (cur.data or {}).get("inherits")
        if not name or not isinstance(name, str):
            break
        parent = (
            await db.execute(
                select(SlicerProfile).where(
                    SlicerProfile.kind == profile.kind, SlicerProfile.name == name
                )
            )
        ).scalar_one_or_none()
        if parent is None or parent.id in seen:
            break
        chain.append(parent)
        seen.add(parent.id)
        cur = parent
    return chain


def _settings_of(data: dict) -> dict:
    return {k: v for k, v in (data or {}).items() if k not in META_KEYS}


def flatten(layers_root_first: list[dict]) -> dict:
    out: dict = {}
    for layer in layers_root_first:
        out.update(_settings_of(layer))
    return out


def resolved_pair(profile: SlicerProfile, chain: list[SlicerProfile]) -> tuple[dict, dict | None]:
    """``(effective, parent_effective)``; parent is None when nothing is inherited."""
    parent_layers = [p.data for p in reversed(chain)]
    parent_eff = flatten(parent_layers) if chain else None
    return flatten([*parent_layers, profile.data]), parent_eff


def build_settings(profile: SlicerProfile, chain: list[SlicerProfile]) -> dict:
    effective, parent_eff = resolved_pair(profile, chain)
    own = _settings_of(profile.data)
    settings: dict[str, dict] = {}
    counts: dict[tuple[str, str], list[int]] = {}
    changed_count = 0
    for key, value in effective.items():
        if parent_eff is None:
            parent_value, inherited, changed = None, False, False
        elif key not in parent_eff:
            parent_value, inherited, changed = None, False, True
        else:
            parent_value = parent_eff[key]
            changed = value != parent_value
            inherited = key not in own or not changed
        tab, group = section_for(profile.kind, key)
        settings[key] = {
            "value": value,
            "parent_value": parent_value,
            "inherited": inherited,
            "changed": changed,
            "tab": tab,
            "group": group,
        }
        c = counts.setdefault((tab, group), [0, 0])
        c[0] += 1
        if changed:
            c[1] += 1
            changed_count += 1
    return {
        "settings": settings,
        "changed_count": changed_count,
        "section_counts": [
            {"tab": t, "group": g, "total": c[0], "changed": c[1]}
            for (t, g), c in sorted(counts.items(), key=lambda kv: kv[0] == OTHER)
        ],
    }


def _shape(v: Any) -> str:
    return "list" if isinstance(v, list) else "scalar"


def validate_edit(
    effective: dict, kind: ProfileKind, set_: dict[str, Any], reset: list[str]
) -> str | None:
    """Error message, or None. Keys must be known (resolved set or section map);
    value shape (list vs scalar) must match the existing Orca value."""
    known = KNOWN_KEYS[kind]
    for key, value in set_.items():
        if key in META_KEYS:
            return f"{key!r} is not an editable setting"
        if key not in effective and key not in known:
            return f"unknown setting {key!r}"
        if value is None or isinstance(value, dict):
            return f"{key!r}: value must be a string, number, bool or list"
        if key in effective and _shape(effective[key]) != _shape(value):
            return f"{key!r}: expected a {_shape(effective[key])} value"
    for key in reset:
        if key in META_KEYS or (key not in effective and key not in known):
            return f"unknown setting {key!r}"
    return None


def apply_edit(data: dict, parent_eff: dict | None, set_: dict[str, Any], reset: list[str]) -> dict:
    """New ``data`` with overrides applied. Reset = fall back to the parent's
    value (kept explicit so flat-stored profiles stay complete) or drop the key
    when the parent lacks it. ``compatible_printers: []`` is a real value
    (all printers), never treated as absent."""
    out = dict(data)
    for key in reset:
        if parent_eff is not None and key in parent_eff:
            out[key] = copy.deepcopy(parent_eff[key])
        else:
            out.pop(key, None)
    for key, value in set_.items():
        out[key] = copy.deepcopy(value)
    return out


def compare(profiles: list[tuple[SlicerProfile, dict]]) -> list[dict]:
    """Rows over the union of keys; ``values`` maps profile id -> value (None = absent)."""
    keys: dict[str, None] = {}
    for _p, eff in profiles:
        keys.update(dict.fromkeys(eff))
    rows = []
    for key in keys:
        values = {p.id: eff.get(key) for p, eff in profiles}
        vals = list(values.values())
        all_equal = all(key in eff for _p, eff in profiles) and all(v == vals[0] for v in vals)
        tab, group = section_for(profiles[0][0].kind, key)
        rows.append(
            {"key": key, "tab": tab, "group": group, "values": values, "all_equal": all_equal}
        )
    return rows

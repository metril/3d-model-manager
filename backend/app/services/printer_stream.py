"""Pure helpers for the live ``printer.status`` / ``printer.delta`` SSE events.

The status is built once per change by printerd's ``StatusPublisher``
(``app.services.status_publisher``); SSE connections only relay. This module
holds the shared RFC 7386 merge-patch helpers and the state fingerprint.
"""

from __future__ import annotations

import hashlib
import json

from app.schemas.printers import status_from_state
from app.services.printer_status import normalize_status

VOLATILE = frozenset({"last_report_at"})


def _strip(v):
    if isinstance(v, dict):
        return {k: _strip(x) for k, x in v.items() if x is not None}
    return v


def comparable(doc: dict) -> dict:
    return _strip({k: v for k, v in doc.items() if k not in VOLATILE})


def merge_patch_diff(a, b):
    """RFC 7386 patch turning ``a`` into ``b`` (dicts recurse, anything else
    -- lists included -- is replaced whole, removed keys are ``None``)."""
    patch: dict = {}
    for k in a.keys() - b.keys():
        patch[k] = None
    for k, bv in b.items():
        if k not in a:
            patch[k] = bv
        elif a[k] != bv:
            av = a[k]
            patch[k] = (
                merge_patch_diff(av, bv) if isinstance(av, dict) and isinstance(bv, dict) else bv
            )
    return patch


def apply_merge_patch(target, patch):
    if not isinstance(patch, dict):
        return patch
    out = dict(target) if isinstance(target, dict) else {}
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = apply_merge_patch(out.get(k), v)
    return out


def fingerprint(state: dict | None) -> str:
    """Hash of the normalized (rounded/sorted) state-derived fields, so
    jitter/reorders/volatile fields don't force a DB overlay rebuild."""
    if state is None:
        return "-"
    doc = normalize_status(status_from_state(state)).model_dump(mode="json", exclude=set(VOLATILE))
    return hashlib.sha1(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()

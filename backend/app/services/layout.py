"""Library storage layout: slugs, revision directory names, and the
model-level ``.3dmm.json`` sidecar (SPEC "Storage layer", "Path layout").

Kept free of DB access -- slug *uniqueness* (which needs a DB round trip)
lives in ``app.services.library``; this module only computes the
deterministic strings the SPEC layout is built from, plus the small
synchronous sidecar write (called via ``anyio.to_thread.run_sync`` by
callers, per ``app.storage.base``'s threading rule).
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Iterable
from pathlib import Path

from blake3 import blake3
from slugify import slugify

from app.models.enums import BlobFormat, BlobKind
from app.storage.base import StorageBackend
from app.storage.errors import StorageKeyExists, StorageKeyNotFound

# Sidecar filename, per SPEC "Path layout": `<slug>/.3dmm.json`.
log = logging.getLogger(__name__)

SIDECAR_NAME = ".3dmm.json"

# Prefix used for internally-generated snapshot files (currently just the
# cover-image snapshot -- R13a review fix): these live in the revision's
# file tree (so they upload/store through the normal ingest pipeline) but
# are NOT user content, so every user-facing file listing/export/aggregate
# must exclude them via `is_snapshot_path` below.
SNAPSHOT_PREFIX = "_snapshots/"


def is_snapshot_path(rel_path: str) -> bool:
    """Whether ``rel_path`` is an internal snapshot file (``SNAPSHOT_PREFIX``)
    that must be excluded from file listings, zip export, storage totals,
    and the gallery cover fallback (R13a review fix)."""
    return rel_path.startswith(SNAPSHOT_PREFIX)


def slug_for(name: str) -> str:
    """Base slug candidate for a model name (before uniquification)."""
    return slugify(name) or "model"


def revision_dir_name(number: int, name: str | None) -> str:
    """Directory name for a revision, e.g. ``rev-003_added-drain-holes``.

    Falls back to the literal ``rev`` suffix when ``name`` is absent or
    slugifies to nothing (SPEC Task 5: "dir_name rev-{n:03d}_{slugified-
    name-or-'rev'}").
    """
    suffix = slugify(name) if name else ""
    return f"rev-{number:03d}_{suffix or 'rev'}"


def revision_dir_key(slug: str, dir_name: str) -> str:
    """Storage key for a revision's directory."""
    return f"{slug}/{dir_name}"


def file_key(slug: str, dir_name: str, rel_path: str) -> str:
    """Storage key for a file within a revision's directory."""
    return f"{slug}/{dir_name}/{rel_path}"


def sidecar_key(slug: str) -> str:
    """Storage key for a model's ``.3dmm.json`` sidecar."""
    return f"{slug}/{SIDECAR_NAME}"


def sidecar_content(model_id: int, slug: str, name: str) -> dict[str, object]:
    """The sidecar's JSON body (SPEC: ``{model_id, slug, name}``)."""
    return {"model_id": model_id, "slug": slug, "name": name}


def object_matches(backend: StorageBackend, key: str, blob_hash: str) -> bool:
    """Whether ``key`` holds exactly the bytes named by ``blob_hash``. Reads
    the whole object; synchronous."""
    try:
        if not backend.exists(key):
            return False
    except OSError:  # e.g. a name too long to have ever been stored
        return False
    hasher = blake3()
    for chunk in backend.read(key):
        hasher.update(chunk)
    return hasher.hexdigest() == blob_hash


def is_occupied(backend: StorageBackend, key: str) -> bool:
    """Whether storage already holds a file at or under ``key``. Raises when it
    cannot look (``StorageNotConnected``): unknown is not free."""
    return backend.exists(key) or next(iter(backend.walk(key)), None) is not None


def free_name(backends: Iterable[StorageBackend], prefix: str, name: str) -> str:
    """``name``, or ``name-2``, ``-3``... : the first that is unused under
    ``prefix`` on every backend. Synchronous."""
    backends = list(backends)
    candidate, n = name, 1
    while any(is_occupied(be, f"{prefix}{candidate}") for be in backends):
        n += 1
        candidate = f"{name}-{n}"
    return candidate


def write_sidecar(backend: StorageBackend, model_id: int, slug: str, name: str) -> None:
    """Write the ``.3dmm.json`` sidecar for a model. Synchronous -- call via
    ``anyio.to_thread.run_sync``.
    """
    from app.services import pending_deletes  # local: it imports this module

    key = sidecar_key(slug)
    if pending_deletes.sidecar_shared(key):
        log.warning("sidecar of %s not written: another stored file may be there", slug)
        return
    payload = json.dumps(sidecar_content(model_id, slug, name)).encode()
    if not backend.exists(key):
        with contextlib.suppress(StorageKeyExists):
            backend.write_new(key, [payload])
    elif sidecar_owner(backend, slug) == model_id:
        backend.write(key, [payload])
    else:
        log.warning("sidecar of %s not written: the one there is not this model's", slug)


def sidecar_owner(backend: StorageBackend, slug: str) -> int | None:
    """The model id in the sidecar at ``slug``; None when it cannot be told."""
    try:
        return json.loads(b"".join(backend.read(sidecar_key(slug))))["model_id"]
    except (ValueError, KeyError, TypeError, StorageKeyNotFound):
        return None


def classify_blob(rel_path: str, path: Path | str) -> tuple[BlobKind, BlobFormat]:
    """``infer_blob_kind_format`` plus a content sniff: a ``.3mf`` that holds
    ``Metadata/plate_N.gcode`` is a sliced file whatever its name says."""
    kind, format_ = infer_blob_kind_format(rel_path)
    if format_ is BlobFormat.THREEMF:
        from app.printers.gcode3mf import sniff_gcode_3mf

        if sniff_gcode_3mf(path):
            return BlobKind.SLICED, BlobFormat.GCODE_3MF
    return kind, format_


def learn_format(blob, kind: BlobKind, format_: BlobFormat) -> None:
    """A blob first seen under a name that said nothing takes what a later name
    says, so that it gets its views. A known format is never changed."""
    if blob.format == BlobFormat.OTHER and format_ != BlobFormat.OTHER:
        blob.kind, blob.format = kind, format_


def infer_blob_kind_format(rel_path: str) -> tuple[BlobKind, BlobFormat]:
    """Infer ``(kind, format)`` from an upload's ``rel_path`` extension
    (SPEC ``blobs`` enums; Task 6 interface decision).

    Sliced ``.gcode.3mf`` is matched BEFORE plain ``.3mf`` since it's a
    double extension that would otherwise also match the ``.3mf`` check.
    Matching is case-insensitive; anything unrecognized falls back to
    ``other``/``other``.
    """
    lower = rel_path.lower()
    if lower.endswith(".gcode.3mf"):
        return BlobKind.SLICED, BlobFormat.GCODE_3MF
    if lower.endswith(".3mf"):
        return BlobKind.MESH, BlobFormat.THREEMF
    if lower.endswith(".stl"):
        return BlobKind.MESH, BlobFormat.STL
    if lower.endswith(".obj"):
        return BlobKind.MESH, BlobFormat.OBJ
    if lower.endswith((".step", ".stp")):
        return BlobKind.CAD, BlobFormat.STEP
    if lower.endswith((".iges", ".igs")):
        return BlobKind.CAD, BlobFormat.IGES
    if lower.endswith(".gcode"):
        return BlobKind.GCODE, BlobFormat.GCODE
    if lower.endswith(".png"):
        return BlobKind.IMAGE, BlobFormat.PNG
    if lower.endswith((".jpg", ".jpeg")):
        return BlobKind.IMAGE, BlobFormat.JPG
    if lower.endswith(".webp"):
        return BlobKind.IMAGE, BlobFormat.WEBP
    if lower.endswith(".pdf"):
        return BlobKind.DOC, BlobFormat.PDF
    if lower.endswith(".md"):
        return BlobKind.DOC, BlobFormat.MD
    if lower.endswith(".txt"):
        return BlobKind.DOC, BlobFormat.TXT
    if lower.endswith(".docx"):
        return BlobKind.DOC, BlobFormat.DOCX
    return BlobKind.OTHER, BlobFormat.OTHER

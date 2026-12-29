"""Archive source attachments: the editable project behind a print.

Two slots per archive -- ``source`` (slicer project / CAD export: 3MF, STEP,
...) and ``f3d`` (Fusion or any other native CAD file). Bytes live in the
archive blob store (content-addressed sha256), independent of the library, so
a later model purge never breaks an archive. When the archive's file came from
a library model the source is linked automatically (:func:`link_from_model`),
skipping trashed models. Sync: callers are the archive worker and, via a
thread, the API.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import File, Model, PrintArchive, PrintJob
from app.models.enums import BlobFormat, BlobKind
from app.models.library import Blob, PrintQueueEntry, Revision
from app.models.slicing import SliceJob
from app.services.archive import _ensure_blob, archive_path
from app.services.archive_blobs import blob_ext, release_blobs, unlink_all
from app.services.derivatives import publish_bytes, publish_file
from app.services.mcp_guard import deny_over_mcp
from app.services.storage_backends import resolve_backend_for_file_sync

log = logging.getLogger(__name__)

Slot = Literal["source", "f3d"]
SLOTS: tuple[Slot, ...] = ("source", "f3d")
MAX_SOURCE_BYTES = 256 * 1024 * 1024

_EXT_FORMAT = {
    "3mf": BlobFormat.THREEMF,
    "step": BlobFormat.STEP,
    "stp": BlobFormat.STEP,
    "stl": BlobFormat.STL,
    "obj": BlobFormat.OBJ,
    "iges": BlobFormat.IGES,
    "igs": BlobFormat.IGES,
}
_F3D_EXTS = {".f3d", ".f3z"}


def clean_name(name: str | None) -> str:
    base = PurePosixPath((name or "").replace("\\", "/")).name.strip()
    return (base or "source")[:200]


def _fmt_for(name: str) -> BlobFormat:
    ext = PurePosixPath(name).suffix.lower().lstrip(".")
    return _EXT_FORMAT.get(ext, BlobFormat.OTHER)


def get(arc: PrintArchive, slot: Slot) -> tuple[str | None, str | None]:
    """``(blob hash, display name)`` for a slot."""
    if slot == "source":
        return arc.source_blob, arc.source_name
    return arc.f3d_blob, arc.f3d_name


def _set(arc: PrintArchive, slot: Slot, blob: str | None, name: str | None) -> str | None:
    old, _ = get(arc, slot)
    if slot == "source":
        arc.source_blob, arc.source_name = blob, name
    else:
        arc.f3d_blob, arc.f3d_name = blob, name
    return old


def _attach(
    session: Session,
    settings: Settings,
    arc: PrintArchive,
    slot: Slot,
    sha: str,
    size: int,
    name: str,
    linked: bool,
    publish,
) -> list[Path]:
    """Attach blob ``sha`` to a slot. ``publish(dest)`` writes the bytes unless
    the content-addressed file is already stored (then nothing is copied)."""
    if get(arc, slot)[0] not in (None, sha):
        deny_over_mcp()
    _ensure_blob(session, sha, size, BlobKind.CAD, _fmt_for(name))
    blob = session.get(Blob, sha)
    assert blob is not None
    dest = archive_path(settings, sha, blob_ext(blob.format))
    if not dest.exists():
        if publish is None:
            raise FileNotFoundError(dest)
        publish(dest)
    old = _set(arc, slot, sha, name)
    if slot == "source":
        arc.source_linked = linked
    session.flush()
    if old and old != sha:
        _freed, paths = release_blobs(session, settings, {old})
        return paths
    return []


def store(
    session: Session,
    settings: Settings,
    arc: PrintArchive,
    slot: Slot,
    data: bytes,
    name: str,
    *,
    linked: bool = False,
) -> list[Path]:
    """Attach (or replace) a slot. Returns paths of replaced blobs to unlink
    after the caller commits."""
    return _attach(
        session,
        settings,
        arc,
        slot,
        hashlib.sha256(data).hexdigest(),
        len(data),
        clean_name(name),
        linked,
        lambda dest: publish_bytes(data, dest),
    )


def stage_dir(settings: Settings) -> Path:
    """Where staged uploads live: inside the archive store so the final
    ``os.replace`` never crosses a filesystem."""
    d = settings.data_dir / "archives" / ".staging"
    d.mkdir(parents=True, exist_ok=True)
    return d


def store_path(
    session: Session,
    settings: Settings,
    arc: PrintArchive,
    slot: Slot,
    staged: Path,
    sha: str,
    size: int,
    name: str,
    *,
    linked: bool = False,
) -> list[Path]:
    """Like :func:`store` for a file already staged on disk (hashed while it
    was written). The staged file is moved into place, or deleted when the
    content is already stored."""
    try:
        return _attach(
            session,
            settings,
            arc,
            slot,
            sha,
            size,
            clean_name(name),
            linked,
            lambda dest: publish_file(staged, dest),
        )
    finally:
        staged.unlink(missing_ok=True)


def clear(session: Session, settings: Settings, arc: PrintArchive, slot: Slot) -> list[Path]:
    deny_over_mcp()
    old = _set(arc, slot, None, None)
    if slot == "source":
        arc.source_linked = False
    session.flush()
    if old:
        _freed, paths = release_blobs(session, settings, {old})
        return paths
    return []


def _stage_library_file(
    session: Session, settings: Settings, file: File
) -> tuple[Path | None, str, int] | None:
    """``(staged_path | None, sha, size)`` for a library file, or ``None`` to
    skip. ``staged_path`` is ``None`` when the content is already in the
    archive store (nothing to copy); otherwise the file is streamed to a temp
    file in chunks (hashed on the way), never held in memory."""
    blob = session.get(Blob, file.blob_hash)
    if blob is None or blob.size > MAX_SOURCE_BYTES:
        return None
    if archive_path(settings, blob.hash, blob_ext(blob.format)).exists():
        return None, blob.hash, blob.size
    if file.verified_at is None:
        return None  # not stored: whatever is at its key may not be it
    backend = resolve_backend_for_file_sync(session, settings, file)
    h = hashlib.sha256()
    size = 0
    fd, tmp_name = tempfile.mkstemp(dir=stage_dir(settings), prefix="link-")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            for chunk in backend.read(file.storage_path):
                size += len(chunk)
                if size > MAX_SOURCE_BYTES:
                    raise ValueError("source exceeds limit")
                h.update(chunk)
                fh.write(chunk)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp, h.hexdigest(), size


def _is_gcode3mf(f: File) -> bool:
    return f.rel_path.lower().endswith(".gcode.3mf")


def _is_plain3mf(f: File) -> bool:
    n = f.rel_path.lower()
    return n.endswith(".3mf") and not n.endswith(".gcode.3mf")


def _live(session: Session, file: File | None) -> File | None:
    """None for a file of a revision in the trash."""
    if file is None or session.get(Revision, file.revision_id).deleted_at:
        return None
    return file


def _changed_after(f: File, ref: datetime | None) -> bool:
    """True when ``f`` was created or rewritten (scanner updates ``mtime`` in
    place) after ``ref``. Unknown ``ref`` counts as changed: unprovable."""
    if ref is None:
        return True
    return f.created_at > ref or (f.mtime is not None and f.mtime > ref)


def _printed_file(session: Session, arc: PrintArchive, job: PrintJob | None) -> File | None:
    if job is not None and job.file_id is not None:
        return _live(session, session.get(File, job.file_id))
    if arc.archive_blob:
        return session.scalars(
            select(File)
            .join(Revision, Revision.id == File.revision_id)
            .where(File.blob_hash == arc.archive_blob, Revision.deleted_at.is_(None))
            .order_by(File.id)
            .limit(1)
        ).first()
    return None


def _traced_source(
    session: Session, printed: File, model_id: int, job: PrintJob | None
) -> tuple[File | None, bool]:
    """``(source, traced)``: the plain 3MF behind the printed file via a recorded
    relation. ``traced`` is True when a relation exists (even if its source is
    gone or changed -- then ``source`` is None and nothing may be guessed).

    Library ``blob_hash`` is blake3, never comparable with the archive store's
    sha256; recorded and current library hashes are the same kind."""
    if _is_plain3mf(printed):
        ref = (job.started_at or job.created_at) if job is not None else None
        return (None if _changed_after(printed, ref) else printed), True
    if not _is_gcode3mf(printed):
        return None, False
    rec = (printed.source_meta or {}).get("sliced_from")
    if isinstance(rec, dict) and rec.get("file_id") is not None:
        src = _live(session, session.get(File, rec["file_id"]))
        ok = src is not None and rec.get("blob_hash") == src.blob_hash
        return (src if ok else None), True
    # Pre-record data: queue entries / slice jobs that produced the printed file.
    # Entries naming the gcode as its own source (pre-sliced files queued as-is)
    # are no relation. Per source file keep the EARLIEST reference time across
    # dispatcher clones: a rewrite between the original and a clone must not hide
    # behind the clone's later time.
    refs: dict[int, datetime | None] = {}
    strict: dict[int, bool] = {}

    def note(fid: int | None, ref: datetime | None, started: bool) -> None:
        if fid is None or fid == printed.id:
            return
        if fid not in refs or (ref is not None and (refs[fid] is None or ref < refs[fid])):
            refs[fid], strict[fid] = ref, started

    for e in session.scalars(
        select(PrintQueueEntry).where(PrintQueueEntry.sliced_file_id == printed.id)
    ):
        note(e.file_id, e.slicing_started_at or e.added_at, e.slicing_started_at is not None)
    for j in session.scalars(select(SliceJob).where(SliceJob.sliced_file_id == printed.id)):
        note(j.file_id, j.created_at, False)
    if not refs:
        return None, False
    if len(refs) > 1:
        return None, True
    ((fid, ref),) = refs.items()
    src = _live(session, session.get(File, fid))
    if src is None or _rewritten_after(src, ref, strict[fid]):
        return None, True
    return src, True


# Ingest stamps ``mtime`` when the store job finishes, which can be just after the
# file was queued; the scanner stamps the on-disk mtime of a rewrite. A slice
# can only start once the store finished (it needs a verified copy), so against a
# ``slicing_started_at`` reference ``mtime`` must not be later at all; against a
# bare queue time allow the store to finish within this window.
_STORE_GRACE = timedelta(minutes=2)


def _rewritten_after(f: File, ref: datetime | None, strict: bool) -> bool:
    if ref is None:
        return True
    if f.mtime is None:
        return False
    return f.mtime > (ref if strict else ref + _STORE_GRACE)


def pick_sources(
    session: Session, arc: PrintArchive, model: Model, rev_id: int, explicit: bool = False
) -> dict[Slot, File | None]:
    """The files to link into each empty slot, or None where it can't be
    decided. Recorded relations first (printed file -> slice/queue); otherwise
    only a lone candidate in the revision that was not created or rewritten
    after the print started (``explicit``: the user chose the model, so the
    time check is skipped). Never guesses between several."""
    job = session.get(PrintJob, arc.print_job_id)
    files = list(session.scalars(select(File).where(File.revision_id == rev_id).order_by(File.id)))
    wanted: dict[Slot, File | None] = {"source": None, "f3d": None}
    ref = (job.started_at or job.created_at) if job is not None else None

    def lone(cand: list[File]) -> File | None:
        if len(cand) != 1:
            return None
        return cand[0] if explicit or not _changed_after(cand[0], ref) else None

    if arc.source_blob is None:
        printed = _printed_file(session, arc, job)
        traced = False
        if printed is not None:
            prev = session.get(Revision, printed.revision_id)
            if prev is not None and prev.model_id == model.id:
                src, traced = _traced_source(session, printed, model.id, job)
                if traced:
                    wanted["source"] = src
        if not traced:
            cand = [f for f in files if _is_plain3mf(f)] or [
                f for f in files if f.rel_path.lower().endswith((".step", ".stp"))
            ]
            wanted["source"] = lone(cand)
    if arc.f3d_blob is None:
        wanted["f3d"] = lone(
            [f for f in files if PurePosixPath(f.rel_path).suffix.lower() in _F3D_EXTS]
        )
    return wanted


def link_from_model(
    session: Session, settings: Settings, arc: PrintArchive, *, explicit: bool = False
) -> list[Slot]:
    """Fill empty slots from the archive's library model (current revision when
    the archive names none), see :func:`pick_sources`. Trashed models are
    ignored. Never raises; returns the slots filled. The caller commits."""
    filled: list[Slot] = []
    try:
        if arc.model_id is None:
            return filled
        model = session.get(Model, arc.model_id)
        if model is None or model.deleted_at is not None:
            return filled
        rev_id = arc.revision_id or model.current_revision_id
        rev = session.get(Revision, rev_id) if rev_id is not None else None
        if rev is None or rev.deleted_at:
            return filled
        wanted = pick_sources(session, arc, model, rev_id, explicit)
        for slot in SLOTS:
            f = wanted[slot]
            if f is None:
                continue
            staged = _stage_library_file(session, settings, f)
            if staged is None:
                continue
            tmp, sha, size = staged
            if tmp is None:
                paths = _attach(
                    session, settings, arc, slot, sha, size, clean_name(f.rel_path), True, None
                )
            else:
                paths = store_path(
                    session, settings, arc, slot, tmp, sha, size, f.rel_path, linked=True
                )
            unlink_all(paths)  # replaced blobs (slot was empty, so normally none)
            filled.append(slot)
    except Exception:
        log.exception("source link failed for archive %s", arc.id)
    return filled

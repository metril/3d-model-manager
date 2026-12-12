"""Leftover blob sweep: deletes only true orphans, keeps every reference kind,
honours the grace period / row locks / archive-store bytes; sniff skips
file-less blobs; admin endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.config import get_settings
from app.models import Derivative, File, Model, PrintArchive, Revision
from app.models.enums import BlobFormat, BlobKind, DerivativeKind
from app.models.library import Blob
from app.services import blob_sweep
from app.services.archive import archive_path
from app.services.archive_blobs import lock_existing_blob
from app.services.derivatives import derivative_path
from app.tasks import pipeline
from app.tasks.base import get_sync_sessionmaker, sync_session
from tests.test_archive_extras import _arc, _printer

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

OLD = datetime.now(UTC) - timedelta(days=3)


def _h(tag: str) -> str:
    return tag.ljust(64, "0")


def _blob(s, tag: str, *, old: bool = True, fmt: BlobFormat = BlobFormat.THREEMF) -> str:
    h = _h(tag)
    s.add(
        Blob(
            hash=h,
            size=10,
            kind=BlobKind.CAD,
            format=fmt,
            **({"first_seen_at": OLD} if old else {}),
        )
    )
    s.flush()
    return h


def _alive(hashes: list[str]) -> set[str]:
    with sync_session() as s:
        return set(s.scalars(select(Blob.hash).where(Blob.hash.in_(hashes))))


def _sweep():
    with sync_session() as s:
        return blob_sweep.sweep(s, get_settings())


async def test_sweep_deletes_orphans_keeps_every_reference(db_session):
    p = await _printer(db_session)
    arcs = [await _arc(db_session, p) for _ in range(7)]
    ids = [a.id for a in arcs]
    cols = [
        "archive_blob",
        "thumbnail_blob",
        "snapshot_blob",
        "timelapse_blob",
        "source_blob",
        "f3d_blob",
    ]
    with sync_session() as s:
        orphan = _blob(s, "orphan")
        young = _blob(s, "young", old=False)
        kept = {}
        for i, col in enumerate(cols):
            kept[col] = _blob(s, f"k{col}")
            setattr(s.get(PrintArchive, ids[i]), col, kept[col])
        kept["photo"] = _blob(s, "kphoto")
        s.get(PrintArchive, ids[6]).photos = [{"blob": kept["photo"], "taken_at": "x"}]
        kept["cover"] = _blob(s, "kcover")
        kept["file"] = _blob(s, "kfile")
        m = Model(slug="sw", name="sw", cover_blob_hash=kept["cover"])
        s.add(m)
        s.flush()
        rev = Revision(model_id=m.id, number=1, dir_name="r1")
        s.add(rev)
        s.flush()
        s.add(File(revision_id=rev.id, blob_hash=kept["file"], rel_path="a.3mf", storage_path="a"))
        # a derivative cache file + row belong to the orphan and must go with it
        s.add(Derivative(blob_hash=orphan, kind=DerivativeKind.THUMB_256))
        s.commit()
    dpath = derivative_path(get_settings(), orphan, DerivativeKind.THUMB_256)
    dpath.parent.mkdir(parents=True, exist_ok=True)
    dpath.write_bytes(b"x")
    with sync_session() as s:
        assert blob_sweep.count_leftovers(s) == 2  # orphan + young

    res = _sweep()
    assert res.deleted == 1
    left = _alive([orphan, young, *kept.values()])
    assert orphan not in left and young in left
    assert set(kept.values()) <= left
    assert not dpath.exists()
    with sync_session() as s:
        assert s.scalars(select(Derivative).where(Derivative.blob_hash == orphan)).first() is None
        assert s.get(Model, m.id).cover_blob_hash == kept["cover"]
        assert s.get(PrintArchive, ids[0]).archive_blob == kept["archive_blob"]


def test_sweep_skips_blob_with_archive_store_bytes():
    with sync_session() as s:
        h = _blob(s, "arcbytes", fmt=BlobFormat.GCODE_3MF)
        s.commit()
    dest = archive_path(get_settings(), h, "gcode.3mf")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"keep")
    res = _sweep()
    assert res.skipped_archive >= 1 and res.deleted == 0
    assert dest.read_bytes() == b"keep" and _alive([h]) == {h}


def test_sweep_skips_rows_locked_by_a_writer():
    with sync_session() as s:
        h = _blob(s, "locked")
        s.commit()
    writer = get_sync_sessionmaker()()
    try:
        assert lock_existing_blob(writer, h) is not None  # dedupe onto the old blob
        res = _sweep()
        assert res.skipped_locked >= 1 and _alive([h]) == {h}
    finally:
        writer.commit()
        writer.close()
    assert _sweep().deleted >= 1 and _alive([h]) == set()


def test_reference_recheck_under_lock(monkeypatch):
    """A blob that became referenced after the candidate select is kept."""
    with sync_session() as s:
        h = _blob(s, "raced")
        m = Model(slug="rc", name="rc", cover_blob_hash=h)
        s.add(m)
        s.commit()
        mid = m.id
    monkeypatch.setattr(blob_sweep, "_unreferenced", lambda: [text("true")])  # stale select
    res = _sweep()
    assert res.deleted == 0 and res.skipped_referenced >= 1
    with sync_session() as s:
        assert s.get(Model, mid).cover_blob_hash == h


async def test_sniff_skips_fileless_blobs_and_marks_done(monkeypatch, db_session):
    with sync_session() as s:
        orphan = _blob(s, "sniffo")
        s.commit()
    seen: list[str] = []
    monkeypatch.setattr(pipeline, "_blob_has_plate_gcode", lambda s, st, h: seen.append(h))

    class R:
        marked = False

        def exists(self, k):
            return False

        def set(self, *a, **k):
            R.marked = True

    monkeypatch.setattr(pipeline, "get_sync_redis", lambda url: R())
    pipeline.backfill_sliced_sniff()
    assert orphan not in seen  # file-less blob never read
    assert R.marked is True  # nothing unreadable -> done


# --- real concurrent writers ---------------------------------------------------


def _bg(fn):
    import threading

    out: dict = {}

    def run():
        try:
            out["v"] = fn()
        except BaseException as e:  # noqa: BLE001
            out["e"] = e

    t = threading.Thread(target=run)
    t.start()
    return t, out


async def test_release_blobs_waits_for_a_writers_uncommitted_reference(db_session):
    from app.services.archive_blobs import release_blobs, unlink_all

    a = await _arc(db_session, await _printer(db_session))
    aid = a.id
    with sync_session() as s:
        h = _blob(s, "relw")
        s.commit()
    dest = archive_path(get_settings(), h, "3mf")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"keep")

    writer = get_sync_sessionmaker()()
    writer.get(PrintArchive, aid).source_blob = h  # real archive writer, uncommitted
    writer.flush()

    def release():
        with sync_session() as s:
            _freed, paths = release_blobs(s, get_settings(), {h})
            s.commit()
            return paths

    t, out = _bg(release)
    t.join(1.5)
    assert t.is_alive(), "release_blobs must wait for the writer, not race it"
    writer.commit()
    writer.close()
    t.join(20)
    assert "e" not in out, out.get("e")
    unlink_all(out["v"])
    assert out["v"] == []
    assert dest.read_bytes() == b"keep"
    with sync_session() as s:
        assert s.get(PrintArchive, aid).source_blob == h
        assert s.get(Blob, h) is not None


def test_sweep_cannot_blank_a_blob_an_ensure_blob_writer_holds():
    from app.services.archive import _ensure_blob

    with sync_session() as s:
        h = _blob(s, "ens1", fmt=BlobFormat.MP4)
        s.commit()
    writer = get_sync_sessionmaker()()
    try:
        _ensure_blob(
            writer, h, 10, BlobKind.VIDEO, BlobFormat.MP4
        )  # real archive path, uncommitted
        res = _sweep()
        assert res.deleted == 0 and res.skipped_locked >= 1
        assert _alive([h]) == {h}
    finally:
        writer.rollback()
        writer.close()


async def test_sweep_during_a_real_upload_finalize_keeps_the_blob(authenticated_client, db_session):
    """finalize_upload deduping onto an old leftover blob: a sweep that runs
    between its blob lookup and its File insert must not delete the row."""
    import blake3

    from app.services import library

    created = (await authenticated_client.post("/api/models", json={"name": "Sweep Target"})).json()
    model = await db_session.get(Model, created["id"])
    revision = await db_session.get(Revision, created["current_revision"]["id"])
    h = blake3.blake3(b"old-leftover").hexdigest()
    db_session.add(
        Blob(hash=h, size=12, kind=BlobKind.MESH, format=BlobFormat.STL, first_seen_at=OLD)
    )
    await db_session.commit()
    seen: list[blob_sweep.SweepResult] = []

    def sweep_now():  # runs on its own connection, mid-finalize
        seen.append(_sweep())

    f = await library.finalize_upload(
        db_session,
        model=model,
        revision=revision,
        rel_path="old.stl",
        blob_hash=h,
        size=12,
        kind=BlobKind.MESH,
        format_=BlobFormat.STL,
        replace=False,
        after_blob_flush=sweep_now,
    )
    assert seen and seen[0].deleted == 0 and seen[0].skipped_locked >= 1
    assert f is not None and _alive([h]) == {h}

"""Archive source attachments: upload / download / replace / delete and the
auto-link from a library model (trash respected)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest

from app.config import get_settings
from app.models import File, Model
from app.models.enums import BlobFormat, BlobKind
from app.models.library import Blob, PrintQueueEntry, Revision
from app.models.printing import PrintArchive, PrintJob
from app.models.slicing import SliceJob
from app.services import archive_sources
from app.services.archive import archive_path
from app.tasks.base import sync_session
from tests.test_archive_extras import _arc, _printer

pytestmark = pytest.mark.usefixtures("library_root")

DATA = b"PK-fake-3mf-source"


async def test_source_and_f3d_lifecycle(authenticated_client, viewer_client, db_session):
    a = await _arc(db_session, await _printer(db_session))
    c = authenticated_client
    url = f"/api/archives/{a.id}"
    assert (await c.get(f"{url}/source")).status_code == 404

    r = await c.put(f"{url}/source", files={"file": ("proj.3mf", DATA, "application/zip")})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["has_source"] and out["source_name"] == "proj.3mf" and not out["has_f3d"]
    got = await c.get(f"{url}/source")
    assert got.status_code == 200 and got.content == DATA
    assert "proj.3mf" in got.headers["content-disposition"]

    r = await c.put(f"{url}/f3d", files={"file": ("part.f3d", b"fusion-bytes", "x/y")})
    assert r.json()["has_f3d"] and r.json()["f3d_name"] == "part.f3d"
    assert (await c.get(f"{url}/f3d")).content == b"fusion-bytes"

    # replace: old blob file is released
    old = (await c.get(url)).json()
    assert old["has_source"]
    r = await c.put(f"{url}/source", files={"file": ("v2.3mf", b"new-bytes", "x/y")})
    assert r.json()["source_name"] == "v2.3mf"
    assert (await c.get(f"{url}/source")).content == b"new-bytes"

    assert (
        await viewer_client.put(f"{url}/source", files={"file": ("x.3mf", b"x", "x/y")})
    ).status_code in (403, 404)

    r = await c.delete(f"{url}/source")
    assert r.status_code == 200 and not r.json()["has_source"]
    assert (await c.get(f"{url}/source")).status_code == 404
    assert (await c.get(f"{url}/f3d")).status_code == 200
    r = await c.put(f"{url}/f3d", files={"file": ("e.f3d", b"", "x/y")})
    assert r.status_code == 422


def _library_model(s, name: str, trashed: bool) -> tuple[int, int]:
    m = Model(slug=name, name=name, deleted_at=datetime.now(UTC) if trashed else None)
    s.add(m)
    s.flush()
    rev = Revision(model_id=m.id, number=1, dir_name="rev-001")
    s.add(rev)
    s.flush()
    m.current_revision_id = rev.id
    for i, (rel, fmt) in enumerate(
        [(f"{name}.3mf", BlobFormat.THREEMF), (f"{name}.f3d", BlobFormat.OTHER)]
    ):
        h = f"{name[0]}{i}".ljust(64, "0")
        s.add(Blob(hash=h, size=9, kind=BlobKind.CAD, format=fmt))
        s.flush()
        s.add(File(revision_id=rev.id, blob_hash=h, rel_path=rel, storage_path=rel))
    s.commit()
    return m.id, rev.id


async def test_link_from_model_and_trash(authenticated_client, db_session, monkeypatch):
    def fake_stage(s, st, f):
        data = f"data:{f.rel_path}".encode()
        tmp = archive_sources.stage_dir(st) / f"t-{f.id}"
        tmp.write_bytes(data)
        return tmp, hashlib.sha256(data).hexdigest(), len(data)

    monkeypatch.setattr(archive_sources, "_stage_library_file", fake_stage)
    p = await _printer(db_session)
    live = await _arc(db_session, p)
    trashed = await _arc(db_session, p)
    with sync_session() as s:
        m1, r1 = _library_model(s, "alpha", trashed=False)
        m2, r2 = _library_model(s, "beta", trashed=True)
        for aid, mid, rid in ((live.id, m1, r1), (trashed.id, m2, r2)):
            arc = s.get(PrintArchive, aid)
            arc.model_id, arc.revision_id = mid, rid
        s.commit()

    c = authenticated_client
    r = await c.post(f"/api/archives/{live.id}/sources/link-model")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["has_source"] and out["source_linked"] and out["has_f3d"]
    assert (await c.get(f"/api/archives/{live.id}/source")).content == b"data:alpha.3mf"
    assert (await c.get(f"/api/archives/{live.id}/f3d")).content == b"data:alpha.f3d"
    assert archive_path(get_settings(), out_hash(live.id), "3mf").exists()

    # a trashed model's files are never linked
    r = await c.post(f"/api/archives/{trashed.id}/sources/link-model")
    assert r.status_code == 404


def out_hash(archive_id: int) -> str:
    with sync_session() as s:
        return s.get(PrintArchive, archive_id).source_blob


async def test_upload_cap_enforced_while_streaming(authenticated_client, db_session, monkeypatch):
    monkeypatch.setattr(archive_sources, "MAX_SOURCE_BYTES", 10)
    a = await _arc(db_session, await _printer(db_session))
    r = await authenticated_client.put(
        f"/api/archives/{a.id}/source", files={"file": ("big.3mf", b"x" * 11, "x/y")}
    )
    assert r.status_code == 413
    staging = archive_sources.stage_dir(get_settings())
    assert list(staging.iterdir()) == []  # nothing left behind


def test_stage_library_file_reuses_stored_blob(monkeypatch):
    settings = get_settings()
    data = b"already-stored"
    sha = hashlib.sha256(data).hexdigest()
    with sync_session() as s:
        s.add(Blob(hash=sha, size=len(data), kind=BlobKind.CAD, format=BlobFormat.THREEMF))
        s.flush()
        dest = archive_path(settings, sha, "3mf")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        f = File(revision_id=1, blob_hash=sha, rel_path="a.3mf", storage_path="a.3mf")

        def boom(*a):
            raise AssertionError("must not re-read the source")

        monkeypatch.setattr(archive_sources, "resolve_backend_for_file_sync", boom)
        assert archive_sources._stage_library_file(s, settings, f) == (None, sha, len(data))
        s.rollback()


def _fake_stage(monkeypatch):
    def fake_stage(s, st, f):
        data = f"data:{f.rel_path}".encode()
        tmp = archive_sources.stage_dir(st) / f"t-{f.id}"
        tmp.write_bytes(data)
        return tmp, hashlib.sha256(data).hexdigest(), len(data)

    monkeypatch.setattr(archive_sources, "_stage_library_file", fake_stage)


def _two_models() -> tuple[int, int]:
    with sync_session() as s:
        return _library_model(s, "alpha", trashed=False)[0], _library_model(s, "beta", False)[0]


async def test_relink_swaps_linked_source_for_new_models(
    authenticated_client, db_session, monkeypatch
):
    _fake_stage(monkeypatch)
    a = await _arc(db_session, await _printer(db_session))
    aid = a.id
    alpha, beta = _two_models()
    c = authenticated_client
    r = await c.patch(f"/api/archives/{aid}", json={"model_id": alpha})
    assert r.status_code == 200, r.text
    assert (await c.get(f"/api/archives/{aid}/source")).content == b"data:alpha.3mf"
    r = await c.patch(f"/api/archives/{aid}", json={"model_id": beta})
    assert r.status_code == 200, r.text
    assert (await c.get(f"/api/archives/{aid}/source")).content == b"data:beta.3mf"
    with sync_session() as s:
        assert s.get(PrintArchive, aid).source_linked is True


async def test_unlink_clears_linked_source_but_not_manual_one(
    authenticated_client, db_session, monkeypatch
):
    _fake_stage(monkeypatch)
    p = await _printer(db_session)
    linked, manual = await _arc(db_session, p), await _arc(db_session, p)
    lid, mid_ = linked.id, manual.id
    alpha, beta = _two_models()
    c = authenticated_client
    assert (await c.patch(f"/api/archives/{lid}", json={"model_id": alpha})).status_code == 200
    assert (await c.get(f"/api/archives/{lid}/source")).status_code == 200
    assert (await c.patch(f"/api/archives/{lid}", json={"model_id": None})).status_code == 200
    assert (await c.get(f"/api/archives/{lid}/source")).status_code == 404

    up = await c.put(f"/api/archives/{mid_}/source", files={"file": ("mine.3mf", DATA, "x/y")})
    assert up.status_code == 200 and not up.json()["source_linked"]
    for target in (alpha, beta, None):
        assert (
            await c.patch(f"/api/archives/{mid_}", json={"model_id": target})
        ).status_code == 200
        got = await c.get(f"/api/archives/{mid_}/source")
        assert got.status_code == 200 and got.content == DATA


async def test_resync_failure_does_not_fail_patch(authenticated_client, db_session, monkeypatch):
    a = await _arc(db_session, await _printer(db_session))
    aid = a.id
    alpha, _beta = _two_models()

    def boom(*_a, **_k):
        raise RuntimeError("stage failed")

    monkeypatch.setattr(archive_sources, "link_from_model", boom)
    r = await authenticated_client.patch(f"/api/archives/{aid}", json={"model_id": alpha})
    assert r.status_code == 200 and r.json()["model_id"] == alpha


# --- which file was printed (recorded relations, never "first .3mf") --------

LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)


def _files(s, name: str, rels: list[str], *, meta: dict | None = None) -> dict[str, File]:
    m = Model(slug=name, name=name)
    s.add(m)
    s.flush()
    rev = Revision(model_id=m.id, number=1, dir_name="rev-001")
    s.add(rev)
    s.flush()
    m.current_revision_id = rev.id
    out: dict[str, File] = {}
    for i, rel in enumerate(rels):
        h = f"{name}{i:02d}".ljust(64, "0")
        s.add(Blob(hash=h, size=9, kind=BlobKind.CAD, format=BlobFormat.THREEMF))
        s.flush()
        f = File(revision_id=rev.id, blob_hash=h, rel_path=rel, storage_path=f"{name}/{rel}")
        s.add(f)
        s.flush()
        out[rel] = f
    s.commit()
    return out


def _set_arc(s, aid: int, files: dict[str, File], printed: File | None, *, started=None):
    arc = s.get(PrintArchive, aid)
    f0 = next(iter(files.values()))
    arc.model_id = s.get(Revision, f0.revision_id).model_id
    arc.revision_id = f0.revision_id
    job = s.get(PrintJob, arc.print_job_id)
    job.file_id = printed.id if printed else None
    if started is not None:
        job.started_at = started
    s.commit()
    return arc


def _old(s, files):
    for f in files.values():
        f.created_at = LONG_AGO
    s.commit()


async def _link(db_session, monkeypatch, build, *, explicit=False):
    """build(s) -> (files, printed, extra) ; returns the linked source name."""
    _fake_stage(monkeypatch)
    a = await _arc(db_session, await _printer(db_session))
    aid = a.id
    with sync_session() as s:
        files, printed = build(s)
        _old(s, files)
        arc = _set_arc(s, aid, files, printed, started=datetime(2026, 1, 1, tzinfo=UTC))
        archive_sources.link_from_model(s, get_settings(), arc, explicit=explicit)
        s.commit()
        return arc.source_name


RELS = ["frame_L.3mf", "frame_R.3mf", "frame_R - file settings (q26 p1).gcode.3mf"]


def _ids(s, name):
    files = _files(s, name, RELS)
    return files, files[RELS[2]]


async def test_queue_relation_picks_printed_source_not_lowest_id(db_session, monkeypatch):
    def build(s):
        files, sliced = _ids(s, "q1")
        s.add(
            PrintQueueEntry(
                model_id=sliced.revision_id and s.get(Revision, sliced.revision_id).model_id,
                position=1,
                file_id=files["frame_R.3mf"].id,
                sliced_file_id=sliced.id,
            )
        )
        s.commit()
        return files, sliced

    assert await _link(db_session, monkeypatch, build) == "frame_R.3mf"


async def test_slice_job_relation(db_session, monkeypatch):
    def build(s):
        files, sliced = _ids(s, "sj1")
        s.add(SliceJob(file_id=files["frame_R.3mf"].id, sliced_file_id=sliced.id, state="done"))
        s.commit()
        return files, sliced

    assert await _link(db_session, monkeypatch, build) == "frame_R.3mf"


async def test_recorded_slice_hash_relation_and_replacement(db_session, monkeypatch):
    def build(s):
        files, sliced = _ids(s, "rec1")
        src = files["frame_R.3mf"]
        sliced.source_meta = {"sliced_from": {"file_id": src.id, "blob_hash": src.blob_hash}}
        s.commit()
        return files, sliced

    assert await _link(db_session, monkeypatch, build) == "frame_R.3mf"

    def replaced(s):
        files, sliced = _ids(s, "rec2")
        src = files["frame_R.3mf"]
        sliced.source_meta = {"sliced_from": {"file_id": src.id, "blob_hash": "z" * 64}}
        s.commit()
        return files, sliced

    # scanner changed the source's blob in place after slicing: nothing attached
    assert await _link(db_session, monkeypatch, replaced) is None


async def test_source_modified_after_legacy_slice_attaches_nothing(db_session, monkeypatch):
    def build(s):
        files, sliced = _ids(s, "mod1")
        files["frame_R.3mf"].mtime = datetime.now(UTC)  # rewritten in place later
        s.add(
            SliceJob(
                file_id=files["frame_R.3mf"].id,
                sliced_file_id=sliced.id,
                state="done",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        s.commit()
        return files, sliced

    assert await _link(db_session, monkeypatch, build) is None


async def test_slice_source_deleted_does_not_fall_back_to_siblings(db_session, monkeypatch):
    def build(s):
        files, sliced = _ids(s, "del1")
        # relation recorded, source file gone (FK nulled): must not guess L or R
        sliced.source_meta = {"sliced_from": {"file_id": 10**9, "blob_hash": "a" * 64}}
        s.commit()
        return files, sliced

    assert await _link(db_session, monkeypatch, build) is None


async def test_direct_plain_3mf_print(db_session, monkeypatch):
    def build(s):
        files = _files(s, "dir1", ["a.3mf", "b.3mf"])
        return files, files["b.3mf"]

    assert await _link(db_session, monkeypatch, build) == "b.3mf"


async def test_ambiguous_untraceable_attaches_nothing(db_session, monkeypatch):
    def build(s):
        files = _files(s, "amb1", ["a.3mf", "b.3mf"])
        return files, None

    assert await _link(db_session, monkeypatch, build) is None


async def test_lone_candidate_fallback_and_late_file(db_session, monkeypatch):
    def build(s):
        files = _files(s, "one1", ["a.3mf", "a.gcode.3mf"])
        return files, None

    assert await _link(db_session, monkeypatch, build) == "a.3mf"

    def late(s):
        files = _files(s, "one2", ["a.3mf"])
        return files, None

    _fake_stage(monkeypatch)
    a = await _arc(db_session, await _printer(db_session))
    aid = a.id
    with sync_session() as s:
        files, _ = late(s)  # created now, after the 2026-01-01 print
        arc = _set_arc(s, aid, files, None)
        assert archive_sources.link_from_model(s, get_settings(), arc) == []
        # explicit user action relaxes the time check for the lone candidate
        assert archive_sources.link_from_model(s, get_settings(), arc, explicit=True) == ["source"]


async def test_f3d_needs_exactly_one(db_session, monkeypatch):
    _fake_stage(monkeypatch)
    a = await _arc(db_session, await _printer(db_session))
    aid = a.id
    with sync_session() as s:
        files = _files(s, "f3", ["x.f3d", "y.f3d"])
        _old(s, files)
        arc = _set_arc(s, aid, files, None, started=datetime(2026, 1, 1, tzinfo=UTC))
        assert archive_sources.link_from_model(s, get_settings(), arc) == []


# --- review fixes: self-referencing entries, clone timing ----------------------


def _qentry(s, files, src: File | None, sliced: File, **cols):
    mid = s.get(Revision, sliced.revision_id).model_id
    s.add(
        PrintQueueEntry(
            model_id=mid,
            position=cols.pop("position", 1),
            file_id=src.id if src else sliced.id,
            sliced_file_id=sliced.id,
            **cols,
        )
    )
    s.commit()


async def test_pre_sliced_gcode_queued_directly_is_not_its_own_source(db_session, monkeypatch):
    def build(s):
        files, sliced = _ids(s, "pre1")
        _qentry(s, files, None, sliced)  # file_id == sliced_file_id
        return files, sliced

    # no real relation: two plain candidates -> ambiguous -> nothing
    assert await _link(db_session, monkeypatch, build) is None


async def test_real_source_survives_a_later_requeue_of_the_gcode(db_session, monkeypatch):
    def build(s):
        files, sliced = _ids(s, "pre2")
        _qentry(s, files, files["frame_R.3mf"], sliced)
        _qentry(s, files, None, sliced, position=2)  # gcode queued again as-is
        return files, sliced

    assert await _link(db_session, monkeypatch, build) == "frame_R.3mf"


T0 = datetime(2026, 12, 10, 19, 19, 56, tzinfo=UTC)


def _timeline(s, tag, *, mtime, entries):
    files, sliced = _ids(s, tag)
    src = files["frame_R.3mf"]
    src.created_at, src.mtime = T0, mtime
    sliced.created_at = datetime(2026, 12, 10, 19, 20, 18, tzinfo=UTC)
    for kw in entries:
        _qentry(s, files, src, sliced, **kw)
    return files, sliced


async def _link_at(db_session, monkeypatch, build, started):
    _fake_stage(monkeypatch)
    a = await _arc(db_session, await _printer(db_session))
    aid = a.id
    with sync_session() as s:
        files, printed = build(s)
        s.commit()
        arc = _set_arc(s, aid, files, printed, started=started)
        archive_sources.link_from_model(s, get_settings(), arc)
        s.commit()
        return arc.source_name


JOB = datetime(2026, 12, 10, 19, 20, 26, tzinfo=UTC)


async def test_source_queued_before_its_store_finished_is_attached(db_session, monkeypatch):
    # prod timeline; ingest writes mtime when the store job ends, after queueing
    def build(s):
        return _timeline(
            s,
            "tl1",
            mtime=datetime(2026, 12, 10, 19, 19, 58, tzinfo=UTC),
            entries=[{"added_at": datetime(2026, 12, 10, 19, 19, 57, tzinfo=UTC)}],
        )

    assert await _link_at(db_session, monkeypatch, build, JOB) == "frame_R.3mf"


async def test_prod_timeline_attaches(db_session, monkeypatch):
    def build(s):
        return _timeline(
            s,
            "tl2",
            mtime=datetime(2026, 12, 10, 19, 19, 55, 820000, tzinfo=UTC),
            entries=[
                {"added_at": datetime(2026, 12, 10, 19, 19, 57, tzinfo=UTC)},
                {  # dispatcher clone queued later
                    "added_at": datetime(2026, 12, 10, 19, 20, 20, tzinfo=UTC),
                    "position": 2,
                },
            ],
        )

    assert await _link_at(db_session, monkeypatch, build, JOB) == "frame_R.3mf"


async def test_source_rewritten_between_entry_and_clone_attaches_nothing(db_session, monkeypatch):
    def build(s):
        return _timeline(
            s,
            "tl3",
            mtime=datetime(2026, 12, 10, 19, 21, 0, tzinfo=UTC),  # rewritten after slicing began
            entries=[
                {
                    "added_at": datetime(2026, 12, 10, 19, 19, 57, tzinfo=UTC),
                    "slicing_started_at": datetime(2026, 12, 10, 19, 20, 5, tzinfo=UTC),
                },
                {"added_at": datetime(2026, 12, 10, 19, 22, 0, tzinfo=UTC), "position": 2},
            ],
        )

    assert await _link_at(db_session, monkeypatch, build, JOB) is None

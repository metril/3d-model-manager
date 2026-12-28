# ruff: noqa: F811 (pytest fixtures named as arguments)
"""One's own build of a guide: matching prints to the list, cost, finish and
undo, and who sees what."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.api.events import _forward
from app.models import BlobMeta, File, FilePart, Model, PrintJob, PrintQueueEntry
from app.models.enums import (
    ArchiveFetchState,
    ArchiveResult,
    PrintJobOrigin,
    PrintJobState,
    QueueState,
)
from app.models.library import Print
from app.models.printing import PrintArchive
from app.tasks.slicing import _record_plates, read_plate_parts
from tests.assembly_helpers import file_id, set_parts, upload
from tests.test_guides import ASSEMBLY, env, guide, rds  # noqa: F401  (fixtures)
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def _uid(db, vid: int) -> int:
    return await db.scalar(select(File.created_by_user_id).where(File.revision_id == vid).limit(1))


async def _sliced(env, path: str, plates: dict[int, list], grams: float | None = 100.0) -> int:
    """A sliced file; ``plates``: plate -> ``(part file path, copies, part key)``."""
    blob = (await upload(env.client, env.h, env.vid, path))["blob_hash"]
    raw = [{"index": i, "weight_g": grams, "filaments": []} for i in plates]
    meta = await env.db.get(BlobMeta, blob, populate_existing=True) or BlobMeta(blob_hash=blob)
    meta.raw = {"plates": raw}
    env.db.add(meta)
    fid = await file_id(env.db, env.vid, path)
    position = 0
    for plate, rows in plates.items():
        for part_path, count, key in rows:
            env.db.add(
                FilePart(
                    file_id=fid,
                    part_file_id=await file_id(env.db, env.vid, part_path),
                    name=part_path,
                    count=count,
                    position=position,
                    plate=plate,
                    part_key=key,
                )
            )
            position += 1
    row = await env.db.get(File, fid)
    row.plate_parts_v, row.source_meta = 1, None  # a person's own, not AI's
    await env.db.commit()
    return fid


async def _job(env, fid: int, user: int, state=PrintJobState.FINISHED, plate: int = 1) -> PrintJob:
    job = PrintJob(
        file_id=fid,
        created_by_user_id=user,
        origin=PrintJobOrigin.EXTERNAL,
        state=state,
        plate=plate,
    )
    env.db.add(job)
    await env.db.flush()
    return job


async def _run(env, fid: int, user: int, *, plate: int = 1, cost: float | None = None, at=None):
    job = await _job(env, fid, user, plate=plate)
    env.db.add(
        PrintArchive(
            print_job_id=job.id,
            model_id=env.mid,
            result=ArchiveResult.COMPLETED,
            plate=plate,
            fetch_state=ArchiveFetchState.DONE,
            created_at=at or datetime.now(UTC) + timedelta(seconds=1),
        )
    )
    if cost is not None:
        env.db.add(Print(model_id=env.mid, print_job_id=job.id, total_cost=cost))
    await env.db.commit()


async def _setup(env) -> tuple[str, int]:
    assert (await env.put(ASSEMBLY, kind="assembly")).status_code == 200
    doc = guide()
    doc["items"].append({"id": "n", "name": "Nut", "quantity": 1})
    r = await env.session.put(
        f"/api/revisions/{env.vid}/guide", content=json.dumps(doc), headers={"If-None-Match": "*"}
    )
    assert r.status_code == 200, r.text
    return f"/api/revisions/{env.vid}/guide/build", await _uid(env.db, env.vid)


async def _get(env, url: str) -> dict:
    r = await env.session.get(url)
    assert r.status_code == 200, r.text
    return r.json()


def _counts(out: dict, field: str) -> dict:
    return {p["id"]: p[field] for p in out["parts"]}


async def test_nothing_sliced_yet(env):
    url, _ = await _setup(env)
    out = await _get(env, url)
    assert (out["id"], out["copies"], out["started_at"], out["reading"]) == (None, 1, None, False)
    assert _counts(out, "needed") == {"frame": 1, "knob": 2}
    assert _counts(out, "missing") == {"frame": 1, "knob": 2}
    assert _counts(out, "print") == {"frame": None, "knob": None}
    cost = out["cost"]
    assert (cost["bought"], cost["total"], cost["complete"]) == (0.2, 0.2, False)
    assert {(u["id"], u["reason"]) for u in cost["unpriced"]} == {
        ("frame", "not_sliced"),
        ("knob", "not_sliced"),
        ("n", "no_price"),
    }
    r = await env.session.get(url)
    again = await env.session.get(url, headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304


async def test_plates_done_and_cost(env):
    url, me = await _setup(env)
    both = [("out.3mf", 1, "frame"), ("knob.stl", 1, None)]
    fid = await _sliced(env, "all.gcode.3mf", {1: both, 2: [("knob.stl", 1, None)]})
    out = await _get(env, url)
    plate1 = {"file_id": fid, "plate": 1, "gives": 1}
    assert _counts(out, "print")["frame"] == {**plate1, "runs": 1}
    assert _counts(out, "print")["knob"] == {**plate1, "runs": 2}
    # the shared plate is paid once, then one more run for the second knob
    assert out["cost"]["print"] == 4.0  # 2 runs x 100 g x 20 per kg
    assert [u["id"] for u in out["cost"]["unpriced"]] == ["n"]

    await _run(env, fid, me, cost=3.0)  # every part on the plate is credited
    await _run(env, fid, me, plate=2)
    out = await _get(env, url)
    assert _counts(out, "done") == {"frame": 1, "knob": 2}
    assert _counts(out, "missing") == {"frame": 0, "knob": 0}
    assert _counts(out, "print")["knob"]["runs"] == 0
    assert out["cost"]["print"] == 5.0  # plate 1 as it cost (3), plate 2 estimated


async def test_an_ai_sliced_file_is_not_offered(env):
    url, _ = await _setup(env)
    fid = await _sliced(env, "a.gcode.3mf", {1: [("knob.stl", 1, None)]})
    (await env.db.get(File, fid)).source_meta = {"ai_made": "upload"}
    await env.db.commit()
    assert _counts(await _get(env, url), "print")["knob"] is None


async def test_no_weight_is_not_zero(env):
    url, _ = await _setup(env)
    await _sliced(env, "a.gcode.3mf", {1: [("knob.stl", 2, None)]}, grams=None)
    cost = (await _get(env, url))["cost"]
    assert cost["print"] == 0 and not cost["complete"]
    assert ("knob", "no_cost") in {(u["id"], u["reason"]) for u in cost["unpriced"]}


async def test_a_changed_part_does_not_count(env, db_session):
    url, me = await _setup(env)
    fid = await _sliced(env, "a.gcode.3mf", {1: [("out.3mf", 1, "frame")]})
    await _run(env, fid, me)
    await set_parts(db_session, env.blob, "lid")  # the part is gone
    assert _counts(await _get(env, url), "done")["frame"] == 0


async def test_queued_and_printing_count_once(env):
    url, me = await _setup(env)
    fid = await _sliced(env, "a.gcode.3mf", {1: [("knob.stl", 1, None)]})
    job = await _job(env, fid, me, PrintJobState.PRINTING)
    for job_id, state, copies in ((job.id, QueueState.DISPATCHED, 1), (None, QueueState.READY, 3)):
        env.db.add(
            PrintQueueEntry(
                model_id=env.mid,
                file_id=fid,
                sliced_file_id=fid,
                print_job_id=job_id,
                state=state,
                copies=copies,
                position=copies,
                created_by_user_id=me,
            )
        )
    await _job(env, fid, me, PrintJobState.QUEUED)
    await env.db.commit()
    out = await _get(env, url)
    knob = out["parts"][1]
    assert (knob["printing"], knob["queued"], knob["missing"]) == (1, 4, 0)


async def test_copies_finish_and_undo(env):
    url, me = await _setup(env)
    fid = await _sliced(env, "a.gcode.3mf", {1: [("knob.stl", 1, None)]})
    await _run(env, fid, me, at=datetime.now(UTC) - timedelta(days=1))
    r = await env.session.put(url, json={"copies": 3})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["started_at"] is None and _counts(out, "needed")["knob"] == 6
    assert _counts(out, "done")["knob"] == 1  # changing copies drops no print
    assert (await env.session.put(url, json={"copies": 1000})).status_code == 422

    progress = f"/api/revisions/{env.vid}/guide/progress"
    await env.session.put(progress, json={"kind": "part", "id": "frame", "done": True})
    assert _counts(await _get(env, url), "missing")["frame"] == 0

    stale = {"build": None, "copies": 3, "take": []}
    r = await env.session.post(f"{url}/finish", json=stale)
    assert r.status_code == 409 and r.json()["code"] == "build_changed", r.text
    r = await env.session.post(f"{url}/finish", json={**stale, "build": out["id"]})
    assert r.status_code == 200, r.text
    first = r.json()["id"]
    out = await _get(env, url)
    assert (out["id"], out["copies"], _counts(out, "done")["knob"]) == (None, 1, 0)
    assert (await env.session.get(progress)).json()["part"] == []

    r = await env.session.post(f"/api/guide-builds/{first}/undo")
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["copies"]) == (first, 3)
    assert (await env.session.get(progress)).json()["part"] == ["frame"]
    r = await env.session.post(f"/api/guide-builds/{first}/undo")  # one is open
    assert r.status_code == 409 and r.json()["code"] == "not_last"
    body = {"build": first, "copies": 3, "take": []}
    assert (await env.session.post(f"{url}/finish", json=body)).status_code == 200
    again = {"build": None, "copies": 1, "take": []}
    assert (await env.session.post(f"{url}/finish", json=again)).status_code == 200
    r = await env.session.post(f"/api/guide-builds/{first}/undo")
    assert r.status_code == 409 and r.json()["code"] == "not_last"


async def test_own_only_and_private(env, make_user, login_as):
    url, me = await _setup(env)
    fid = await _sliced(env, "a.gcode.3mf", {1: [("knob.stl", 1, None)]})
    build = (await env.session.put(url, json={"copies": 2})).json()["id"]
    other = await make_user("member")
    session = await login_as(other)
    assert (await session.post(f"/api/guide-builds/{build}/undo")).status_code == 404
    out = (await session.get(url)).json()
    assert (out["id"], out["copies"]) == (None, 1)
    # another with a build of their own prints: it counts for them only
    assert (await session.put(url, json={"copies": 1})).status_code == 200
    job = await _job(env, fid, other.id, PrintJobState.PRINTING)
    job.printer_id = None
    await env.db.commit()
    assert _counts((await session.get(url)).json(), "printing")["knob"] == 1

    r = await env.client.delete(f"/api/ext/v2/library/models/{env.mid}", headers=env.h)
    if r.status_code >= 300:  # no key delete: the web's trash
        (await env.db.get(Model, env.mid)).deleted_at = datetime.now(UTC)
        await env.db.commit()
    assert (await session.get(url)).status_code == 404
    assert (await session.post(f"/api/guide-builds/{build}/undo")).status_code == 404


async def test_older_sliced_files_are_read_once(env, rds):  # noqa: F811
    url, me = await _setup(env)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        plates = "".join(
            f'<plate><metadata key="index" value="{i}"/><metadata key="weight" value="5"/>'
            f'<object name="knob.stl"/><object name="knob.stl"/></plate>'
            for i in (1, 2)
        )
        zf.writestr("Metadata/slice_info.config", f"<config>{plates}</config>")
    await upload(env.client, env.h, env.vid, "old.gcode.3mf", buf.getvalue())
    fid = await file_id(env.db, env.vid, "old.gcode.3mf")
    row = await env.db.get(File, fid, populate_existing=True)
    row.plate_parts_v, row.source_meta = None, None
    await env.db.commit()
    first = await _get(env, url)  # queues the reading (eager here)
    assert first["reading"] is True
    out = await _get(env, url)
    assert out["reading"] is False
    assert _counts(out, "print")["knob"] == {"file_id": fid, "plate": 1, "gives": 2, "runs": 1}
    read_plate_parts(env.vid)  # again changes nothing
    rows = await env.db.scalars(select(FilePart.plate).where(FilePart.file_id == fid))
    assert sorted(rows) == [1, 2]


async def test_mcp_reads_the_build(app, env):  # noqa: F811
    await _setup(env)
    async with connect(app, env.h) as client:
        got, error = await call(client, "get_assembly_guide", version_id=env.vid, build=True)
        assert error is None, error
        assert "cannot print" in got["note"]
        assert [(p["name"], p["missing"]) for p in got["parts"]] == [("Frame", 1), ("Knob", 2)]
        _, error = await call(
            client, "get_assembly_guide", version_id=env.vid, build=True, outline=True
        )
        assert error["code"] == "invalid"
    r = await env.client.get(f"/api/ext/v2/library/versions/{env.vid}/guide/build", headers=env.h)
    assert r.status_code == 200, r.text
    assert r.json()["copies"] == 1


def test_build_events_reach_only_their_user():
    ev = json.dumps({"type": "guide_build.updated", "user_id": 1, "model_id": 2})
    assert _forward(ev, set(), False, False, user_id=1)
    assert not _forward(ev, set(), False, False, user_id=2)
    assert not _forward(ev, set(), True, True)


async def test_a_slice_records_every_plate(env, tmp_path, db_session):
    """In-app slicing: objects matched to the parts of the source file."""
    await _setup(env)
    path = tmp_path / "out.gcode.3mf"
    plate = (
        '<plate><metadata key="index" value="{0}"/>'
        '<object name="frame"/><object name="stranger"/></plate>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        xml = f"<config>{plate.format(1)}{plate.format(2)}</config>"
        zf.writestr("Metadata/slice_info.config", xml)
    source = await file_id(env.db, env.vid, "out.3mf")
    fid = await _sliced(env, "s.gcode.3mf", {})
    row = await env.db.get(File, fid)
    row.plate_parts_v = None
    await env.db.commit()

    def record(session) -> None:
        _record_plates(session, fid, path, source)

    await env.db.run_sync(record)
    rows = await env.db.execute(
        select(FilePart.plate, FilePart.part_key, FilePart.part_file_id)
        .where(FilePart.file_id == fid)
        .order_by(FilePart.position)
    )
    assert rows.all() == [
        (1, "frame", source),
        (1, None, None),
        (2, "frame", source),
        (2, None, None),
    ]
    assert (await env.db.get(File, fid, populate_existing=True)).plate_parts_v == 1

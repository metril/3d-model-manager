"""Regressions across slicing, dispatch, projects, archiving and input checks."""

from __future__ import annotations

import datetime as dt
import json
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import redis as redis_lib
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.enums import (
    BlobFormat,
    BlobKind,
    PrintJobState,
    ProfileKind,
    QueueState,
)
from app.models.library import File, Model, PrintBatch, PrintQueueEntry, Revision
from app.models.printing import Printer, PrintJob
from app.models.slicing import SlicerProfile
from app.pipeline import plates3mf
from app.services import batches, dispatcher, spool_inventory
from app.services.print_plan import model_matches
from app.tasks import base, slicing
from tests.test_dispatcher import _seed_entry, _seed_model_file, _seed_printer
from tests.test_projects_api import _archive, _model, _project
from tests.test_slice_task import FakeSlicerClient, _seed

pytestmark = pytest.mark.usefixtures("data_dir", "printer_enabled", "library_root")


# ---------------------------------------------------------------- model names


@pytest.mark.parametrize(
    ("need", "printer", "ok"),
    [
        ("Bambu Lab A1 mini", "A1", False),
        ("Bambu Lab A1", "A1 mini", False),
        ("Bambu Lab H2D", "H2D Pro", False),
        ("Bambu Lab X1", "X1E", False),
        ("Bambu Lab X1 Carbon", "X1C", True),
        ("Bambu Lab A1 mini", "A1 mini", True),
        ("Bambu Lab A1 mini", "Voron", False),
        ("Voron", "voron", True),
        ("Bambu Lab A1", None, True),
        (None, "A1", True),
    ],
)
def test_model_matches_whole_model(need, printer, ok):
    assert model_matches(need, printer) is ok


def test_model_matches_falls_back_to_serial():
    assert model_matches("Bambu Lab A1 mini", "Garage printer", "0300ABC")


def test_ams_ht_global_tray():
    assert spool_inventory.global_tray(128, 0) == 128
    assert spool_inventory.split_tray(129) == (129, 0)
    assert spool_inventory.global_tray(1, 2) == 6


# ---------------------------------------------------------------- auto arrange


def _write_3mf(path: Path, offset: float) -> Path:
    """A plain 3MF holding one 10 mm tetrahedron translated by ``offset``."""
    verts = "".join(
        f'<vertex x="{x}" y="{y}" z="{z}"/>'
        for x, y, z in ((-5, -5, 0), (5, -5, 0), (0, 5, 0), (0, 0, 10))
    )
    tris = "".join(
        f'<triangle v1="{a}" v2="{b}" v3="{c}"/>'
        for a, b, c in ((0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3))
    )
    ns = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
            'content-types"><Default Extension="model" ContentType="application/'
            'vnd.ms-package.3dmanufacturing-3dmodel+xml"/><Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/></Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/'
            'package/2006/relationships"><Relationship Target="/3D/3dmodel.model" Id="r0" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            "</Relationships>",
        )
        zf.writestr(
            "3D/3dmodel.model",
            f'<?xml version="1.0"?><model unit="millimeter" xmlns="{ns}"><resources>'
            f'<object id="1" type="model"><mesh><vertices>{verts}</vertices><triangles>{tris}'
            "</triangles></mesh></object></resources><build>"
            f'<item objectid="1" transform="1 0 0 0 1 0 0 0 1 {offset} {offset} 0"/>'
            "</build></model>",
        )
    return path


def test_has_placement(tmp_path: Path):
    bed = (180.0, 180.0)
    assert not plates3mf.has_placement(_write_3mf(tmp_path / "origin.3mf", 0), bed)
    assert plates3mf.has_placement(_write_3mf(tmp_path / "placed.3mf", 90), bed)


@pytest.mark.parametrize(
    ("rel_path", "options", "arrange"),
    [("part.stl", {}, True), ("part.stl", {"arrange": False}, False), ("part.3mf", {}, False)],
)
def test_slice_arrange_default(
    monkeypatch: pytest.MonkeyPatch, sliced_3mf_bytes: bytes, tmp_path, rel_path, options, arrange
):
    from app.services import derivatives

    def _fetch(session, settings, blob_hash, dest_dir, suffix):
        dest = dest_dir / f"blob{suffix}"
        if suffix == ".3mf":
            _write_3mf(dest, 90)
        else:
            dest.write_bytes(b"solid x\nendsolid x\n")
        return dest

    monkeypatch.setattr(derivatives, "fetch_blob_to_temp", _fetch)
    with base.sync_session() as session:
        entry = _seed(session)
        entry.slice_options = options
        session.get(File, entry.file_id).rel_path = rel_path
        session.commit()
        entry_id = entry.id
    client = FakeSlicerClient(result=sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: client)

    slicing.slice_file(entry_id)

    assert client.seen["options"].arrange is arrange


# ---------------------------------------------------------------- queue clones


def test_every_queue_column_has_a_clone_decision():
    columns = {c.name for c in PrintQueueEntry.__table__.columns}
    copied, reset = set(dispatcher.CLONE_COPIED), set(dispatcher.CLONE_RESET)
    assert not copied & reset
    assert copied | reset == columns


# ---------------------------------------------------------------- send failures


def _dispatch(redis_url: str) -> None:
    client = redis_lib.Redis.from_url(redis_url)
    with base.sync_session() as s:
        dispatcher.dispatch_once(s, client, get_settings())
    client.close()


@pytest.mark.parametrize(("attempts", "events"), [(0, 0), (2, 1)])
def test_job_failed_emitted_once_on_final_send_failure(
    monkeypatch: pytest.MonkeyPatch, redis_url: str, attempts: int, events: int
):
    seen: list[tuple] = []
    monkeypatch.setattr(dispatcher.events, "emit", lambda *a: seen.append(a))
    with base.sync_session() as s:
        model, _, file = _seed_model_file(s, slug="notify")
        printer = _seed_printer(s)
        job = PrintJob(
            printer_id=printer.id,
            file_id=file.id,
            state=PrintJobState.FAILED,
            printer_error="FTPS upload failed",
        )
        s.add(job)
        s.flush()
        entry = _seed_entry(s, model=model, file=file, state=QueueState.DISPATCHED)
        entry.print_job_id = job.id
        entry.attempts = attempts
        s.commit()

    _dispatch(redis_url)
    _dispatch(redis_url)

    assert [e[0] for e in seen].count("job_failed") == events


def test_stale_slicing_follows_configured_timeout(monkeypatch: pytest.MonkeyPatch, redis_url: str):
    monkeypatch.setattr(
        dispatcher,
        "get_server_config_sync",
        lambda *a: SimpleNamespace(slice_timeout_s=3600),
    )
    with base.sync_session() as s:
        model, _, file = _seed_model_file(s, slug="long-slice")
        entry = _seed_entry(s, model=model, file=file, state=QueueState.SLICING)
        entry.slicing_started_at = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1800)
        s.commit()
        entry_id = entry.id

    _dispatch(redis_url)

    with base.sync_session() as s:
        assert s.get(PrintQueueEntry, entry_id).state == QueueState.SLICING


def test_sweep_skips_jobs_that_never_reached_the_printer(monkeypatch: pytest.MonkeyPatch):
    from app.tasks import archive as archive_task

    swept: list[int] = []
    monkeypatch.setattr(
        archive_task.archive_print, "apply_async", lambda args: swept.append(args[0])
    )
    old = dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)
    with base.sync_session() as s:
        printer = _seed_printer(s)

        def _job(**kw) -> int:
            job = PrintJob(printer_id=printer.id, state=PrintJobState.FAILED, finished_at=old, **kw)
            s.add(job)
            s.commit()
            return job.id

        _job(printer_error="FTPS upload failed")
        sent = _job(starting_at=old)
        rejected = _job(printer_error="50348044")

    archive_task.archive_sweep()

    assert sorted(swept) == [sent, rejected]


# ---------------------------------------------------------------- batches


async def test_batch_returns_to_draft_after_unexpected_error(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    seed_file: Callable[..., Awaitable[File]],
    monkeypatch: pytest.MonkeyPatch,
):
    md = await _model(authenticated_client, "Batch")
    model = await db_session.get(Model, md["id"])
    rev = await db_session.get(Revision, model.current_revision_id)
    f = await seed_file(
        model, rev, "b.gcode.3mf", b"b", blob_format=BlobFormat.GCODE_3MF, blob_kind=BlobKind.SLICED
    )
    r = await authenticated_client.post(
        "/api/batches", json={"name": "b", "file_id": f.id, "quantity": 2}
    )
    batch_id = r.json()["id"]

    async def _boom(*a, **k):
        raise RuntimeError("redis down")

    monkeypatch.setattr(batches.queue_service, "enqueue_file", _boom)
    with pytest.raises(RuntimeError):
        await authenticated_client.post(f"/api/batches/{batch_id}/dispatch", json={})

    db_session.expire_all()
    assert (await db_session.get(PrintBatch, batch_id)).status == "draft"


# ---------------------------------------------------------------- projects


async def _sliced(db_session, seed_file, model_id: int, name: str) -> File:
    model = await db_session.get(Model, model_id)
    rev = await db_session.get(Revision, model.current_revision_id)
    return await seed_file(
        model,
        rev,
        name,
        name.encode(),
        blob_format=BlobFormat.GCODE_3MF,
        blob_kind=BlobKind.SLICED,
    )


async def test_project_matches_file_and_counts_runs(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    seed_file: Callable[..., Awaitable[File]],
):
    md = await _model(authenticated_client, "Arm")
    left = await _sliced(db_session, seed_file, md["id"], "left.gcode.3mf")
    right = await _sliced(db_session, seed_file, md["id"], "right.gcode.3mf")
    pid = (await _project(authenticated_client))["id"]
    for f in (left, right):
        await authenticated_client.post(
            f"/api/projects/{pid}/items",
            json={"kind": "part", "model_id": md["id"], "file_id": f.id, "quantity": 3},
        )
    # One archive of the right file, reprinted: two runs.
    arc = await _archive(db_session, md["id"], n=1)
    first = await db_session.get(PrintJob, arc.print_job_id)
    first.file_id = right.id
    again = PrintJob(printer_id=first.printer_id, file_id=right.id, state=PrintJobState.FINISHED)
    db_session.add(again)
    await db_session.flush()
    from app.models.enums import PrintResult
    from app.models.library import Print

    run = (await db_session.scalars(select(Print).where(Print.print_job_id == first.id))).one()
    run.archive_id, run.result = arc.id, PrintResult.SUCCESS
    run.printed_at = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)  # after the project
    db_session.add(Print(model_id=md["id"], print_job_id=again.id, archive_id=arc.id))
    arc.print_job_id = again.id
    await db_session.commit()

    out = (await authenticated_client.get(f"/api/projects/{pid}")).json()

    assert [i["done"] for i in out["items"]] == [0, 2]
    archives = (await authenticated_client.get(f"/api/projects/{pid}/archives")).json()
    assert [a["id"] for a in archives] == [arc.id]


async def test_project_queue_entries_belong_to_one_project_and_plate(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    seed_file: Callable[..., Awaitable[File]],
):
    md = await _model(authenticated_client, "Leg")
    await _sliced(db_session, seed_file, md["id"], "leg.gcode.3mf")
    pids = []
    for _ in range(2):
        pid = (await _project(authenticated_client))["id"]
        await authenticated_client.post(
            f"/api/projects/{pid}/items",
            json={"kind": "part", "model_id": md["id"], "quantity": 2},
        )
        pids.append(pid)

    async def _queued(pid: int) -> int:
        out = (await authenticated_client.get(f"/api/projects/{pid}")).json()
        return out["progress"]["parts_queued"]

    await authenticated_client.post(f"/api/projects/{pids[1]}/queue-remaining", json={})

    assert [await _queued(p) for p in pids] == [0, 2]

    plated = (await _project(authenticated_client))["id"]
    await authenticated_client.post(
        f"/api/projects/{plated}/items",
        json={"kind": "part", "model_id": md["id"], "plate": 2, "quantity": 1},
    )
    assert await _queued(plated) == 0


# ---------------------------------------------------------------- bad input


async def test_bad_input_is_refused_and_not_saved(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    seed_file: Callable[..., Awaitable[File]],
    admin_user,
):
    md = await _model(authenticated_client, "Input")
    f = await _sliced(db_session, seed_file, md["id"], "i.gcode.3mf")
    post = authenticated_client.post
    spool = (await post("/api/spools", json={"material_type": "PLA"})).json()["id"]
    cc = (
        await post("/api/finance/cost-centers", json={"name": "c", "owner_user_id": admin_user.id})
    ).json()["id"]
    cases = [
        ("/api/queue", {"file_id": f.id, "printer_id": 999}, 404),
        ("/api/queue", {"file_id": f.id, "scheduled_at": "2030-01-01T10:00:00"}, 422),
        ("/api/batches", {"name": "b", "file_id": f.id, "quantity": 1, "printer_id": 999}, 404),
        ("/api/spools", {"material_type": "PLA", "material_id": 999}, 404),
        ("/api/finance/cost-centers", {"name": "x", "owner_user_id": 999}, 404),
        ("/api/finance/deposits", {"cost_center_id": cc, "amount": 1e30}, 422),
        (f"/api/spools/{spool}/usage", {"grams": 1e308}, 422),
        ("/api/profiles/import", [1], 422),
    ]
    for url, body, code in cases:
        r = await post(url, json=body)
        assert r.status_code == code, (url, body, r.text)
    assert (await db_session.scalars(select(PrintQueueEntry))).all() == []
    assert (await db_session.scalars(select(PrintBatch))).all() == []


# ---------------------------------------------------------------- stats, fit, jobs


def test_failure_errors_group_across_file_names():
    from app.services.stats_widgets import _error_key

    assert _error_key("upload of tdmm-12.gcode.3mf failed") == _error_key(
        "upload of tdmm-7.gcode.3mf failed"
    )


async def test_printer_height_comes_from_the_profile(db_session: AsyncSession):
    from app.services.bed_fit import bed_for_printer

    printer = Printer(
        name="x",
        kind="bambu_lan",
        host="h",
        serial="00MX",
        access_code_enc="x",
        model="X1C",
        build_volume_mm={"x": 256, "y": 256, "z": 256},
    )
    db_session.add(printer)
    db_session.add(
        SlicerProfile(
            name="X1C 0.4",
            kind=ProfileKind.PRINTER,
            printer_model="Bambu Lab X1 Carbon",
            data={"printable_height": "250"},
        )
    )
    await db_session.commit()

    assert await bed_for_printer(db_session, printer.id) == ((256.0, 256.0), 250.0)


async def test_jobs_accept_repeated_state(
    authenticated_client: httpx.AsyncClient, db_session: AsyncSession
):
    from app.models import Job

    for state in ("failed", "dead", "done"):
        db_session.add(Job(type="t", state=state))
    await db_session.commit()

    r = await authenticated_client.get("/api/jobs?state=failed&state=dead")

    assert sorted(j["state"] for j in json.loads(r.text)) == ["dead", "failed"]


# ---------------------------------------------------------------- deleted printer


async def test_deleted_printer_hold_needs_a_printer_choice(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    seed_file: Callable[..., Awaitable[File]],
):
    md = await _model(authenticated_client, "Held")
    f = await _sliced(db_session, seed_file, md["id"], "h.gcode.3mf")
    printer = Printer(name="new", kind="bambu_lan", host="h", serial="s", access_code_enc="x")
    db_session.add(printer)
    await db_session.commit()
    post, patch = authenticated_client.post, authenticated_client.patch
    entry_id = (await post("/api/queue", json={"file_id": f.id})).json()["id"]
    entry = await db_session.get(PrintQueueEntry, entry_id)
    entry.state, entry.hold_reason = QueueState.HELD, "printer_deleted"
    await db_session.commit()

    for action in ("retry", "start"):
        r = await post(f"/api/queue/{entry_id}/{action}")
        assert r.status_code == 409 and "Choose another printer" in r.text, (action, r.text)

    r = await patch(f"/api/queue/{entry_id}", json={"printer_id": printer.id})

    assert r.status_code == 200, r.text
    await db_session.refresh(entry)
    assert (entry.state, entry.hold_reason, entry.printer_id) == (
        QueueState.READY,
        None,
        printer.id,
    )


async def test_batch_of_deleted_printer_needs_a_printer(
    authenticated_client: httpx.AsyncClient,
    db_session: AsyncSession,
    seed_file: Callable[..., Awaitable[File]],
):
    md = await _model(authenticated_client, "HeldBatch")
    f = await _sliced(db_session, seed_file, md["id"], "hb.gcode.3mf")
    printer = Printer(name="new", kind="bambu_lan", host="h", serial="s", access_code_enc="x")
    db_session.add(printer)
    await db_session.commit()
    post = authenticated_client.post
    body = {"name": "b", "file_id": f.id, "quantity": 1}
    batch_id = (await post("/api/batches", json=body)).json()["id"]
    batch = await db_session.get(PrintBatch, batch_id)
    batch.options = {**batch.options, "printer_deleted": True}
    await db_session.commit()

    r = await post(f"/api/batches/{batch_id}/dispatch", json={})
    assert r.status_code == 409 and "Choose a printer first" in r.text

    await authenticated_client.patch(f"/api/batches/{batch_id}", json={"printer_id": printer.id})
    r = await post(f"/api/batches/{batch_id}/dispatch", json={})
    assert r.status_code == 200, r.text


def test_start_timeout_spares_a_printer_that_is_slicing(redis_url: str):
    from app.printers.base import state_key

    with base.sync_session() as s:
        printer = _seed_printer(s)
        job = PrintJob(
            printer_id=printer.id,
            state=PrintJobState.STARTING,
            starting_at=dt.datetime.now(dt.UTC) - dt.timedelta(hours=1),
        )
        s.add(job)
        s.commit()
        job_id, pid = job.id, printer.id
    client = redis_lib.Redis.from_url(redis_url)
    client.set(state_key(pid), json.dumps({"gcode_state": "SLICING"}))
    client.close()

    _dispatch(redis_url)

    with base.sync_session() as s:
        assert s.get(PrintJob, job_id).state == PrintJobState.STARTING

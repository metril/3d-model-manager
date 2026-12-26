"""Parts of multi-part 3MF and STEP files: extraction, the pipeline step, its
backfill and routes."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cascadio
import httpx
import numpy as np
import pytest
import trimesh
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.config import get_settings
from app.models import Blob, BlobMeta, BlobParts, Derivative, Job, Model, Revision
from app.models.enums import BlobFormat, BlobKind, PartsStatus
from app.pipeline import parts, render
from app.services import blob_parts, blob_sweep, derivatives, jobs
from app.tasks import pipeline
from app.tasks.base import get_sync_engine, sync_session
from tests.migration_helpers import _run_alembic
from tests.step_builder import assembly_step
from tests.threemf_builder import _cube, make_coloured_project_3mf

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture(autouse=True)
def chained(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(
        pipeline.backfill_parts, "apply_async", lambda *a, **k: calls.append(k), raising=False
    )
    return calls


def make_3mf(resources: str, items: str, unit: str = "millimeter") -> bytes:
    model = (
        f'<?xml version="1.0"?><model unit="{unit}" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        f"<resources>{resources}</resources><build>{items}</build></model>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="model" '
            'ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>',
        )
        zf.writestr("3D/3dmodel.model", model)
    return buf.getvalue()


def _obj(oid: int, name: str, size: float = 10) -> str:
    return f'<object id="{oid}" name="{name}" type="model">{_cube(size)}</object>'


def _item(oid: int, x: float = 0) -> str:
    return f'<item objectid="{oid}" transform="1 0 0 0 1 0 0 0 1 {x} 0 0"/>'


TWO_PARTS = make_3mf(_obj(1, "a") + _obj(2, "b"), _item(1) + _item(2, 30))


def _extract(tmp_path: Path, data: bytes) -> parts.PartsResult:
    src = tmp_path / "in.3mf"
    src.write_bytes(data)
    return parts.extract_parts(src, BlobFormat.THREEMF, tmp_path)


def _node(name: str, *children: parts._Node, geom: bool = False) -> parts._Node:
    mesh = None
    if geom:
        v = np.array([[0.0, 0, 0], [1, 0, 0], [0, 1, 0]])
        f = np.array([[0, 1, 2]])
        mesh = parts._Geom("k", v, f, "#000000", trimesh.Trimesh(v, f, process=False))
    return parts._Node(name, np.eye(4), mesh, list(children))


# -- extraction ---------------------------------------------------------------


def test_keys_duplicates_nesting_escaping_unnamed_and_root_dropped() -> None:
    root = _node(
        "design",
        _node("hub", _node("f", geom=True), _node("f", geom=True)),
        _node("a/b#c%d", geom=True),
        _node("", geom=True),
        _node("", geom=True),
        _node("n" * 100, geom=True),
    )
    result = parts._assemble([root])
    assert [p["key"] for p in result.parts] == [
        "hub/f",
        "hub/f#2",
        "a%2Fb%23c%25d",
        "part",
        "part#2",
        "n" * 80,
    ]
    assert result.parts[0]["path"] == ["hub", "f"]
    assert [p["node"] for p in result.parts] == [f"p{i:04d}" for i in range(6)]
    assert len(parts._cap_key("x" * 500)) == 380 + 1 + 12
    # Two top-level nodes keep both names.
    two = parts._assemble([_node("g", _node("x", geom=True)), _node("y", geom=True)])
    assert [p["key"] for p in two.parts] == ["g/x", "y"]


def test_units_transforms_and_shared_instances(tmp_path: Path) -> None:
    data = make_3mf(_obj(1, "cube", 1), _item(1) + _item(1, 5), unit="centimeter")
    result = _extract(tmp_path, data)
    first, second = result.parts
    assert first["bbox"] == [[0, 0, 0], [10, 10, 10]]
    assert second["bbox"] == [[50, 0, 0], [60, 10, 10]]
    assert second["transform"][3] == 50 and second["transform"][0] == 1
    assert [second["key"], second["triangles"]] == ["cube#2", 12]
    assert first["fingerprint"] != second["fingerprint"]
    assert len(result.scene.geometry) == 1


def test_components_nest_and_single_wrappers_collapse(tmp_path: Path) -> None:
    comp = '<component objectid="{}" transform="1 0 0 0 1 0 0 0 1 {} 0 0"/>'
    group = (
        '<object id="3" name="group" type="model"><components>'
        + comp.format(1, 0)
        + comp.format(2, 20)
        + "</components></object>"
    )
    wrapper = (
        '<object id="4" name="wrapped" type="model"><components>'
        + comp.format(1, 0)
        + "</components></object>"
    )
    data = make_3mf(_obj(1, "a") + _obj(2, "b") + group + wrapper, _item(3, 100) + _item(4, 200))
    result = _extract(tmp_path, data)
    assert [p["key"] for p in result.parts] == ["group/a", "group/b", "wrapped"]
    assert result.parts[1]["bbox"][0] == [120, 0, 0]


def test_modifiers_dropped_and_colours_kept(tmp_path: Path) -> None:
    result = _extract(tmp_path, make_coloured_project_3mf())
    assert len(result.parts) == 3  # two display parts on plate 1, one on plate 2
    assert len({p["color"] for p in result.parts}) > 1


@pytest.mark.parametrize("limit", ["MAX_PARTS", "MAX_TRIANGLES"])
def test_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    monkeypatch.setattr(parts, limit, 1 if limit == "MAX_PARTS" else 13)
    with pytest.raises(parts.PartsTooLarge):
        _extract(tmp_path, TWO_PARTS)


def test_step_names_units_and_instances(tmp_path: Path) -> None:
    src = tmp_path / "a.step"
    assembly_step(src, [("frame:1", 0), ("frame:1", 40), ("side", 80)])
    result = parts.extract_parts(src, BlobFormat.STEP, tmp_path)
    assert [p["key"] for p in result.parts] == ["frame:1", "frame:1#2", "side"]
    assert result.parts[1]["bbox"] == [[40, 0, 0], [60, 10, 5]]
    assert result.parts[1]["transform"][3] == pytest.approx(40, abs=1e-4)
    assert len(result.scene.geometry) == 1


# -- pipeline -----------------------------------------------------------------


async def _seed(
    db: AsyncSession, seed_file, data: bytes, slug: str = "m", fmt: BlobFormat = BlobFormat.THREEMF
):
    model = Model(slug=slug, name=slug)
    db.add(model)
    await db.flush()
    rev = Revision(model_id=model.id, number=1, dir_name="rev-001")
    db.add(rev)
    await db.flush()
    model.current_revision_id = rev.id
    kind = BlobKind.MESH if fmt is BlobFormat.THREEMF else BlobKind.CAD
    name = "p.3mf" if fmt is BlobFormat.THREEMF else "p.step"
    return await seed_file(model, rev, name, data, blob_format=fmt, blob_kind=kind)


def _start(f) -> None:
    with sync_session() as session:
        pipeline.start_pipeline_sync(session, blob_hash=f.blob_hash, file_id=f.id)


async def _row(db: AsyncSession, blob_hash: str) -> BlobParts | None:
    return await db.get(BlobParts, blob_hash, populate_existing=True)


async def _jobs(db: AsyncSession) -> dict[str, str]:
    rows = (await db.execute(select(Job).execution_options(populate_existing=True))).scalars()
    return {j.type: j.state for j in rows}


def _step_bytes(tmp_path: Path, occurrences=(("a", 0), ("b", 40))) -> bytes:
    src = tmp_path / "s.step"
    assembly_step(src, list(occurrences))
    return src.read_bytes()


async def test_step_pipeline_keeps_parts_converting_once(
    db_session: AsyncSession, seed_file, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    real = cascadio.step_to_glb
    monkeypatch.setattr(cascadio, "step_to_glb", lambda *a, **k: calls.append(a) or real(*a, **k))
    f = await _seed(db_session, seed_file, _step_bytes(tmp_path), fmt=BlobFormat.STEP)
    _start(f)
    s = get_settings()
    row = await _row(db_session, f.blob_hash)
    assert (row.status, row.part_count, row.attempts) == (PartsStatus.OK, 2, 1)
    assert len(calls) == 1
    assert not derivatives.cad_raw_path(s, f.blob_hash).exists()
    # gltfpack keeps the node names, and the sweep's glob sees every file.
    doc, _ = parts.read_glb(derivatives.parts_web_glb_path(s, f.blob_hash))
    assert {"root", "p0000", "p0001"} <= {n.get("name") for n in doc["nodes"]}
    swept = blob_sweep._derivative_files(s, f.blob_hash)
    assert derivatives.parts_glb_path(s, f.blob_hash) in swept
    assert derivatives.parts_web_glb_path(s, f.blob_hash) in swept
    info_row = (await _jobs(db_session))["extract_parts"]
    assert info_row == jobs.STATE_DONE


async def test_single_part_writes_no_files(
    db_session: AsyncSession, seed_file, tmp_path: Path
) -> None:
    f = await _seed(db_session, seed_file, make_3mf(_obj(1, "a"), _item(1)))
    _start(f)
    row = await _row(db_session, f.blob_hash)
    assert (row.status, row.part_count, row.parts) == (PartsStatus.SINGLE, 1, None)
    assert not derivatives.parts_glb_path(get_settings(), f.blob_hash).exists()


@pytest.mark.parametrize("fmt", [BlobFormat.THREEMF, BlobFormat.STEP])
async def test_existing_outputs_are_unchanged(
    db_session: AsyncSession, seed_file, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt
) -> None:
    """Spec section 1: the parts step changes no other output."""
    # A process's very first f3d frame can differ from all later ones.
    warm = tmp_path / "warm.glb"
    trimesh.creation.box().export(warm)
    render.render_glb_png(warm, tmp_path / "warm.png", size=1024)
    monkeypatch.setattr(pipeline, "PREVIEW_TRIANGLE_THRESHOLD", 1)
    data = make_coloured_project_3mf() if fmt is BlobFormat.THREEMF else _step_bytes(tmp_path)
    f = await _seed(db_session, seed_file, data, fmt=fmt)
    out_dir = derivatives.glb_web_path(get_settings(), f.blob_hash).parent

    async def snapshot():
        files = {p.name: p.read_bytes() for p in out_dir.iterdir() if ".parts" not in p.name}
        meta = await db_session.get(BlobMeta, f.blob_hash, populate_existing=True)
        columns = {c.name: getattr(meta, c.name) for c in BlobMeta.__table__.columns}
        rows = (await db_session.execute(select(Derivative.kind, Derivative.status))).all()
        return files, columns, sorted(rows)

    with monkeypatch.context() as m:
        m.setattr(pipeline, "_extract_parts_step", lambda *a: "skipped")
        m.setattr(derivatives, "cad_raw_path", lambda *a: tmp_path / "unused.glb")
        _start(f)
    without = await snapshot()
    for name in without[0]:
        (out_dir / name).unlink()
    await db_session.execute(text("DELETE FROM derivatives"))
    await db_session.execute(text("DELETE FROM blob_meta"))
    await db_session.commit()

    _start(f)
    assert (await _row(db_session, f.blob_hash)).status == PartsStatus.OK
    with_parts = await snapshot()
    assert f"{f.blob_hash}.glb_preview.glb" in with_parts[0]
    assert with_parts == without


async def test_parse_failure_fails_only_parts_and_retry_resets(
    db_session: AsyncSession, seed_file, authenticated_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a, **k):
        raise ValueError("x" * 900)

    f = await _seed(db_session, seed_file, TWO_PARTS)
    with monkeypatch.context() as m:
        m.setattr(parts, "extract_parts", boom)
        _start(f)
    row = await _row(db_session, f.blob_hash)
    assert (row.status, row.attempts, len(row.error)) == (PartsStatus.FAILED, 1, 500)
    states = await _jobs(db_session)
    assert states.pop("extract_parts") == jobs.STATE_FAILED
    assert set(states.values()) == {jobs.STATE_DONE}

    _start(f)  # a failed row is left alone
    assert (await _row(db_session, f.blob_hash)).status == PartsStatus.FAILED

    job_id = await db_session.scalar(
        select(Job.id).where(Job.type == "extract_parts", Job.state == jobs.STATE_FAILED)
    )
    assert (await authenticated_client.post(f"/api/jobs/{job_id}/retry")).status_code == 200
    assert (await _row(db_session, f.blob_hash)).status == PartsStatus.OK


async def test_later_step_failure_still_runs_parts(
    db_session: AsyncSession, seed_file, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a):
        raise ValueError("no render")

    monkeypatch.setattr(pipeline, "_render_thumb_step", boom)
    monkeypatch.setattr(pipeline, "_thumbs_already_ok", lambda *a: False)
    f = await _seed(db_session, seed_file, TWO_PARTS)
    _start(f)
    assert (await _row(db_session, f.blob_hash)).status == PartsStatus.OK


async def test_conversion_failure_writes_failed(db_session: AsyncSession, seed_file) -> None:
    f = await _seed(db_session, seed_file, b"not a step file", fmt=BlobFormat.STEP)
    _start(f)
    row = await _row(db_session, f.blob_hash)
    assert (row.status, row.attempts) == (PartsStatus.FAILED, 0)
    assert "extract_parts" not in await _jobs(db_session)


async def test_attempts_cap_and_new_version(db_session: AsyncSession, seed_file) -> None:
    f = await _seed(db_session, seed_file, TWO_PARTS)
    with sync_session() as session:
        # Two claims that never finished: the worker was killed twice.
        assert blob_parts.claim(session, f.blob_hash)
        assert blob_parts.claim(session, f.blob_hash)
        assert not blob_parts.claim(session, f.blob_hash)
    row = await _row(db_session, f.blob_hash)
    assert (row.status, row.attempts) == (PartsStatus.FAILED, 2)
    row.version = 0
    await db_session.commit()
    assert (await blob_parts.get_parts(db_session, f.blob_hash)).status == "pending"
    with sync_session() as session:
        assert blob_parts.claim(session, f.blob_hash)


async def test_reaper_fails_stale_pending_rows(db_session: AsyncSession, seed_file) -> None:
    f = await _seed(db_session, seed_file, TWO_PARTS)
    with sync_session() as session:
        blob_parts.claim(session, f.blob_hash)
        blob_parts.claim(session, f.blob_hash)  # its last attempt
    pipeline.reap_stuck_jobs()
    assert (await _row(db_session, f.blob_hash)).status == PartsStatus.PENDING
    row = await _row(db_session, f.blob_hash)
    row.updated_at = datetime.now(UTC) - timedelta(seconds=pipeline.PIPELINE_STALE_AFTER_S + 60)
    await db_session.commit()
    pipeline.reap_stuck_jobs()
    assert (await _row(db_session, f.blob_hash)).status == PartsStatus.FAILED


async def test_backfill_one_blob_per_run_live_first_then_stops(
    db_session: AsyncSession, seed_file, chained: list[dict]
) -> None:
    trashed = await _seed(db_session, seed_file, TWO_PARTS, "gone")
    model = (await db_session.execute(select(Model).where(Model.slug == "gone"))).scalar_one()
    model.deleted_at = datetime.now(UTC).replace(tzinfo=None)
    await db_session.commit()
    live = await _seed(db_session, seed_file, make_3mf(_obj(1, "a"), _item(1)), "live")

    assert pipeline.backfill_parts() == 1
    assert (await _row(db_session, live.blob_hash)).status == PartsStatus.SINGLE
    assert await _row(db_session, trashed.blob_hash) is None
    assert chained[-1]["countdown"] == 30
    assert pipeline.backfill_parts() == 1
    assert (await _row(db_session, trashed.blob_hash)).status == PartsStatus.OK
    del chained[:]
    assert pipeline.backfill_parts() == 0
    assert not chained


async def test_backfill_skips_unreadable_blob_until_next_start(
    db_session: AsyncSession, seed_file, chained: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(*a, **k):
        raise LookupError("no stored copy")

    monkeypatch.setattr(derivatives, "fetch_blob_to_temp", gone)
    f = await _seed(db_session, seed_file, TWO_PARTS)
    assert pipeline.backfill_parts() == 0
    assert await _row(db_session, f.blob_hash) is None
    assert chained[-1]["kwargs"] == {"skip": [f.blob_hash]}
    assert pipeline.backfill_parts(**chained[-1]["kwargs"]) == 0
    assert len(chained) == 1


def _lock_free() -> bool:
    with get_sync_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        key = pipeline.PARTS_BACKFILL_LOCK
        got = conn.scalar(select(func.pg_try_advisory_lock(key)))
        if got:
            conn.execute(select(func.pg_advisory_unlock(key)))
        return got


async def test_second_backfill_run_ends_while_one_holds_the_lock(
    db_session: AsyncSession, seed_file, chained: list[dict]
) -> None:
    f = await _seed(db_session, seed_file, TWO_PARTS)
    with pipeline._sole_parts_backfill() as held:
        assert held
        assert pipeline.backfill_parts() == 0
    assert not chained
    assert await _row(db_session, f.blob_hash) is None
    assert _lock_free()


@pytest.mark.parametrize("broken", [None, "extract_parts", "_next_parts_blob"])
async def test_backfill_releases_the_lock_and_stays_alive(
    db_session: AsyncSession,
    seed_file,
    chained: list[dict],
    monkeypatch: pytest.MonkeyPatch,
    broken: str | None,
) -> None:
    def boom(*a, **k):
        assert not _lock_free()
        raise ValueError("boom")

    await _seed(db_session, seed_file, TWO_PARTS)
    if broken:
        monkeypatch.setattr(parts if broken == "extract_parts" else pipeline, broken, boom)
    pipeline.backfill_parts()
    assert _lock_free()
    assert chained[-1]["countdown"] == (300 if broken == "_next_parts_blob" else 30)


# -- routes and migration -------------------------------------------------------


async def test_parts_routes(
    db_session: AsyncSession, seed_file, authenticated_client: httpx.AsyncClient
) -> None:
    f = await _seed(db_session, seed_file, TWO_PARTS)
    url = f"/api/blobs/{f.blob_hash}/parts"
    assert (await authenticated_client.get(url)).status_code == 404
    assert (await authenticated_client.get(url + ".glb")).status_code == 404
    _start(f)
    response = await authenticated_client.get(url)
    assert "immutable" in response.headers["cache-control"]
    assert [p["key"] for p in response.json()["parts"]] == ["a", "b"]
    glb = await authenticated_client.get(url + ".glb?v=1")
    assert glb.status_code == 200 and glb.content[:4] == b"glTF"
    info = await blob_parts.get_parts(db_session, f.blob_hash)
    assert info.status == "ok" and json.loads(info.parts[0].model_dump_json())["node"] == "p0000"
    assert await db_session.get(Blob, f.blob_hash)


async def test_migration_upgrade_downgrade(scratch_db) -> None:
    url, _ = scratch_db
    await _run_alembic(url, command.upgrade, "head")
    await _run_alembic(url, command.downgrade, "c3e5a7b9d1f2")
    await _run_alembic(url, command.upgrade, "head")

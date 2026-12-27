"""A file sliced over MCP is never picked automatically, only when a person
chooses that very file."""

from __future__ import annotations

import uuid

import anyio
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import get_settings
from app.models import File, PrintBatch, PrintQueueEntry, SliceJob
from app.models.enums import BlobFormat, BlobKind
from app.services import batches, library
from app.tasks import slicing
from tests.server_helpers import set_server
from tests.test_slice_jobs import FakeClient, _setup

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

AI = {library.AI_MADE: "slice"}
SLICED = {"blob_format": BlobFormat.GCODE_3MF, "blob_kind": BlobKind.SLICED}


async def _with_ai_slice(db, seed_file, slug: str, *, own: bool):
    """A model with a newer AI slice, and with ``own`` an older one of a person."""
    model, source, _ = await _setup(db, seed_file, slug)
    revision = await db.get(library.Revision, source.revision_id)
    model.current_revision_id = revision.id
    mine = None
    if own:
        mine = await seed_file(model, revision, "mine.gcode.3mf", f"{slug}m".encode(), **SLICED)
    ai = await seed_file(model, revision, "ai.gcode.3mf", f"{slug}a".encode(), **SLICED)
    ai.source_meta = dict(AI)
    await db.commit()
    return model, mine, ai


async def _project(client, *model_ids: int) -> int:
    r = await client.post("/api/projects", json={"name": "p"})
    pid = r.json()["id"]
    for mid in model_ids:
        body = {"kind": "part", "model_id": mid, "quantity": 1}
        assert (await client.post(f"/api/projects/{pid}/items", json=body)).status_code < 300
    return pid


async def test_no_picker_takes_an_ai_slice(authenticated_client, db_session, seed_file):
    client, db = authenticated_client, db_session
    both, mine, ai = await _with_ai_slice(db, seed_file, "both", own=True)
    only, _, ai_only = await _with_ai_slice(db, seed_file, "only", own=False)

    # The shared helper behind the queue, batches and projects.
    newest = await library.newest_printable_files(
        db, get_settings(), [both.current_revision_id, only.current_revision_id]
    )
    assert {k: v.id for k, v in newest.items()} == {both.current_revision_id: mine.id}

    # The gallery's print button and "Sliced" filter.
    items = {m["id"]: m for m in (await client.get("/api/models")).json()["items"]}
    assert items[both.id]["printable_file"]["id"] == mine.id
    assert items[only.id]["printable_file"] is None and not items[only.id]["has_sliced"]

    # A whole model in the queue.
    for model, expected in ((both, mine.id), (only, None)):
        assert (await client.post("/api/queue", json={"model_id": model.id})).status_code == 201
        rows = (await client.get("/api/queue")).json()
        rows = rows["items"] if isinstance(rows, dict) else rows
        entry = next(e for e in rows if e["model"]["id"] == model.id)
        assert (entry["printable_file"] or {}).get("id") == expected

    # A batch of a model.
    batch = PrintBatch(model_id=both.id, name="b", quantity=1)
    assert await batches._resolve_file_id(db, get_settings(), batch) == mine.id
    with pytest.raises(HTTPException) as exc:
        await batches._resolve_file_id(
            db, get_settings(), PrintBatch(model_id=only.id, name="b", quantity=1)
        )
    assert exc.value.detail == library.ONLY_AI_MADE

    # The key API's list, which Home Assistant and the extension pick from.
    key = await client.post("/api/settings/api-keys", json={"label": "k", "scopes": ["read"]})
    headers = {"X-API-Key": key.json()["key"]}
    for model, expected in ((both, [mine.id]), (only, [])):
        r = await client.get(f"/api/ext/v2/models/{model.id}/printables", headers=headers)
        assert [f["file_id"] for f in r.json()] == expected

    # A person choosing the very file may still queue it.
    r = await client.post("/api/queue", json={"file_id": ai_only.id})
    assert r.status_code == 201, r.text
    assert ai.id != mine.id


async def test_queue_remaining_skips_ai_slices(authenticated_client, db_session, seed_file):
    both, mine, _ = await _with_ai_slice(db_session, seed_file, "pb", own=True)
    only, _, _ = await _with_ai_slice(db_session, seed_file, "po", own=False)
    pid = await _project(authenticated_client, both.id, only.id)
    r = await authenticated_client.post(f"/api/projects/{pid}/queue-remaining", json={})
    assert r.status_code == 200, r.text
    assert [s["reason"] for s in r.json()["skipped"]] == [library.ONLY_AI_MADE]
    entries = list(await db_session.scalars(select(PrintQueueEntry)))
    assert [e.file_id for e in entries] == [mine.id]


async def test_the_mark_follows_who_sliced(
    authenticated_client, db_session, seed_file, monkeypatch, sliced_3mf_bytes
):
    def fetch(session, settings, digest, dest, suffix):
        (dest / f"x{suffix}").write_bytes(b"solid")
        return dest / f"x{suffix}"

    monkeypatch.setattr("app.services.derivatives.fetch_blob_to_temp", fetch)
    monkeypatch.setattr(slicing, "client_from_config", lambda c: FakeClient(sliced_3mf_bytes))
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    model, source, recipe = await _setup(db_session, seed_file, "mark")

    async def run(via: str, recipe_id: int = recipe.id) -> File:
        job = SliceJob(id=uuid.uuid4(), file_id=source.id, recipe_id=recipe_id, via=via)
        db_session.add(job)
        await db_session.commit()
        await anyio.to_thread.run_sync(slicing.slice_job, str(job.id))
        await db_session.refresh(job)
        assert job.state == "done", job.error
        return await db_session.get(File, job.sliced_file_id, populate_existing=True)

    first = await run("key")
    assert library.is_ai_made(first.source_meta)
    # The person slices the same: the same file, no longer AI's.
    mine = await run("app")
    assert mine.id == first.id and not library.is_ai_made(mine.source_meta)
    mine.source_meta = {"note": "kept"}
    await db_session.commit()
    # AI again: nothing about the person's row changes.
    again = await run("connection")
    assert again.id == mine.id and again.source_meta == {"note": "kept"}


async def test_a_new_version_keeps_the_mark(authenticated_client, db_session, seed_file):
    model, mine, _ = await _with_ai_slice(db_session, seed_file, "ver", own=True)
    r = await authenticated_client.post(f"/api/models/{model.id}/revisions", json={})
    assert r.status_code == 201, r.text
    rows = await db_session.scalars(select(File).where(File.revision_id == r.json()["id"]))
    marks = {f.rel_path: library.is_ai_made(f.source_meta) for f in rows}
    assert marks["ai.gcode.3mf"] and not marks["mine.gcode.3mf"]


async def test_a_tool_upload_is_marked(authenticated_client, db_session, seed_file):
    client = authenticated_client
    model = (await client.post("/api/models", json={"name": "up"})).json()
    key = await client.post(
        "/api/settings/api-keys", json={"label": "k", "scopes": ["read", "library"]}
    )
    headers = {"X-API-Key": key.json()["key"]}
    vid = model["current_revision"]["id"]
    r = await client.put(
        f"/api/ext/v2/library/versions/{vid}/files",
        params={"path": "t.gcode.3mf"},
        content=b"x",
        headers=headers,
    )
    assert r.status_code < 300, r.text
    row = await db_session.get(File, r.json()["file_id"])
    assert row.source_meta == {library.AI_MADE: "upload"}


async def test_source_picks_ignore_names(authenticated_client, db_session, seed_file):
    client = authenticated_client
    model, source, _ = await _setup(db_session, seed_file, "names")
    revision = await db_session.get(library.Revision, source.revision_id)
    model.current_revision_id = revision.id
    newer = await seed_file(model, revision, "zzz.stl", b"newer")
    await db_session.commit()

    async def pick() -> int:
        items = (await client.get("/api/models")).json()["items"]
        return next(m for m in items if m["id"] == model.id)["best_slicer_file"]["id"]

    assert await pick() == newer.id
    newer.rel_path = "000.stl"
    await db_session.commit()
    assert await pick() == newer.id

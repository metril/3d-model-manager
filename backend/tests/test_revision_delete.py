"""Old revisions: to the trash, back, and gone."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text

from app.config import get_settings
from app.models import File, Model, Note, PendingStorageDelete, PrintJob, PrintQueueEntry, Revision
from app.models.enums import PrintJobState, QueueState
from app.services import revision_delete
from app.services.mcp_guard import Origin, over_mcp
from app.tasks.trash import purge_expired

pytestmark = pytest.mark.usefixtures("library_root")


async def _setup(client, db, seed_file, backend):
    """A model with revisions 1 (same.stl, gone.stl) and 2 (a copy of same.stl)."""
    r = await client.post("/api/models", json={"name": "thing"})
    assert r.status_code == 201, r.text
    model = await db.get(Model, r.json()["id"])
    first = await db.get(Revision, model.current_revision_id)
    same = await seed_file(model, first, "same.stl", b"same")
    gone = await seed_file(model, first, "gone.stl", b"gone")
    r = await client.post(f"/api/models/{model.id}/revisions", json={})
    assert r.status_code == 201, r.text
    second = r.json()["id"]
    extra = await db.scalar(
        select(File).where(File.revision_id == second, File.rel_path == "gone.stl")
    )
    backend.delete(extra.storage_path)
    await db.delete(extra)
    await db.commit()
    copy = await db.scalar(select(File).where(File.revision_id == second))
    ids = {
        "model": model.id,
        "slug": model.slug,
        "first": first.id,
        "second": second,
        "copy": copy.id,
        "same": same.id,
        "gone": gone.id,
    }
    return ids, (same.storage_path, gone.storage_path)


async def _listed(client, ids) -> list[int]:
    r = await client.get(f"/api/models/{ids['model']}/revisions")
    return [v["id"] for v in r.json()]


async def _purge(client, ids):
    return await client.post("/api/trash/revisions/purge", json={"ids": [ids["first"]]})


async def test_trash_hides_and_restore_returns(
    authenticated_client, db_session, seed_file, backend
):
    client = authenticated_client
    ids, paths = await _setup(client, db_session, seed_file, backend)
    r = await client.post(
        "/api/notes", json={"model_id": ids["model"], "revision_id": ids["first"], "body": "x"}
    )
    assert r.status_code == 201, r.text
    note = r.json()["id"]
    assert (await client.delete(f"/api/revisions/{ids['first']}")).status_code == 204

    assert await _listed(client, ids) == [ids["second"]]
    for url in (
        f"/api/revisions/{ids['first']}",
        f"/api/revisions/{ids['first']}/diff/{ids['second']}",
        f"/api/revisions/{ids['first']}/assembly",
        f"/api/revisions/{ids['first']}/guide",
        f"/api/files/{ids['gone']}/download",
    ):
        assert (await client.get(url)).status_code == 404, url
    assert (await client.patch(f"/api/notes/{note}", json={"body": "y"})).status_code == 404
    assert (await client.delete(f"/api/revisions/{ids['first']}")).status_code == 404
    assert all(backend.exists(p) for p in paths)

    listing = (await client.get("/api/trash")).json()
    (row,) = listing["revisions"]
    assert (row["id"], row["number"], row["size_bytes"]) == (ids["first"], 1, 8)
    assert row["model_slug"] == ids["slug"] and row["purge_at"]

    r = await client.post("/api/trash/revisions/restore", json={"ids": [ids["first"]]})
    assert r.json() == {"count": 1}, r.text
    assert await _listed(client, ids) == [ids["first"], ids["second"]]
    model = await db_session.get(Model, ids["model"], populate_existing=True)
    assert model.current_revision_id == ids["second"]
    assert (await client.get(f"/api/files/{ids['gone']}/download")).status_code == 200
    assert (await _purge(client, ids)).status_code == 404  # not in the trash


async def test_purge_keeps_shared_content_and_history(
    authenticated_client, db_session, seed_file, backend
):
    client = authenticated_client
    ids, paths = await _setup(client, db_session, seed_file, backend)
    jobs = [PrintJob(file_id=ids[n], state=PrintJobState.FINISHED) for n in ("same", "gone")]
    db_session.add_all(jobs)
    db_session.add(Note(model_id=ids["model"], revision_id=ids["first"], body="x"))
    await db_session.commit()
    job_ids = [j.id for j in jobs]

    assert (await client.delete(f"/api/revisions/{ids['first']}")).status_code == 204
    r = await _purge(client, ids)
    assert r.json() == {"count": 1}, r.text

    db_session.expire_all()
    assert [(await db_session.get(PrintJob, i)).file_id for i in job_ids] == [ids["copy"], None]
    assert not any(backend.exists(p) for p in paths)
    assert backend.exists((await db_session.get(File, ids["copy"])).storage_path)
    assert await db_session.get(Revision, ids["first"]) is None
    assert await db_session.scalar(select(func.count(Note.id))) == 0
    assert await db_session.scalar(select(func.count(PendingStorageDelete.id))) == 0


async def test_current_unknown_and_mcp_are_refused(
    authenticated_client, db_session, seed_file, backend
):
    ids, _ = await _setup(authenticated_client, db_session, seed_file, backend)
    r = await authenticated_client.delete(f"/api/revisions/{ids['second']}")
    assert r.status_code == 409, r.text
    r = await authenticated_client.delete("/api/revisions/999999")
    assert r.status_code == 404, r.text
    with over_mcp(Origin(via="mcp")):
        for call in (
            revision_delete.trash_revision(db_session, None, ids["first"]),
            revision_delete.trash_older(db_session, None, ids["model"]),
            revision_delete.restore(db_session, None, [ids["first"]]),
            revision_delete.purge(db_session, get_settings(), None, [ids["first"]]),
        ):
            with pytest.raises(HTTPException) as refused:
                await call
            assert refused.value.status_code == 403


@pytest.mark.parametrize("kind", ["queue", "print"])
async def test_in_use_is_refused(authenticated_client, db_session, seed_file, backend, kind):
    ids, _ = await _setup(authenticated_client, db_session, seed_file, backend)
    if kind == "queue":
        db_session.add(
            PrintQueueEntry(
                model_id=ids["model"], file_id=ids["gone"], position=1, state=QueueState.WAITING
            )
        )
    else:
        db_session.add(PrintJob(file_id=ids["gone"], state=PrintJobState.PRINTING))
    await db_session.commit()
    for method, url in (
        ("DELETE", f"/api/revisions/{ids['first']}"),
        ("POST", f"/api/models/{ids['model']}/revisions/delete-older"),
    ):
        r = await authenticated_client.request(method, url)
        assert r.status_code == 409, r.text
    assert await _listed(authenticated_client, ids) == [ids["first"], ids["second"]]


async def test_delete_older_keeps_numbers(authenticated_client, db_session, seed_file, backend):
    client = authenticated_client
    ids, paths = await _setup(client, db_session, seed_file, backend)
    third = (await client.post(f"/api/models/{ids['model']}/revisions", json={})).json()["id"]
    url = f"/api/models/{ids['model']}/revisions/delete-older"
    r = await client.post(url)
    assert (r.status_code, r.json()) == (200, {"deleted": 2}), r.text
    assert (await client.post(url)).json() == {"deleted": 0}
    assert await _listed(client, ids) == [third]
    r = await client.post(f"/api/models/{ids['model']}/revisions", json={})
    assert r.json()["number"] == 4
    assert (await client.post("/api/trash/purge-all")).json() == {"count": 2}
    assert not any(backend.exists(p) for p in paths)


async def test_model_in_trash(authenticated_client, db_session, seed_file, backend):
    client = authenticated_client
    ids, paths = await _setup(client, db_session, seed_file, backend)
    assert (await client.delete(f"/api/revisions/{ids['first']}")).status_code == 204
    assert (await client.delete(f"/api/models/{ids['slug']}")).status_code == 204
    assert (await client.get("/api/trash")).json()["revisions"] == []
    assert (await _purge(client, ids)).status_code == 404

    r = await client.post("/api/trash/restore", json={"ids": [ids["model"]]})
    assert r.status_code == 200, r.text
    assert await _listed(client, ids) == [ids["second"]]  # still in the trash

    assert (await client.delete(f"/api/models/{ids['slug']}")).status_code == 204
    r = await client.post("/api/trash/purge", json={"ids": [ids["model"]]})
    assert r.status_code == 200, r.text
    assert not any(backend.exists(p) for p in paths)


async def test_auto_purge(authenticated_client, db_session, seed_file, backend):
    ids, paths = await _setup(authenticated_client, db_session, seed_file, backend)
    r = await authenticated_client.delete(f"/api/revisions/{ids['first']}")
    assert r.status_code == 204
    assert purge_expired() == 0
    await db_session.execute(
        text("update revisions set deleted_at = :t where id = :i"),
        {"t": datetime.now(UTC) - timedelta(days=45), "i": ids["first"]},
    )
    await db_session.commit()
    assert purge_expired() == 1
    assert not any(backend.exists(p) for p in paths)


async def test_trash_beside_a_new_revision(authenticated_client, db_session, seed_file, backend):
    ids, _ = await _setup(authenticated_client, db_session, seed_file, backend)
    made, deleted = await asyncio.gather(
        authenticated_client.post(f"/api/models/{ids['model']}/revisions", json={}),
        authenticated_client.post(f"/api/models/{ids['model']}/revisions/delete-older"),
    )
    assert (made.status_code, deleted.status_code) == (201, 200), made.text + deleted.text
    assert made.json()["id"] in await _listed(authenticated_client, ids)

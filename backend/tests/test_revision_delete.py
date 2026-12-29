"""Old revisions: to the trash, back, and gone."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, status
from sqlalchemy import func, select, text

from app.config import get_settings
from app.db import get_sessionmaker
from app.models import (
    File,
    Model,
    Note,
    PendingStorageDelete,
    PrintBatch,
    PrintJob,
    PrintQueueEntry,
    Project,
    ProjectItem,
    Revision,
)
from app.models.enums import PrintJobState, QueueState
from app.services import dispatcher, library, revision_delete
from app.services.mcp_guard import Origin, over_mcp
from app.tasks.base import sync_session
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


def _user_of(kind, ids, file_id):
    if kind == "draft batch":
        return PrintBatch(name="b", model_id=ids["model"], file_id=file_id, quantity=1)
    if kind == "project":
        return Project(name="p")
    return PrintQueueEntry(
        model_id=ids["model"], file_id=file_id, position=1, state=QueueState(kind)
    )


async def _use(db, kind, ids, file_id):
    row = _user_of(kind, ids, file_id)
    db.add(row)
    await db.flush()
    if kind == "project":
        db.add(
            ProjectItem(
                project_id=row.id,
                kind="part",
                name="x",
                quantity=1,
                position=0,
                model_id=ids["model"],
                file_id=file_id,
            )
        )
    await db.commit()


@pytest.mark.parametrize("kind", ["draft batch", "project", "failed", "skipped"])
async def test_what_would_become_a_model_line_is_refused(
    authenticated_client, db_session, seed_file, backend, kind
):
    client = authenticated_client
    ids, paths = await _setup(client, db_session, seed_file, backend)
    await _use(db_session, kind, ids, ids["gone"])
    r = await client.delete(f"/api/revisions/{ids['first']}")
    assert r.status_code == 409 and r.json()["detail"], r.text
    assert await _listed(client, ids) == [ids["first"], ids["second"]]


async def test_purge_refuses_and_auto_purge_skips(
    authenticated_client, db_session, seed_file, backend
):
    client = authenticated_client
    ids, paths = await _setup(client, db_session, seed_file, backend)
    third = (await client.post(f"/api/models/{ids['model']}/revisions", json={})).json()["id"]
    url = f"/api/models/{ids['model']}/revisions/delete-older"
    assert (await client.post(url)).json() == {"deleted": 2}
    await _use(db_session, "project", ids, ids["gone"])  # came to use it after the trashing
    r = await _purge(client, ids)
    assert r.status_code == 409 and "project" in r.json()["detail"], r.text
    assert (await client.post("/api/trash/purge-all")).status_code == 409

    await db_session.execute(
        text("update revisions set deleted_at = :t where id <> :i"),
        {"t": datetime.now(UTC) - timedelta(days=45), "i": third},
    )
    await db_session.commit()
    assert purge_expired() == 1  # revision 2 goes, revision 1 is in use
    db_session.expire_all()
    assert await db_session.get(Revision, ids["first"]) is not None
    assert await db_session.get(Revision, ids["second"]) is None
    assert backend.exists(paths[1])


async def test_copy_in_the_same_purge_does_not_count(
    authenticated_client, db_session, seed_file, backend
):
    client = authenticated_client
    ids, _ = await _setup(client, db_session, seed_file, backend)
    await client.post(f"/api/models/{ids['model']}/revisions", json={})
    await _use(db_session, "failed", ids, ids["same"])
    # revision 3 still has the content, so both older ones may go
    r = await client.post(f"/api/models/{ids['model']}/revisions/delete-older")
    assert r.json() == {"deleted": 2}, r.text


async def test_finished_batch_keeps_its_prints(
    authenticated_client, db_session, seed_file, backend
):
    client = authenticated_client
    ids, _ = await _setup(client, db_session, seed_file, backend)
    batch = PrintBatch(
        name="b", model_id=ids["model"], file_id=ids["gone"], quantity=2, status="active"
    )
    db_session.add(batch)
    await db_session.flush()
    db_session.add_all(
        PrintQueueEntry(
            model_id=ids["model"],
            file_id=ids["gone"],
            position=n,
            state=QueueState.DONE,
            batch_id=batch.id,
        )
        for n in (1, 2)
    )
    await db_session.commit()
    batch_id = batch.id
    assert (await client.delete(f"/api/revisions/{ids['first']}")).status_code == 204
    r = await _purge(client, ids)
    assert r.json() == {"count": 1}, r.text

    out = (await client.get(f"/api/batches/{batch_id}")).json()
    assert (out["status"], out["file_id"], out["progress"]["done"]) == ("done", None, 2), out
    assert (await client.post(f"/api/batches/{batch_id}/dispatch")).status_code == 409
    r = await client.post("/api/queue", json={"model_id": ids["model"]})
    assert r.status_code == 201, r.text  # a new bare entry, not one of the finished


async def test_queueing_waits_for_the_trashing(
    authenticated_client, db_session, seed_file, backend
):
    ids, _ = await _setup(authenticated_client, db_session, seed_file, backend)
    async with get_sessionmaker()() as trashing, get_sessionmaker()() as queueing:
        await trashing.execute(select(Model.id).where(Model.id == ids["model"]).with_for_update())
        await trashing.execute(
            text("update revisions set deleted_at = now() where id = :i"), {"i": ids["first"]}
        )
        held = asyncio.create_task(library.hold_live_file(queueing, ids["gone"]))
        await asyncio.sleep(0.5)
        assert not held.done()
        await trashing.commit()
        with pytest.raises(HTTPException) as refused:
            await held
        assert refused.value.status_code == status.HTTP_404_NOT_FOUND


async def test_trash_names_the_owner(
    member_client, authenticated_client, db_session, member, admin_user
):
    r = await member_client.post("/api/models", json={"name": "mine"})
    mid, first = r.json()["id"], r.json()["current_revision"]["id"]
    await member_client.post(f"/api/models/{mid}/revisions", json={})
    assert (await member_client.delete(f"/api/revisions/{first}")).status_code == 204
    (row,) = (await member_client.get("/api/trash")).json()["revisions"]
    assert row["created_by_user_id"] == member.id

    # no longer theirs: still listed for them, not theirs to purge
    model = await db_session.get(Model, mid)
    model.created_by_user_id = admin_user.id
    await db_session.commit()
    (row,) = (await member_client.get("/api/trash")).json()["revisions"]
    assert row["created_by_user_id"] == admin_user.id
    r = await member_client.post("/api/trash/revisions/purge", json={"ids": [first]})
    assert r.status_code == 403, r.text
    assert (await member_client.post("/api/trash/purge-all")).json() == {"count": 0}


async def test_trash_moves_what_may_still_print_to_the_live_copy(
    authenticated_client, db_session, seed_file, backend
):
    client = authenticated_client
    ids, _ = await _setup(client, db_session, seed_file, backend)
    for kind in ("draft batch", "project", "failed", "skipped"):
        await _use(db_session, kind, ids, ids["same"])
    assert (await client.delete(f"/api/revisions/{ids['first']}")).status_code == 204
    for column in (PrintBatch.file_id, ProjectItem.file_id, PrintQueueEntry.file_id):
        assert set(await db_session.scalars(select(column))) == {ids["copy"]}, column


async def test_refusal_keeps_another_users_batch_name(
    authenticated_client, db_session, seed_file, backend, member
):
    ids, _ = await _setup(authenticated_client, db_session, seed_file, backend)
    await _use(db_session, "draft batch", ids, ids["gone"])
    doomed = [await db_session.get(File, ids["gone"])]
    for perms, said in ((set(), "a batch uses"), ({"queue:review"}, "batch 'b' uses")):
        ctx = SimpleNamespace(is_admin=False, can=perms.__contains__, user=member)
        with pytest.raises(HTTPException) as refused:
            await db_session.run_sync(
                revision_delete._refuse_lost, ctx, ids["model"], [ids["first"]], doomed
            )
        assert refused.value.detail.startswith(said), refused.value.detail


async def test_dispatch_takes_the_model_before_the_entry(
    authenticated_client, db_session, seed_file, backend
):
    ids, _ = await _setup(authenticated_client, db_session, seed_file, backend)
    entry = PrintQueueEntry(
        model_id=ids["model"],
        file_id=ids["copy"],
        sliced_file_id=ids["copy"],
        position=1,
        state=QueueState.READY,
    )
    db_session.add(entry)
    await db_session.commit()
    entry_id = entry.id

    def dispatch() -> bool:
        with sync_session() as s:
            item = s.get(PrintQueueEntry, entry_id)
            # nothing past the re-select runs: the entry is held by then
            return dispatcher._dispatch(s, get_settings(), None, item, [1], None, None)

    mine = select(PrintQueueEntry).where(PrintQueueEntry.id == entry_id)
    async with get_sessionmaker()() as trashing:
        await trashing.execute(select(Model.id).where(Model.id == ids["model"]).with_for_update())
        sending = asyncio.create_task(asyncio.to_thread(dispatch))
        await asyncio.sleep(0.5)
        assert not sending.done()
        row = await trashing.scalar(mine.with_for_update(nowait=True))  # not held by dispatch
        row.state = QueueState.HELD
        await trashing.commit()
    assert await sending is False

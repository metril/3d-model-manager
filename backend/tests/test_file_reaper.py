"""Reaper for unverified files whose store job failed long ago."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import File
from app.services import file_reaper, spool
from app.storage.local import LocalStorageBackend
from app.tasks import base

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def _upload(client: httpx.AsyncClient, model: dict, name: str) -> int:
    r = await client.put(
        "/api/uploads",
        params={
            "model_id": model["id"],
            "revision_id": model["current_revision"]["id"],
            "rel_path": name,
        },
        content=name.encode() * 3,
    )
    assert r.status_code == 201, r.text
    return r.json()["file_id"]


async def test_reaps_only_old_failed_unverified_files(
    authenticated_client: httpx.AsyncClient,
    backend: LocalStorageBackend,
    db_session: AsyncSession,
) -> None:
    m = (await authenticated_client.post("/api/models", json={"name": "Reap Me"})).json()
    old_failed = await _upload(authenticated_client, m, "a.stl")
    old_running = await _upload(authenticated_client, m, "b.stl")
    new_failed = await _upload(authenticated_client, m, "c.stl")
    verified = await _upload(authenticated_client, m, "d.stl")
    replacer = await _upload(authenticated_client, m, "e.stl")
    await db_session.execute(
        text(
            "insert into files (revision_id, blob_hash, rel_path, storage_path, verified_at) "
            "select revision_id, blob_hash, rel_path || '.replaced-' || repeat('0a', 16), "
            "storage_path, verified_at "
            "from files where id = :i"
        ),
        {"i": replacer},
    )
    await db_session.execute(
        text("update jobs set created_at = :t where subject_id = :i"),
        {"t": datetime.now(UTC) - timedelta(hours=2), "i": replacer},
    )
    old = datetime.now(UTC) - timedelta(hours=2)
    recent = datetime.now(UTC) - timedelta(minutes=5)
    for fid, state, at, unverify in [
        (old_failed, "failed", old, True),
        (old_running, "running", old, True),
        (new_failed, "failed", recent, True),
        (verified, "failed", old, False),
    ]:
        if unverify:
            await db_session.execute(
                text("update files set verified_at = null where id = :i"), {"i": fid}
            )
        await db_session.execute(
            text("update jobs set state = :s, created_at = :t where subject_id = :i"),
            {"s": state, "t": at, "i": fid},
        )
    # A final reason: an upload that can still be stored is never reaped.
    await db_session.execute(
        text("update jobs set error = 'hash mismatch: x' where state = 'failed'")
    )
    await db_session.commit()
    key = (await db_session.get(File, old_failed)).storage_path
    job_id = await db_session.scalar(
        text("select id from jobs where subject_id = :i"), {"i": old_failed}
    )
    spool_file = spool.spool_path(get_settings(), job_id)
    spool_file.parent.mkdir(parents=True, exist_ok=True)
    spool_file.write_bytes(b"x")
    assert backend.exists(key)

    with base.sync_session() as s:
        assert file_reaper.reap_unverified_files_sync(s, get_settings()) == 2

    db_session.expire_all()
    left = set((await db_session.execute(select(File.id))).scalars())
    assert left == {old_running, new_failed, verified, replacer}
    assert backend.exists(key)  # never stored: the object there may not be its own
    assert not spool_file.exists()
    assert backend.exists((await db_session.get(File, replacer)).storage_path)


async def test_reaps_unjobbed_unverified_files(
    authenticated_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    m = (await authenticated_client.post("/api/models", json={"name": "No Job"})).json()
    old = await _upload(authenticated_client, m, "a.stl")
    fresh = await _upload(authenticated_client, m, "b.stl")
    stored = await _upload(authenticated_client, m, "c.stl")
    old_key = (await db_session.get(File, old)).storage_path
    LocalStorageBackend(get_settings().library_root).delete(old_key)
    for fid in (old, fresh, stored):
        await db_session.execute(text("delete from jobs where subject_id = :i"), {"i": fid})
        await db_session.execute(
            text("update files set verified_at = null where id = :i"), {"i": fid}
        )
    await db_session.execute(
        text("update files set created_at = :t where id = :i"),
        {"t": datetime.now(UTC) - timedelta(hours=2), "i": old},
    )
    await db_session.execute(
        text("update files set created_at = :t where id = :i"),
        {"t": datetime.now(UTC) - timedelta(hours=2), "i": stored},
    )
    await db_session.commit()

    with base.sync_session() as s:
        assert file_reaper.reap_unverified_files_sync(s, get_settings()) == 1

    db_session.expire_all()
    assert set((await db_session.execute(select(File.id))).scalars()) == {fresh, stored}
    # bytes present and matching: verified, not reaped
    assert (await db_session.get(File, stored)).verified_at is not None

"""Admin endpoints for the leftover blob sweep."""

from __future__ import annotations

import pytest

from app.services import blob_sweep
from app.tasks.base import sync_session
from tests.test_blob_sweep import _blob

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


async def test_cleanup_endpoints_admin_only(authenticated_client, viewer_client):
    with sync_session() as s:
        _blob(s, "api1")
        s.commit()
    r = await authenticated_client.get("/api/admin/blobs/leftovers")
    assert r.status_code == 200 and r.json()["count"] >= 1
    assert (await viewer_client.get("/api/admin/blobs/leftovers")).status_code == 403
    assert (await viewer_client.post("/api/admin/blobs/leftovers/cleanup")).status_code == 403
    r = await authenticated_client.post("/api/admin/blobs/leftovers/cleanup")
    assert r.status_code == 200 and r.json()["deleted"] >= 1
    after = (await authenticated_client.get("/api/admin/blobs/leftovers")).json()
    assert after["count"] == 0 and after["last_run_at"] and after["last_deleted"] >= 1


async def test_cleanup_conflicts_while_running(authenticated_client, redis_url):
    from app.services.redis_pool import get_sync_redis

    lock = get_sync_redis(redis_url).lock(blob_sweep.LOCK_KEY, timeout=30)
    assert lock.acquire(blocking=False)
    try:
        r = await authenticated_client.post("/api/admin/blobs/leftovers/cleanup")
        assert r.status_code == 409
    finally:
        lock.release()

"""Q7 update checker: GitHub release fetch, version compare, cache, route."""

from __future__ import annotations

import httpx
import respx

from app.config import get_settings
from app.services import updates
from app.services.ops_settings import set_update_cache_sync
from app.tasks import base
from app.tasks.ops import updates_check


def test_is_newer():
    assert updates.is_newer("v1.2.0", "1.1.9")
    assert not updates.is_newer("v1.2.0", "1.2.0")
    assert not updates.is_newer("v1.0", "dev")
    assert not updates.is_newer(None, "1.0")


@respx.mock
async def test_check_caches_and_route_serves(authenticated_client, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "1.0.0")
    get_settings.cache_clear()
    respx.get(updates.RELEASES_URL).respond(
        json={"tag_name": "v1.1.0", "html_url": "https://gh/rel", "body": "notes"}
    )
    out = updates_check.delay().get()
    assert out["update_available"] is True
    r = await authenticated_client.get("/api/system/update")
    body = r.json()
    assert body["latest"] == "v1.1.0" and body["current"] == "1.0.0"
    assert body["url"] == "https://gh/rel" and body["notes"] == "notes"
    assert body["update_available"] is True


@respx.mock
async def test_fetch_failure_is_cached_as_error(authenticated_client):
    respx.get(updates.RELEASES_URL).mock(side_effect=httpx.ConnectError("x"))
    with base.sync_session() as s:
        cache = updates.check(s, get_settings())
    assert cache["error"] and cache["update_available"] is False
    assert (await authenticated_client.get("/api/system/update")).json()["error"]


async def test_route_without_cache(authenticated_client, monkeypatch):
    monkeypatch.setattr(updates_check, "delay", lambda *a, **k: None)
    r = await authenticated_client.get("/api/system/update")
    assert r.status_code == 200 and r.json()["latest"] is None


@respx.mock
async def test_route_recomputes_after_upgrade(authenticated_client, monkeypatch):
    """A cache written by an older release must not keep the badge lit."""
    monkeypatch.setenv("APP_VERSION", "1.0.0")
    get_settings.cache_clear()
    respx.get(updates.RELEASES_URL).respond(json={"tag_name": "v1.1.0"})
    assert updates_check.delay().get()["update_available"] is True
    monkeypatch.setenv("APP_VERSION", "1.1.1")  # upgraded past the cached latest
    get_settings.cache_clear()
    body = (await authenticated_client.get("/api/system/update")).json()
    assert body["current"] == "1.1.1" and body["update_available"] is False


async def test_stale_cache_enqueues_once_and_hides_old_latest(authenticated_client, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(updates_check, "delay", lambda *a, **k: calls.append(1))
    monkeypatch.setenv("APP_VERSION", "1.1.1")
    get_settings.cache_clear()
    with base.sync_session() as s:
        set_update_cache_sync(s, {"latest": "v1.0.0", "url": "u", "error": None})
    for _ in range(2):
        body = (await authenticated_client.get("/api/system/update")).json()
        assert (
            body["latest"] is None
            and body["update_available"] is False
            and body["checking"] is True
        )
    assert len(calls) == 1  # deduped by the Redis lock


async def test_stale_cache_disabled_does_not_enqueue(authenticated_client, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(updates_check, "delay", lambda *a, **k: calls.append(1))
    monkeypatch.setenv("APP_VERSION", "1.1.1")
    get_settings.cache_clear()
    with base.sync_session() as s:
        set_update_cache_sync(s, {"latest": "v1.0.0"})
    await authenticated_client.put("/api/settings/ops", json={"update_check_enabled": False})
    body = (await authenticated_client.get("/api/system/update")).json()
    assert body["checking"] is False and calls == []


@respx.mock
async def test_check_now_endpoint(authenticated_client, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "1.0.0")
    get_settings.cache_clear()
    respx.get(updates.RELEASES_URL).respond(json={"tag_name": "v1.2.0", "html_url": "https://gh/r"})
    r = await authenticated_client.post("/api/admin/updates/check")
    assert r.status_code == 200
    assert r.json()["latest"] == "v1.2.0" and r.json()["update_available"] is True


async def test_git_token_is_not_sent_to_a_new_server(authenticated_client):
    url = "/api/settings/ops"
    body = {"git_provider": "gitea", "git_base_url": "https://git.test", "git_token": "t"}
    assert (await authenticated_client.put(url, json=body)).status_code == 200
    r = await authenticated_client.put(url, json={"git_base_url": "https://evil.test"})
    assert r.status_code == 422 and "token" in r.json()["detail"]
    same = {"git_base_url": "https://git.test/", "git_token": "***", "git_repo": "o/r"}
    assert (await authenticated_client.put(url, json=same)).status_code == 200

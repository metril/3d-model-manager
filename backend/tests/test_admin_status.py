"""GET /admin/status: unified service health."""

import json
import time

import httpx
import pytest
import redis as redis_lib
import respx

from app.services import service_status as ss


async def test_admin_only(viewer_client: httpx.AsyncClient) -> None:
    assert (await viewer_client.get("/api/admin/status")).status_code == 403


async def test_status_shape_and_heartbeats(
    authenticated_client: httpx.AsyncClient,
    redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ss, "_inspect_workers", lambda: {"w1": {"io"}, "w2": {"cpu", "io"}})
    r = redis_lib.Redis.from_url(redis_url)
    r.delete(ss.CACHE_KEY)
    r.set(ss.BEAT_KEY, json.dumps({"ts": time.time() - 5}))
    r.set(ss.PRINTERD_KEY, json.dumps({"ts": time.time(), "workers": 2}))
    try:
        body = (await authenticated_client.get("/api/admin/status?refresh=true")).json()
        svc = body["services"]
        # "storage" is listed only while storage locations overlap.
        assert list(svc) == [k for k in ss.ORDER if k != "storage"]
        assert svc["db"]["state"] == "ok" and svc["db"]["version"]
        assert svc["redis"]["ok"] is True
        assert svc["worker_io"]["ok"] and svc["worker_cpu"]["ok"]
        assert svc["beat"]["ok"] is True
        assert svc["printerd"]["ok"] is True and "2 printer" in svc["printerd"]["detail"]
        assert svc["slicer"]["state"] in ("off", "ok", "down")
        assert svc["orcaslicer"]["state"] == "off"
        assert svc["virtual_printer"]["state"] == "down"  # no status published in tests
        assert svc["smtp"]["state"] == "off" and svc["spoolman"]["state"] == "off"
        assert all(s["checked_at"] > 0 for s in svc.values())
        assert body["overall"] == "down"

        # cached within the TTL: a heartbeat going stale is not seen until expiry
        r.set(ss.BEAT_KEY, json.dumps({"ts": time.time() - 999}))
        cached = (await authenticated_client.get("/api/admin/status")).json()
        assert cached["services"]["beat"]["ok"] is True
        fresh = (await authenticated_client.get("/api/admin/status?refresh=true")).json()
        assert fresh["services"]["beat"]["state"] == "down"
    finally:
        r.delete(ss.CACHE_KEY, ss.BEAT_KEY, ss.PRINTERD_KEY)
        r.close()


async def test_missing_workers_and_probe_timeout(
    authenticated_client: httpx.AsyncClient,
    redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom() -> dict:
        raise RuntimeError("broker gone")

    monkeypatch.setattr(ss, "_inspect_workers", boom)
    r = redis_lib.Redis.from_url(redis_url)
    try:
        svc = (await authenticated_client.get("/api/admin/status?refresh=true")).json()["services"]
        assert svc["worker_io"] == {**svc["worker_io"], "ok": False, "state": "down"}
        assert svc["worker_io"]["detail"] == "RuntimeError"
        assert svc["worker_cpu"]["state"] == "down"
    finally:
        r.delete(ss.CACHE_KEY)
        r.close()


@respx.mock
async def test_orcaslicer_probe() -> None:
    from app.services.server_config import ServerConfig

    off = await ss._orcaslicer(ServerConfig())
    assert off["orcaslicer"].state == "off"
    cfg = ServerConfig(orcaslicer_enabled=True, orcaslicer_launcher_token="tok")  # noqa: S106
    route = respx.get("http://orcaslicer:3010/health")
    route.respond(200, json={"orcaslicer_running": True})
    assert (await ss._orcaslicer(cfg))["orcaslicer"].state == "ok"
    assert route.calls.last.request.headers["x-launcher-token"] == "tok"
    route.respond(200, json={"orcaslicer_running": False, "crashed": False, "last_exit": None})
    idle = (await ss._orcaslicer(cfg))["orcaslicer"]
    assert (idle.state, idle.detail) == ("ok", "idle")
    route.respond(200, json={"orcaslicer_running": False, "crashed": True, "last_exit": 139})
    crashed = (await ss._orcaslicer(cfg))["orcaslicer"]
    assert crashed.state == "warn"
    assert "139" in crashed.detail
    route.respond(500)
    assert (await ss._orcaslicer(cfg))["orcaslicer"].state == "down"
    route.mock(side_effect=httpx.ConnectError("x"))
    assert (await ss._orcaslicer(cfg))["orcaslicer"].state == "down"

"""``run_internal``: restarts only what changed, wakes on events (no fast polling), publishes
status, never exits on a port conflict."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
import redis as redis_lib

from app.config import get_settings
from app.models.enums import VirtualPrinterMode
from app.virtual_printer import internal as vp_internal
from app.virtual_printer.intake import VpConfig

pytestmark = pytest.mark.usefixtures("library_root", "data_dir", "redis_url")


def spec(i: int, *, name: str = "P", code: str = "11111111") -> vp_internal.InternalSpec:
    return vp_internal.InternalSpec(
        cfg=VpConfig(
            id=i,
            name=name,
            model="N1",
            serial=f"03000A00000000{i}",
            access_code=code,
            mode=VirtualPrinterMode.REVIEW,
            target_printer_id=100 + i,
            created_by_user_id=None,
            internal=True,
        ),
        serial_secondary=f"93000A00000000{i}",
        slot=i,
    )


class Fake:
    """Stands in for InternalService; records its life."""

    log: list[tuple[str, int]] = []
    fail_start: set[int] = set()
    problems_for: set[int] = set()

    def __init__(self, settings, spec_, on_change):
        self.spec = spec_
        self.connected = False
        self._on_change = on_change

    def problems(self):
        return ["port busy"] if self.spec.cfg.id in Fake.problems_for else []

    async def start(self):
        if self.spec.cfg.id in Fake.fail_start:
            raise OSError("boom")
        Fake.log.append(("start", self.spec.cfg.id))

    async def stop(self):
        Fake.log.append(("stop", self.spec.cfg.id))

    async def refresh(self, state):
        Fake.log.append(("refresh", self.spec.cfg.id))
        return True


@pytest.fixture(autouse=True)
def _reset():
    Fake.log, Fake.fail_start, Fake.problems_for = [], set(), set()


async def _until(pred, timeout: float = 10.0):
    end = time.time() + timeout
    while time.time() < end and not pred():
        await asyncio.sleep(0.05)
    assert pred(), "timed out"


def _status(redis_url: str) -> dict | None:
    c = redis_lib.Redis.from_url(redis_url)
    try:
        raw = c.get(vp_internal.STATUS_KEY)
        return json.loads(raw) if raw else None
    finally:
        c.close()


def _publish(redis_url: str, payload: dict) -> None:
    c = redis_lib.Redis.from_url(redis_url)
    c.publish("tdmm:events", json.dumps(payload))
    c.close()


async def test_restarts_only_what_changed_and_wakes_on_events(redis_url):
    wanted = [spec(1), spec(2)]
    loads: list[float] = []

    def load(_s):
        loads.append(time.time())
        return list(wanted)

    stop = asyncio.Event()
    task = asyncio.create_task(
        vp_internal.run_internal(
            get_settings(), load=load, make_internal=Fake, stop=stop, heartbeat_s=600
        )
    )
    await _until(lambda: Fake.log.count(("start", 1)) and Fake.log.count(("start", 2)))
    await _until(lambda: _status(redis_url))  # published after the starts
    st = _status(redis_url)
    assert st and st["running"] and set(st["printers"]) == {"101", "102"}
    n = len(loads)
    await asyncio.sleep(0.5)
    assert len(loads) == n  # nothing polls: the loop sleeps until an event

    wanted[0] = spec(1, name="Renamed")  # one row changes, one is untouched
    _publish(redis_url, {"type": "orcaslicer.printers_changed"})
    await _until(lambda: ("stop", 1) in Fake.log and Fake.log.count(("start", 1)) == 2)
    assert Fake.log.count(("start", 2)) == 1 and ("stop", 2) not in Fake.log

    wanted.pop()  # a printer removed
    _publish(redis_url, {"type": "orcaslicer.printers_changed"})
    await _until(lambda: ("stop", 2) in Fake.log)
    await _until(lambda: set(_status(redis_url)["printers"]) == {"101"})

    # the proxy's own connect/disconnect events do not make it reload
    n = len(loads)
    _publish(redis_url, {"type": "orcaslicer.printers_changed", "source": "proxy"})
    await asyncio.sleep(0.5)
    assert len(loads) == n

    # printer events refresh the mirror of that printer only
    _publish(redis_url, {"type": "printer.delta", "printer_id": 101, "patch": {}})
    await _until(lambda: ("refresh", 1) in Fake.log[-3:])
    stop.set()
    assert await asyncio.wait_for(task, 10) == 0
    assert ("stop", 1) in Fake.log[-1:]
    assert _status(redis_url) is None  # status removed on a clean exit


async def test_port_conflict_and_failed_start_are_errors_not_exits(redis_url):
    Fake.problems_for, Fake.fail_start = {1}, {2}
    stop = asyncio.Event()
    task = asyncio.create_task(
        vp_internal.run_internal(
            get_settings(),
            load=lambda _s: [spec(1), spec(2), spec(3)],
            make_internal=Fake,
            stop=stop,
            heartbeat_s=600,
        )
    )
    await _until(lambda: (_status(redis_url) or {}).get("errors"))  # published after the starts
    assert ("start", 3) in Fake.log
    st = _status(redis_url)
    assert (
        st["errors"] and "port busy" in " ".join(st["errors"]) and "boom" in " ".join(st["errors"])
    )
    assert not task.done()
    stop.set()
    await asyncio.wait_for(task, 10)


async def test_config_read_failure_keeps_running(redis_url):
    calls = []

    def load(_s):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("db down")
        return [spec(1)]

    stop = asyncio.Event()
    task = asyncio.create_task(
        vp_internal.run_internal(
            get_settings(), load=load, make_internal=Fake, stop=stop, heartbeat_s=0.3
        )
    )
    await _until(lambda: ("start", 1) in Fake.log)  # recovered on the heartbeat reload
    stop.set()
    await asyncio.wait_for(task, 10)


async def test_announces_itself_on_start_and_when_its_heartbeat_returns(redis_url):
    c = redis_lib.Redis.from_url(redis_url)
    c.delete(vp_internal.STATUS_KEY)
    ps = c.pubsub(ignore_subscribe_messages=True)
    ps.subscribe("tdmm:events")
    ups: list[dict] = []

    def count() -> int:
        while (msg := ps.get_message(timeout=0.01)) is not None:
            ev = json.loads(msg["data"])
            if ev.get("proxy") == "up":
                ups.append(ev)
        return len(ups)

    stop = asyncio.Event()
    task = asyncio.create_task(
        vp_internal.run_internal(
            get_settings(), load=lambda _s: [], make_internal=Fake, stop=stop, heartbeat_s=0.2
        )
    )
    try:
        await _until(lambda: count() == 1)
        await asyncio.sleep(0.7)
        assert count() == 1  # ordinary heartbeats stay quiet
        c.delete(vp_internal.STATUS_KEY)  # it lapsed (Redis restart, long stall)
        await _until(lambda: count() == 2)
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
        ps.close()
        c.close()

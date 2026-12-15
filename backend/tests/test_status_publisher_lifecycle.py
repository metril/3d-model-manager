import threading

from app.config import get_settings
from app.services.status_publisher import StatusPublisher


def test_stop_with_unstarted_thread_does_not_raise():
    pub = StatusPublisher(get_settings())
    pub._thread = threading.Thread(target=lambda: None)  # created, never started
    pub.stop()  # must not raise "cannot join thread before it is started"


def test_stop_without_start_does_not_raise():
    StatusPublisher(get_settings()).stop()


def test_start_publishes_thread_only_after_started(monkeypatch):
    pub = StatusPublisher(get_settings())
    seen = []
    real_start = threading.Thread.start

    def spy(self):
        seen.append(pub._thread)  # must still be unpublished while starting
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", spy)
    monkeypatch.setattr(pub, "_supervise", lambda: None)
    pub.start()
    assert seen == [None]
    assert pub._thread is not None and pub._thread.ident is not None
    pub.stop()


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict = {}
        self.published: list[dict] = []

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v):
        self.kv[k] = v

    async def publish(self, _ch, data):
        import json

        self.published.append(json.loads(data))


def _publisher(monkeypatch, docs: list[dict]):
    """A StatusPublisher whose status builds return the given docs in turn."""
    from contextlib import asynccontextmanager

    from app.printers.base import state_key
    from app.schemas.printers import PrinterStatusOut
    from app.services import status_publisher as sp

    pub = StatusPublisher(get_settings())
    it = iter(docs)

    class _Db:
        async def get(self, *_a):
            return object()

    @asynccontextmanager
    async def sessions():
        yield _Db()

    async def build(*_a, **_k):
        return PrinterStatusOut(**next(it))

    async def no_deadline(*_a):
        return None

    monkeypatch.setattr(pub, "_sessions", sessions)

    async def cam(*_a, **_k):
        return "off"

    monkeypatch.setattr(sp, "build_status", build)
    monkeypatch.setattr(sp.camera_state, "acamera_state", cam)
    monkeypatch.setattr(pub, "_arm_deadline", no_deadline)
    r = _FakeRedis()
    r.kv[state_key(1)] = "{}"
    return pub, r


def _tray(color, remain=50, slot=0):
    return {
        "slot": slot,
        "color": color,
        "material": "PLA",
        "tray_info_idx": "GFL99",
        "remain_pct": remain,
    }


async def test_orcaslicer_printers_changed_only_when_loaded_filaments_change(monkeypatch):
    online = {"online": True}
    pub, r = _publisher(
        monkeypatch,
        [
            {**online, "trays": [_tray("#161616")]},
            {**online, "trays": [_tray("#161616", remain=40)]},  # only the remaining % moved
            {**online, "trays": [_tray("#FFFFFF", remain=40)]},  # colour changed
        ],
    )
    changed = {"type": "orcaslicer.printers_changed"}
    await pub.refresh(r, 1)
    assert changed in r.published  # first build
    r.published.clear()
    await pub.refresh(r, 1)
    assert changed not in r.published
    await pub.refresh(r, 1)
    assert changed in r.published

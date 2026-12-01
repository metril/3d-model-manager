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

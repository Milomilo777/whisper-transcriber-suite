"""The Live startup deadline should measure actual waiting time."""
from types import SimpleNamespace

from app.services import live_service


def test_clock_correction_does_not_time_out_a_ready_live_worker(monkeypatch):
    worker = live_service.LiveTranscriber("gui.py")
    worker._process = SimpleNamespace(poll=lambda: None)
    wall = [1000.0]
    elapsed = [0.0]
    monkeypatch.setattr(live_service, "time", SimpleNamespace(
        time=lambda: wall[0], monotonic=lambda: elapsed[0],
    ))
    event = worker._ready

    def first_wait_then_ready(timeout):
        if event.is_set():
            return True
        elapsed[0] += timeout
        wall[0] += timeout + 3600
        # Ready arrives after this wait expires, before the next deadline check.
        worker._handle({"event": "ready"})
        return False

    monkeypatch.setattr(event, "wait", first_wait_then_ready)
    worker.wait_ready()
    assert event.is_set() and elapsed[0] < 1


def test_live_worker_already_ready_at_deadline():
    worker = live_service.LiveTranscriber("gui.py")
    worker._process = SimpleNamespace(poll=lambda: None)
    worker._handle({"event": "ready"})
    worker.wait_ready(timeout=0)

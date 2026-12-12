"""Live startup measures elapsed time across clock synchronization."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.services import live_service


def test_live_load_survives_a_forward_clock_correction(monkeypatch):
    service = live_service.LiveTranscriber("gui.py")
    service._process = SimpleNamespace(poll=lambda: None)
    elapsed = 0.0

    def wait(timeout):
        nonlocal elapsed
        elapsed += timeout
        return elapsed >= 0.4

    def wall_clock():
        return 1000.0 + elapsed + (900.0 if elapsed else 0.0)

    clock = SimpleNamespace(time=wall_clock, monotonic=lambda: elapsed)
    monkeypatch.setattr(live_service, "time", clock)
    monkeypatch.setattr(service._ready, "wait", Mock(side_effect=wait))

    service.wait_ready()
    assert elapsed < 1.0

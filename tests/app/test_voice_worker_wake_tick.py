"""Simulate suspension spanning a single wait tick."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.services import voice_clone_service as vcs
from tests.app.test_voice_clone_silence_watchdog import _worker


def test_first_tick_after_sleep_allows_a_healthy_worker_to_answer(monkeypatch):
    worker = _worker(monkeypatch, silence_s=300.0)
    clock = SimpleNamespace(now=1000.0)
    worker._last_seen = clock.now
    monkeypatch.setattr(vcs, "time", SimpleNamespace(monotonic=lambda: clock.now))
    reply = Mock()

    def waiting(timeout):
        if clock.now == 1000.0:
            clock.now += 600.0
            return False
        # The reader gets scheduled just after the first post-wake poll.
        worker._last_seen = clock.now
        request_id, = worker._pending
        worker._handle({"event": "done", "id": request_id, "output_path": "out.wav"})
        return True

    reply.wait.side_effect = waiting
    monkeypatch.setattr(vcs, "threading", SimpleNamespace(Event=lambda: reply))
    result = worker.generate("hello", [], "out.wav", consent_accepted=True)
    assert result["output_path"] == "out.wav"
    assert not worker._killed

"""A voice-clone worker that goes silent is given up on instead of loading forever."""
import io
import threading
from types import SimpleNamespace

import pytest

from app.services import voice_clone_service as vcs


class _FakeProc:
    def __init__(self) -> None:
        self.stdin = io.StringIO()
        self.stdout = None

    def poll(self):
        return None


def _worker(monkeypatch, silence_s: float, *, heartbeats=False) -> vcs.VoiceCloneWorker:
    # Advance the worker's clock on each poll. In the live case, simulate the
    # reader updating last_seen every 50 ms until the reply at one second.
    class ClockEvent(threading.Event):
        elapsed_ms = 0

        def wait(self, timeout=None):
            assert timeout == 0.05
            self.elapsed_ms += 50
            assert self.elapsed_ms < 5000, "silent worker was not stopped"
            if heartbeats:
                w._last_seen = self.elapsed_ms / 1000
                if self.elapsed_ms == 1000:
                    slot, = w._pending.values()
                    slot["result"] = {"ok": True}
                    self.set()
            return self.is_set()

    w = vcs.VoiceCloneWorker("gui.py")
    done = ClockEvent()
    monkeypatch.setattr(vcs, "threading", SimpleNamespace(Event=lambda: done))
    monkeypatch.setattr(vcs, "time", SimpleNamespace(monotonic=lambda: done.elapsed_ms / 1000))
    w._last_seen = -1000.0
    w._process = _FakeProc()  # type: ignore[assignment]
    monkeypatch.setattr(w, "SILENCE_TIMEOUT_S", silence_s)
    monkeypatch.setattr(w, "WAIT_POLL_S", 0.05)
    killed: list[object] = []
    monkeypatch.setattr(vcs.VoiceCloneWorker, "_kill_process_tree", staticmethod(killed.append))
    w._killed = killed  # type: ignore[attr-defined]
    return w


def test_a_silent_worker_is_stopped_with_a_clear_message(monkeypatch):
    w = _worker(monkeypatch, silence_s=0.2)
    with pytest.raises(vcs.VoiceCloneWorkerError, match="stopped responding"):
        w.generate("hi", [], "out.wav", consent_accepted=True)
    assert vcs.time.monotonic() == pytest.approx(0.2)
    assert w._killed  # type: ignore[attr-defined]  # the stuck process tree is ended
    assert not w.is_running()  # the next Generate starts a fresh worker


def test_heartbeats_keep_a_slow_load_alive(monkeypatch):
    w = _worker(monkeypatch, silence_s=0.3, heartbeats=True)
    assert w.generate("hi", [], "out.wav", consent_accepted=True) == {"ok": True}
    assert not w._killed  # type: ignore[attr-defined]

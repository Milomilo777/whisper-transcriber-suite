"""Suspended time is not voice synthesis time or evidence of a wedged process."""
import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import voice_clone_service as service


@pytest.mark.parametrize("gap,heartbeat_first", [(600, False), (7200, True)])
def test_sleep_does_not_kill_healthy_voice_work(monkeypatch, gap, heartbeat_first):
    clock = [1000.0]
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    worker = service.VoiceCloneWorker("gui.py")
    worker._process = SimpleNamespace(stdin=io.StringIO(), poll=lambda: None)
    monkeypatch.setattr(worker, "_kill_process_tree", Mock())

    class Reply:
        polls = 0

        def set(self):
            pass

        def wait(self, timeout):
            self.polls += 1
            if self.polls == 1:
                clock[0] += gap
                if heartbeat_first:
                    worker._last_seen = clock[0]
                return False
            request, = worker._pending
            worker._handle({"event": "done", "id": request,
                            "output_path": "ready.wav", "audio_seconds": 4.0})
            return True

    monkeypatch.setattr(service, "threading", SimpleNamespace(Event=Reply))
    result = worker.generate("Short sentence.", ["sample.wav"], "ready.wav",
                             consent_accepted=True, timeout_s=60)
    assert result["output_path"] == "ready.wav"
    worker._kill_process_tree.assert_not_called()


def test_silence_before_and_after_sleep_still_counts(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    worker = service.VoiceCloneWorker("gui.py")
    worker.SILENCE_TIMEOUT_S = 3
    worker._process = SimpleNamespace(stdin=io.StringIO(), poll=lambda: None)
    monkeypatch.setattr(worker, "_kill_process_tree", Mock())
    gaps = iter([1, 600, 1, 1])

    class Reply:
        def set(self):
            pass

        def wait(self, timeout):
            clock[0] += next(gaps)
            return False

    monkeypatch.setattr(service, "threading", SimpleNamespace(Event=Reply))
    with pytest.raises(service.VoiceCloneWorkerError, match="stopped responding"):
        worker.generate("Hello.", [], "out.wav", consent_accepted=False)
    assert clock[0] == 1603.0

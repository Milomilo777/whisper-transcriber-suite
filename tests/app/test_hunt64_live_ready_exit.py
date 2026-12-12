"""The reader can see both ready and EOF before the starter runs again."""
from types import SimpleNamespace

import pytest

from app.services.live_service import LiveTranscriber, LiveWorkerError


def test_wait_ready_rejects_an_already_exited_model():
    service = LiveTranscriber("gui.py")
    service._process = SimpleNamespace(stdout=iter(['{"event":"ready"}\n']), poll=lambda: 1)
    service._read_loop()
    assert service._dead.is_set()
    assert not service.is_running()

    with pytest.raises(LiveWorkerError):
        service.wait_ready(timeout=1.0)

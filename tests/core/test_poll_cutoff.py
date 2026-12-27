import threading

import pytest

from core import recorder as rec


@pytest.mark.parametrize("late", [0, 320, 1280])
def test_poll_preserves_backlog(monkeypatch, late):
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(rec.time, "time", lambda: 100. + late / 16000)

    class Input:
        read_available = 5120 + late

        def read(self, n):
            return bytes(2 * n), False

    listener = rec._Listener(Input(), 16000, stop, lambda: None, lambda: 100.)
    listener.join(2)
    assert not listener.is_alive()
    blocks = []
    while not listener.ended:
        if block := listener.next_block():
            blocks.append(block)
    assert sum(len(data) for data, _ in blocks) == 10240
    assert any(lost for _, lost in blocks) == bool(late)

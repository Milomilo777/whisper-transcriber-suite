import threading

import pytest

from core import recorder as rec


@pytest.mark.parametrize("late", [0, 320, 1280, 3200])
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
    assert any(lost for _, lost in blocks) == (late > 2000)


@pytest.mark.parametrize("overflow,delay", [(True, .01), (False, .4), (False, 0.)])
def test_final_poll_overwritten(monkeypatch, overflow, delay):
    stop = threading.Event()
    monkeypatch.setattr(rec.time, "time", lambda: 100. + delay)

    class Input:
        @property
        def read_available(self):
            return 2048 if stop.is_set() else 3072

        def read(self, n):
            if stop.is_set():
                return b"CD" * n, overflow
            stop.set()
            return b"AB" * n, False

    listener = rec._Listener(Input(), 16000, stop, lambda: None, lambda: 100.)
    listener.join(2)
    assert not listener.is_alive()
    blocks = []
    while not listener.ended:
        if block := listener.next_block():
            blocks.append(block)
    assert b"".join(data for data, _ in blocks) == b"AB" * 1024 + b"CD" * (0 if delay else 2048)
    assert any(lost for _, lost in blocks) == bool(delay)


def test_overflow_during_stop():
    stop = threading.Event()

    class Input:
        @property
        def read_available(self):
            return 0 if stop.is_set() else 1024

        def read(self, n):
            stop.set()
            return b"CD" * n, True

    listener = rec._Listener(Input(), 16000, stop, lambda: None)
    listener.join(2)
    assert not listener.is_alive()
    assert listener.next_block() == (b"", True)
    assert listener.input_bytes == 0

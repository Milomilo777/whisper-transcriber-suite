"""Stop boundaries with deterministic device and disk stalls."""
import threading
import wave

import pytest

from core import recorder as rec
from tests.core.test_recorder_dead_server import _recorder, _Stream


@pytest.mark.parametrize("queued", [0, 2305, -1])
def test_direct_tail(monkeypatch, tmp_path, queued):
    class Input(_Stream):
        samplerate = 16000
        available = queued

        @property
        def read_available(self):
            return self.available

        def read(self, n):
            assert n <= 1024
            return b"AB" * n, False

    mic = Input(0)
    take = _recorder(monkeypatch, tmp_path, mic, "win32")
    heard = bytearray()

    def tap(block, rate):
        heard.extend(block)
        if len(heard) == 2048:
            take.request_stop()
            mic.available = 9999
            take.request_stop()

    take.on_frames = tap
    take._mic_loop()
    with wave.open(take.stop()) as wav:
        assert wav.readframes(9999) == heard == b"AB" * (1024 + max(0, queued))
    assert take.gap_detected == (queued < 0)


def test_stop_during_write_does_not_abort_tail(monkeypatch, tmp_path):
    class Input(_Stream):
        samplerate = 16000
        read_available = 1024

        def abort(self):
            self.left = 0

    mic = Input(2)
    take = _recorder(monkeypatch, tmp_path, mic, "win32")
    monkeypatch.setattr(rec, "_ABORT_GRACE_S", .01)
    ready = threading.Event()
    release = threading.Event()

    def tap(*_):
        ready.set()
        release.wait(2)

    take.on_frames = tap
    take.start()
    try:
        assert ready.wait(2)
        take.stop(timeout=.05)
        assert mic.left == 1
    finally:
        release.set()
        take._thread.join(2)
    with wave.open(take.stop()) as wav:
        assert wav.getnframes() == 2048


def test_listener_freezes_last_batch():
    stop = threading.Event()

    class Input:
        counts = iter([1024, 2050, 33, 0, 0])

        @property
        def read_available(self):
            return next(self.counts)

        def read(self, n):
            stop.set()
            assert n <= 1024
            return b"AB" * n, False

    listener = rec._Listener(Input(), 16000, stop, lambda: None)
    listener.join(1)
    blocks = []
    while not listener.ended:
        if block := listener.next_block():
            blocks.append(block[0])
    assert list(map(len, blocks)) == [2048, 2048, 2048, 4]

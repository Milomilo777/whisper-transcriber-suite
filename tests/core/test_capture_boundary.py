"""Stop boundaries with deterministic device and disk stalls."""
import threading
import wave

import pytest

from core import recorder as rec
from tests.core.test_recorder_dead_server import _recorder, _Stream


def _prompt_stop(monkeypatch):
    """No time passes between Stop and the count; test_input_cutoff.py covers a late count."""
    monkeypatch.setattr(rec.time, "time", lambda: 100.)
    monkeypatch.setattr(rec, "monotonic", lambda: 50.)


@pytest.mark.parametrize("queued", [0, 2305, -1])
def test_direct_tail(monkeypatch, tmp_path, queued):
    class Input(_Stream):
        samplerate = 16000
        available = queued

        @property
        def read_available(self):
            return self.available

        def read(self, n):
            self.reads += 1
            assert 0 < n <= 1024
            return b"AB" * n, False

    mic = Input(0)
    take = _recorder(monkeypatch, tmp_path, mic, "win32")
    _prompt_stop(monkeypatch)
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
    assert mic.reads == 1 + (max(0, queued) + 1023) // 1024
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
    _prompt_stop(monkeypatch)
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


@pytest.mark.parametrize("initial", [1024, 2048])
def test_listener_freezes_last_batch(initial):
    stop = threading.Event()

    class Input:
        counts = iter([initial, 2050, 33, 0, 0])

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


@pytest.mark.parametrize("hang", [False, True])
def test_final_sync(monkeypatch, tmp_path, caplog, hang):
    take = _recorder(monkeypatch, tmp_path, _Stream(1))
    entered = threading.Event()
    release = threading.Event()
    close = rec._CaptureWave.close

    def slow(wav):
        close(wav)
        entered.set()
        release.wait(2 if hang else .12)

    monkeypatch.setattr(rec._CaptureWave, "close", slow)
    monkeypatch.setattr(rec, "_DISK_TIMEOUT_S", .05 if hang else 1, raising=False)
    take.on_frames = lambda *_: take.request_stop()
    take.start()
    try:
        assert entered.wait(2)
        path = take.stop(timeout=.02)
        assert take.is_running() == hang
        assert bool(take.last_error) == hang
        assert ("phase=disk" in caplog.text) == hang
        assert "incomplete" not in (take.last_error or "")
    finally:
        release.set()
        take._thread.join(2)
    with wave.open(take.stop()) as wav:
        assert wav.readframes(2048) == b"\x05\x00" * 1024


def test_abort_cannot_block_stop(tmp_path, caplog):
    take = rec.Recorder(str(tmp_path / "wedged.wav"))
    release = threading.Event()
    take._thread = threading.Thread(target=release.wait, args=(2,))
    take._thread.start()

    class Driver:
        def abort(self):
            release.wait(1)
            release.set()

    take._stream = Driver()
    try:
        take.stop(timeout=.02)
        assert not release.is_set()
        assert "phase=capture" in caplog.text
    finally:
        release.set()
        take._thread.join(2)


@pytest.mark.parametrize("fault", ["overflow", "error", "short", "dual"])
def test_tail_integrity(monkeypatch, tmp_path, fault):
    class Input(_Stream):
        read_available = 1024
        samplerate = 16000

        def read(self, n):
            self.reads += 1
            if self.reads == 1:
                return b"AB" * n, False
            if fault == "error":
                raise OSError("tail failed")
            return b"CD" * (0 if fault == "short" else n), fault == "overflow"

    take = _recorder(monkeypatch, tmp_path, Input(0), "win32")
    _prompt_stop(monkeypatch)
    heard = bytearray()

    def tap(block, rate):
        heard.extend(block)
        take.request_stop()
        if fault == "dual":
            take.startup_cancel.set()

    take.on_frames = tap
    take._mic_loop()
    with wave.open(take.stop()) as wav:
        assert wav.readframes(3000) == heard == b"AB" * 1024 + b"CD" * (1024 if fault == "dual" else 0)
    assert take.gap_detected == (fault != "dual")


def test_linux_read_delayed_after_click(monkeypatch, tmp_path):
    class Input(_Stream):
        @property
        def read_available(self):
            return [1024, 3200, 0, 0, 0, 0][self.reads]

        def read(self, n):
            self.reads += 1
            take.request_stop()
            take._stopped_at -= .2
            return b"AB" * n, False

    take = _recorder(monkeypatch, tmp_path, Input(0))
    take._mic_loop()
    with wave.open(take.stop()) as wav:
        assert 1024 <= wav.getnframes() <= 2048


def test_delayed_linux_poll_at_stop(monkeypatch, tmp_path):
    class Input(_Stream):
        @property
        def read_available(self):
            take.request_stop()
            take._stopped_at -= .2
            return max(0, 3200 - self.reads * 1024)

        def read(self, n):
            self.reads += 1
            return b"AB" * n, False

    take = _recorder(monkeypatch, tmp_path, Input(0))
    take._mic_loop()
    with wave.open(take.stop()) as wav:
        assert wav.getnframes() <= 1024


def test_delayed_playback_snapshot(monkeypatch, tmp_path):
    from tests.core.test_loopback_idle_stop import Loopback, install

    class Input(Loopback):
        def get_read_available(self):
            if len(self.available) == 2:
                self.release.wait(.1)
            return super().get_read_available()

    stream = Input()
    stream.available = [240, 120, 120]
    install(monkeypatch, stream)
    take = rec.Recorder(str(tmp_path / "play.wav"), mode="loopback")

    def tap(*_):
        take.request_stop()
        take.startup_cancel.set()

    take.on_frames = tap
    take._loopback_loop()
    assert stream.requested_frames == [240, 120]

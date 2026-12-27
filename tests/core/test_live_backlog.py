"""Stop and marks while the Linux listener is ahead of the WAV writer."""
import sys
from types import SimpleNamespace

from core import live, recorder
from tests.timing import HANG_TIMEOUT


def _backlog(tmp_path, monkeypatch, action):
    class Mic:
        samplerate = 8192
        left = 32768

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        @property
        def read_available(self):
            if not self.left:
                raise OSError("device removed")
            return self.left

        def read(self, n):
            self.left -= n
            return bytes(n * 2), False

        def abort(self):
            pass

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(RawInputStream=lambda **kw: Mic()))
    monkeypatch.setattr(recorder, "sys", SimpleNamespace(platform="linux"))
    session = live.LiveSession(lambda _: "", str(tmp_path))
    device = session._recorder = recorder.Recorder(output_path=str(tmp_path / "take.wav"), mode="mic")
    original = recorder._CaptureWave.writeframes
    listeners = []
    start = recorder._Listener.start

    def listen(listener):
        listeners.append(listener)
        start(listener)

    def write(wav, block):
        if not device._stop_event.is_set():
            listeners[0].join(HANG_TIMEOUT)
            action(session)
            device.request_stop()
            device._abort_stream()
        original(wav, block)

    monkeypatch.setattr(recorder._Listener, "start", listen)
    monkeypatch.setattr(recorder._CaptureWave, "writeframes", write)
    device._mic_loop()
    return session


def test_mark_includes_unwritten_input(tmp_path, monkeypatch):
    session = _backlog(tmp_path, monkeypatch, lambda s: s.mark())
    assert session.marks == [2.5]

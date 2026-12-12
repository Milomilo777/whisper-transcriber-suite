"""A stalled UI must not turn a fixed-duration sample into an open-ended take."""
import sys
import wave
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import voice_clone_tab as tab
from core import recorder, voice_clone


def test_record_sample_caps_pcm_even_when_tk_is_stalled(tmp_path, monkeypatch):
    timers = []
    app = SimpleNamespace(vc_samples=[], vc_recorder=None, vc_busy=False,
                          vc_confirm_open=False, vc_status_var=Mock(), vc_record_btn=Mock(),
                          after=lambda ms, callback: timers.append(callback))
    monkeypatch.setattr(voice_clone, "session_work_dir", lambda: str(tmp_path))

    class Mic:
        samplerate = 16000
        blocks = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, frames):
            self.blocks += 1
            if self.blocks == 125:  # End the simulated stream at eight seconds.
                app.vc_recorder._stop_event.set()
            return b"\x02\x00" * frames, False

    device = {"index": 0, "max_input_channels": 1, "hostapi": 0}
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        query_devices=lambda index, kind: device,
        query_hostapis=lambda index: {"name": "MME"},
        RawInputStream=lambda **kwargs: Mic()))
    # Exercise Recorder.start and defer only the thread dispatch. Deliver
    # capture blocks before allowing Tk to service its first scheduled tick.
    pending = []
    with monkeypatch.context() as deferred:
        deferred.setattr(recorder.threading.Thread, "start", lambda thread: pending.append(thread))
        tab._record_sample(app)
    capture = app.vc_recorder
    assert capture._thread in pending
    capture._thread.run()
    assert capture.last_error is None
    with wave.open(capture.output_path, "rb") as audio:
        limit = tab._SAMPLE_SECONDS * audio.getframerate()
        assert audio.getnframes() == limit
    assert not capture._stop_event.is_set()  # The simulated eight-second stop was never needed.

"""The degraded loopback path must retain right-channel-only speech."""
import array
from contextlib import nullcontext
import math
import sys
from types import SimpleNamespace
import wave

from core import live, recorder


def test_loopback_fallback_keeps_right_channel_in_audio_and_captions(tmp_path, monkeypatch):
    take = str(tmp_path / "session/live-session.wav")
    session = live.LiveSession(lambda path: "right speaker", str(tmp_path / "session"),
                               mode="loopback", keep_recording=True)
    mic = recorder.Recorder(take, mode="loopback", on_frames=session._on_frames)
    session._recorder = mic
    session.recording_path = take
    remaining = 48

    def read(count, **kwargs):
        nonlocal remaining
        remaining -= 1
        if remaining == 0:
            mic._stop_event.set()
        # A 375 Hz right-channel tone completes eight cycles in a 1024-frame read.
        samples = array.array("h")
        for i in range(count):
            samples.extend((0, round(10000 * math.sin(2 * math.pi * 375 * i / 48000))))
        return samples.tobytes()

    stream = SimpleNamespace(get_read_available=lambda: 1024, read=read,
                             stop_stream=lambda: None, close=lambda: None)
    driver = SimpleNamespace(
        get_default_wasapi_loopback=lambda: dict(index=3, maxInputChannels=2,
                                                 defaultSampleRate=48000),
        open=lambda **kwargs: stream,
    )
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", SimpleNamespace(
        PyAudio=lambda: nullcontext(driver), paInt16=8,
    ))
    monkeypatch.setitem(sys.modules, "numpy", None)
    mic._loopback_loop()
    assert remaining == 0 and mic.last_error is None
    session.stop_capture()
    session._consume()
    assert session.wait_drained()
    with wave.open(session.finish_recording(), "rb") as wav:
        assert wav.getnframes() == 48 * 1024
        signal = live.block_rms(wav.readframes(wav.getnframes()))
    captions = [ev.text for ev in session.drain_events() if ev.kind == "text"]
    assert (signal > 0, captions) == (True, ["right speaker"])

def test_cancelled_pair(monkeypatch):
    for fallback in (False, True):
        if fallback:
            monkeypatch.setitem(sys.modules, "numpy", None)
        for left, right, want in [(1000, -1000, 1000), (990, -1000, -1000),
                                  (1000, -990, 1000), (1000, -500, 250)]:
            pcm = array.array("h", [left, right] * 1024).tobytes()
            assert recorder._downmix_to_mono_int16(pcm, 2) == array.array("h", [want] * 1024).tobytes()

"""Live cleanup should not undo the recorder's partial-WAV recovery."""
from contextlib import nullcontext
import errno
from pathlib import Path
import sys
from types import SimpleNamespace
import wave

from app.widgets import live_tab
from core import live, recorder


def test_partial_write_error_keeps_audio_that_never_reached_live(tmp_path, monkeypatch):
    path = tmp_path / "run/live-session.wav"
    session = live.LiveSession(lambda wav: "last answer", str(path.parent))
    mic = recorder.Recorder(str(path), on_frames=session._on_frames)
    session.recording_path = mic.output_path
    session._recorder = mic
    stream = SimpleNamespace(samplerate=16000, read=lambda n: (b"\x00\x20" * n, False))
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        RawInputStream=lambda **kw: nullcontext(stream),
    ))
    original_open = mic._open_wave

    def failing_wav(rate):
        wav = original_open(rate)
        writes = 0

        def writeframes(pcm):
            nonlocal writes
            writes += 1
            if writes == 7:
                wav.writeframes(pcm[:len(pcm) // 2])
                raise OSError(errno.ENOSPC, "disk full")
            wav.writeframes(pcm)

        return SimpleNamespace(writeframes=writeframes, close=wav.close)

    monkeypatch.setattr(mic, "_open_wave", failing_wav)
    mic._mic_loop()
    assert "disk full" in session.capture_error()
    session.stop_capture()
    session._consume()
    assert session.wait_drained()
    with wave.open(str(path), "rb") as saved:
        assert saved.getnframes() == 6 * 1024 + 512
    original = path.read_bytes()
    assert "recording" in session.incomplete_reason
    assert live_tab._finish_recording(session, False) == str(path)
    assert Path(session.recording_path).is_file() and path.read_bytes() == original

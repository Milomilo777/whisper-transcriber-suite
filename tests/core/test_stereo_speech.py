"""A cut or a padded track must hear the same microphone as a full decode."""
from contextlib import ExitStack
import subprocess

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("faster_whisper")

from core import _checkpoint, media_audio, speech_collect, transcriber
from core._proc import new_session_kwargs
from core.task import TranscriptionTask
from tests.core.test_delayed_audio_timeline import needs_ffmpeg, _FFMPEG


@needs_ffmpeg
@pytest.mark.parametrize("mode", ["resume", "range", "late"])
@pytest.mark.parametrize("gain", [-1, 1, 0])
def test_stereo_speech(tmp_path, monkeypatch, mode, gain):
    monkeypatch.setattr(_checkpoint, "scratch_dir", lambda: tmp_path)
    source = str(tmp_path / "گفت‌وگو.mkv")
    delay = 3 if mode == "late" else 0
    subprocess.run([_FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=2:d=7",
                    "-itsoffset", str(delay), "-f", "lavfi", "-i", "sine=sample_rate=16000:duration=4",
                    "-af", f"pan=stereo|c0={abs(gain)}*c0|c1={gain}*c0",
                    "-c:a", "pcm_s16le", "-c:v", "ffv1", source], check=True, **new_session_kwargs())
    with ExitStack() as stack:
        stack.callback(media_audio.drop_decoded_copies)
        if delay:
            task = TranscriptionTask(source)
            transcriber._choose_default_track(task, None)
            assert transcriber._prepare_task_input(task, stack)
            path = transcriber._audio_input(task)
        else:
            end = 3 if mode == "range" else None
            path = transcriber._slice_audio_from(source, 1, tmp_path, end)
        samples = speech_collect.decode_audio(path)
        assert len(samples) == (7 if delay else 2 if mode == "range" else 3) * 16000
        assert not samples[:delay * 16000].any()
        assert abs(samples).max() == pytest.approx(0.125 * abs(gain), abs=.001)
        if not delay and gain != -1:
            assert media_audio.cut_source(source) == source


def test_probe_error_keeps_ffmpeg_fallback(monkeypatch):
    import av

    def eof(*args):
        raise av.error.EOFError(1, "truncated")

    monkeypatch.setattr(speech_collect, "has_own_clock", lambda *args: False)
    monkeypatch.setattr(speech_collect, "use_first_channel", eof)
    assert media_audio.cut_source("truncated.wav") == "truncated.wav"


def test_one_channel_decision_survives_cuts_until_replacement(tmp_path, monkeypatch):
    import os
    import wave

    path = str(tmp_path / "錄音.wav")
    left = np.full(16000, 1200, dtype=np.int16)
    original = speech_collect._cancelled_mix
    calls = []

    def decide(one, mixed):
        calls.append(one)
        return original(one, mixed)

    monkeypatch.setattr(speech_collect, "_cancelled_mix", decide)
    for sign in (-1, 1):
        new = tmp_path / "new.wav"
        with wave.open(str(new), "wb") as out:
            out.setparams((2, 2, 16000, 0, "NONE", ""))
            out.writeframes(np.column_stack([left, left * sign]).tobytes())
        os.utime(new, (1000000000, 1000000000))
        os.replace(new, path)
        assert speech_collect.use_first_channel(path, lambda: None) == (sign == -1)
        speech_collect.write_decoded(path, str(tmp_path / "copy.wav"))
        assert speech_collect.decode_audio(path).max() > .03
    assert len(calls) == 1

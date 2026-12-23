"""Audio that starts later than the picture keeps the picture's clock."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import wave

import numpy as np
import pytest

from core import _checkpoint as cp, diarization, media_audio, transcriber as tr
from core.backends.base import LanguageInfo
from core.paths import bundled_binary
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)

_FFMPEG = bundled_binary("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(
    not (os.path.isfile(_FFMPEG) or shutil.which(_FFMPEG)), reason="needs FFmpeg")


def _video(target: Path, delay: float) -> Path:
    """Eight seconds of picture; a two-second tone that starts ``delay`` seconds in."""
    subprocess.run(
        [_FFMPEG, "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "color=size=64x64:rate=10:duration=8",
         "-itsoffset", str(delay), "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-map", "0:v", "-map", "1:a",
         *(["-r", "25", "-c:v", "mpeg2video", "-c:a", "mp2"] if target.suffix == ".mpg"
           else ["-c:v", "mpeg4", "-c:a", "aac"]), str(target)],
        check=True, capture_output=True,
    )
    return target


def _onset(samples: np.ndarray) -> float:
    return int(np.argmax(np.abs(samples) > 0.02)) / 16000


def _samples(path: str) -> np.ndarray:
    with wave.open(path, "rb") as audio:
        return np.frombuffer(audio.readframes(audio.getnframes()), np.int16) / 32768


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".mkv", ".mp4", ".mov", ".ts"])
def test_the_delay_is_read_from_the_first_audio_packet(tmp_path, suffix):
    assert media_audio.audio_delay(str(_video(tmp_path / f"late{suffix}", 3))) == pytest.approx(3, abs=0.06)
    assert media_audio.audio_delay(str(_video(tmp_path / f"sync{suffix}", 0))) < media_audio.AUDIO_DELAY_MIN


def test_an_unreadable_file_has_no_known_delay(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    assert media_audio.audio_delay(str(broken)) is None


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".mkv", ".mp4", ".ts", ".mpg"])
def test_a_time_range_and_its_speakers_start_with_the_silence(tmp_path, monkeypatch, suffix):
    monkeypatch.setattr(cp, "scratch_dir", lambda: tmp_path)
    source = str(_video(tmp_path / f"late{suffix}", 3))
    try:
        cut = tr._slice_audio_from(source, 1.0, tmp_path, end_seconds=4.5)
        assert _onset(_samples(cut)) == pytest.approx(2, abs=0.06)
        voices, _rate = diarization._prepare_audio_16k_mono(source, clip=(1.0, 4.5))
        assert _onset(voices) == pytest.approx(2, abs=0.06)
    finally:
        media_audio.drop_decoded_copies()


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".mkv", ".mp4", ".ts", ".mpg"])
def test_the_prepared_copy_starts_with_the_silence(tmp_path, suffix):
    copy = media_audio.prepare_audio_track(
        str(_video(tmp_path / f"late{suffix}", 5)), 0, tmp_path, lambda: False)
    assert _onset(_samples(str(copy))) == pytest.approx(5, abs=0.06)


@needs_ffmpeg
def test_no_room_for_the_silence_does_not_stop_the_job(tmp_path, monkeypatch):
    """The decoder can still put the silence in front while it reads the file itself."""
    monkeypatch.setattr(cp, "scratch_dir", lambda: tmp_path / "scratch")
    new_copy = media_audio._new_copy
    monkeypatch.setattr(media_audio, "_new_copy", lambda folder: (new_copy(folder)[0], 65536 + 100_000))
    source = str(_video(tmp_path / "late.mkv", 5))
    for track, refused in ((None, False), (0, True)):
        task = tr.TranscriptionTask(source)
        task.audio_track = track
        with ExitStack() as media:
            if refused:  # the file itself would give the default track, not the chosen one
                with pytest.raises(OSError, match="Not enough free space"):
                    tr._prepare_task_input(task, media)
                continue
            assert tr._prepare_task_input(task, media)
            assert tr._audio_input(task) == source and task._audio_delay == pytest.approx(5, abs=0.06)
        assert not list((tmp_path / "scratch").iterdir())
    from core import speech_collect
    assert _onset(speech_collect.decode_audio(source)) == pytest.approx(5, abs=0.06)


@needs_ffmpeg
def test_a_broken_clock_does_not_fill_the_disk(tmp_path, monkeypatch):
    """A track that says it starts after days is read from its first sound."""
    from core import speech_collect

    monkeypatch.setattr(speech_collect, "SILENCE_MAX", 4.0)
    source = str(_video(tmp_path / "late.mkv", 5))
    task = tr.TranscriptionTask(source)
    with ExitStack() as media:
        assert tr._prepare_task_input(task, media)
        assert tr._audio_input(task) == source and not task._audio_delay
    assert _onset(speech_collect.decode_audio(source)) < 0.1


@needs_ffmpeg
@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp"])
@pytest.mark.parametrize("clip", [None, 1.0])
def test_the_decoder_and_speakers_read_the_picture_clock(endpoint_case, monkeypatch, tmp_path, engine, clip):
    monkeypatch.undo()
    source = _video(tmp_path / "late.mkv", 3)
    cfg = {**tr.config, "transcribe_backend": "faster_whisper", "demucs_enabled": False,
           "denoise_enabled": False, "model_path": "fake", "loop_guard_repeats": 0}
    from contextlib import nullcontext
    monkeypatch.setattr(tr, "config", cfg)
    monkeypatch.setattr(tr, "_runtime_overrides_scope", lambda task: nullcontext(cfg))
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(tr, "MODEL_READY", True)
    monkeypatch.setattr(tr, "PIPELINE", None)
    monkeypatch.setattr(tr, "_apply_language_prior", lambda *a, **kw: None)
    monkeypatch.setattr(tr, "_rescue_collapsed", lambda task, data, *a, **kw: data)
    heard, spoken = [], []

    def hear(path):
        heard.append(_onset(_samples(path)))
        return heard[-1]

    class Model:
        def transcribe(self, audio, **kwargs):
            start = hear(audio)
            return iter([Segment(start, start + 1, "hello", [])]), SimpleNamespace(
                language="en", language_probability=0.9, duration=5.0, duration_after_vad=1.0)

    class Engine:
        def transcribe_to_segments(self, audio, **kwargs):
            start = hear(audio)
            return [{"start": start, "end": start + 1, "text": "hello"}], LanguageInfo("en", 0.9)

    monkeypatch.setattr(tr, "MODEL", Model())
    monkeypatch.setattr(tr, "_get_alt_backend", lambda name, log=None: Engine())
    monkeypatch.setattr(tr, "_run_post_pipeline",
                        lambda task, *a, **kw: spoken.append(_onset(_samples(tr._audio_input(task)))) or 0)
    if engine != "whisper":
        cfg["transcribe_backend"] = engine
    task = tr.TranscriptionTask(str(source))
    task.output_formats = ["json"]
    task.clip_start = clip
    tr.transcribe(task)
    saved = json.loads(Path(task.output_paths[0]).read_text(encoding="utf-8"))
    assert saved[0]["start"] == pytest.approx(3, abs=0.08)
    assert heard == [pytest.approx(3 - (clip or 0), abs=0.08)]
    assert spoken == [pytest.approx(3, abs=0.08)]
    # The file has one track: nothing may claim a track was chosen, or players hide their controls.
    assert task.audio_track is None and "audio_track" not in saved[0]
    assert not list(tmp_path.rglob("audio-copy-*.wav"))


def _prepared(monkeypatch, tmp_path):
    calls = []

    def prepare(source, ordinal, folder, cancelled):
        calls.append(ordinal)
        copy = tmp_path / f"copy{len(calls)}.wav"
        with wave.open(str(copy), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\x00" * 16000 * 14)
        return copy

    monkeypatch.setattr(media_audio, "prepare_audio_track", prepare)
    return calls


@needs_ffmpeg
def test_a_damaged_delayed_file_is_still_prepared(tmp_path):
    source = _video(tmp_path / "late.mkv", 3)
    data = bytearray(source.read_bytes())
    where = len(data) * 3 // 5
    data[where:where + 200] = b"\xff" * 200
    source.write_bytes(data)
    copy = media_audio.prepare_audio_track(str(source), 0, tmp_path, lambda: False)
    assert _onset(_samples(str(copy))) == pytest.approx(3, abs=0.06)
    assert len(_samples(str(copy))) / 16000 > 4


@pytest.mark.parametrize("saved_delay, extra", [(None, 0.0), (None, 2.02), (10.0, 0.0), (10.0, 2.02)])
def test_a_resume_puts_older_progress_on_the_picture_clock(
        endpoint_case, monkeypatch, tmp_path, saved_delay, extra):
    """Progress saved before this rule counted from the first sound.

    Its end plus the delay can be a little after the end of the prepared copy (14 s here).
    """
    _prepared(monkeypatch, tmp_path)
    monkeypatch.setattr(media_audio, "audio_delay", lambda path: 10.0)
    shift = 0.0 if saved_delay is None else 10.0
    task = output_task(endpoint_case)
    task._audio_delay = saved_delay or 0.0
    task._audio_end = 2.0 + extra + shift
    tr._write_periodic_checkpoint(
        task, [{"start": shift, "end": 1.0 + shift, "text": "first words",
                "words": [{"start": shift, "end": 1.0 + shift, "word": "first", "probability": 1.0}]}],
        1.0 + shift, "en", 0.9, None, transcription_completed=True)
    again = output_task(endpoint_case)
    again.resume = True
    assert tr.resume_transcription(again)
    segment = endpoint_case.writes[-1][0]
    assert (segment["start"], segment["end"]) == (10.0, 11.0)
    assert segment["words"][0]["start"] == 10.0


def test_a_resumed_run_does_not_need_the_probe_again(endpoint_case, monkeypatch, tmp_path):
    calls = _prepared(monkeypatch, tmp_path)
    task = output_task(endpoint_case)
    task._audio_delay = 10.0
    tr._write_periodic_checkpoint(task, [{"start": 10.0, "end": 11.0, "text": "x"}], 11.0, "en", 0.9, None,
                                  transcription_completed=True)
    monkeypatch.setattr(media_audio, "audio_delay", lambda path: None)
    assert tr.resume_transcription(output_task(endpoint_case))
    assert calls == [0]

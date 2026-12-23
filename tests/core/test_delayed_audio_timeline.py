"""Audio that starts later than the picture keeps the picture's clock."""
from __future__ import annotations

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
         "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "aac", str(target)],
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
@pytest.mark.parametrize("suffix", [".mkv", ".mp4"])
def test_a_time_range_and_its_speakers_start_with_the_silence(tmp_path, suffix):
    source = str(_video(tmp_path / f"late{suffix}", 3))
    cut = tr._slice_audio_from(source, 1.0, tmp_path, end_seconds=4.5)
    assert _onset(_samples(cut)) == pytest.approx(2, abs=0.06)
    voices, _rate = diarization._prepare_audio_16k_mono(source, clip=(1.0, 4.5))
    assert _onset(voices) == pytest.approx(2, abs=0.06)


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


def _prepared(monkeypatch, tmp_path, *, fail_strict=False):
    calls = []

    def prepare(source, ordinal, folder, cancelled, *, tolerant=False):
        calls.append((ordinal, tolerant))
        if fail_strict and not tolerant:
            raise media_audio.AudioPreparationError("damaged packet")
        copy = tmp_path / f"copy{len(calls)}.wav"
        with wave.open(str(copy), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x01\x00" * 16000 * 14)
        return copy

    monkeypatch.setattr(media_audio, "prepare_audio_track", prepare)
    return calls


def test_a_damaged_delayed_file_is_still_transcribed(endpoint_case, monkeypatch, tmp_path):
    calls = _prepared(monkeypatch, tmp_path, fail_strict=True)
    monkeypatch.setattr(media_audio, "audio_delay", lambda path: 10.0)
    install_model(monkeypatch, [Segment(10.0, 11.0)], duration=14.0)
    task = output_task(endpoint_case)
    tr.transcribe(task)
    assert calls == [(0, False), (0, True)] and task.output_paths


@pytest.mark.parametrize("saved_delay", [None, 10.0])
def test_a_resume_puts_older_progress_on_the_picture_clock(endpoint_case, monkeypatch, tmp_path, saved_delay):
    """Progress saved before this rule counted from the first sound."""
    _prepared(monkeypatch, tmp_path)
    monkeypatch.setattr(media_audio, "audio_delay", lambda path: 10.0)
    shift = 0.0 if saved_delay is None else 10.0
    task = output_task(endpoint_case)
    task._audio_delay = saved_delay or 0.0
    task._audio_end = 2.0 + shift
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
    assert calls == [(0, False)]

"""A track probe that failed says nothing about how many tracks a file has."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from core import diarization, media_audio, transcriber as tr
from core.task import TranscriptionTask
from tests.core.test_delayed_audio_timeline import _FFMPEG, _onset, _samples, needs_ffmpeg
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)

_TWO = {"streams": [
    {"channels": 6, "disposition": {"default": 0}, "tags": {"title": "Commentary"}},
    {"channels": 2, "disposition": {"default": 1}},
]}


def _slow_share(monkeypatch, seconds: float):
    """FFprobe answers after ``seconds``: a shorter limit expires."""
    limits = []

    def probe(source, timeout):
        limits.append(timeout)
        if timeout < seconds:
            raise subprocess.TimeoutExpired("ffprobe", timeout)
        return _TWO

    monkeypatch.setattr(media_audio, "_probe", probe)
    return limits


def test_the_worker_waits_longer_and_takes_the_default_track(tmp_path, monkeypatch):
    limits = _slow_share(monkeypatch, 40)
    task = TranscriptionTask(str(tmp_path / "film.mkv"))
    Path(task.file_path).write_bytes(b"x")
    tr._choose_default_track(task, None)
    assert task.audio_track == 1 and limits[-1] >= 60


def test_the_window_still_gives_up_early(tmp_path, monkeypatch):
    limits = _slow_share(monkeypatch, 40)
    media = tmp_path / "film.mkv"
    media.write_bytes(b"x")
    assert media_audio.probe_audio_tracks(str(media)) == [] and limits == [5]


def test_tracks_that_stay_unknown_are_reported(endpoint_case, monkeypatch):
    _slow_share(monkeypatch, 10_000)
    install_model(monkeypatch, [Segment(0.0, 1.0)])
    task, log = output_task(endpoint_case), []
    tr.transcribe(task, log_cb=log.append)
    assert task.output_paths and task.audio_track is None
    assert [line for line in log if "audio tracks" in line and "first" in line]


def test_an_ordinary_file_is_not_reported(endpoint_case, monkeypatch):
    monkeypatch.setattr(media_audio, "_probe", lambda source, timeout: {"streams": [{"channels": 1}]})
    install_model(monkeypatch, [Segment(0.0, 1.0)])
    log = []
    tr.transcribe(output_task(endpoint_case), log_cb=log.append)
    assert not [line for line in log if "audio tracks" in line]


@needs_ffmpeg
def test_every_step_reads_the_same_track_when_none_was_chosen(tmp_path):
    """FFmpeg alone would take the track with the most channels; the decoder takes the first."""
    source = str(tmp_path / "film.mkv")
    subprocess.run(
        [_FFMPEG, "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "sine=440:duration=2,adelay=1000", "-f", "lavfi", "-i", "sine=440:duration=3",
         "-map", "0:a", "-map", "1:a", "-ac:a:1", "6", "-disposition:a:0", "0", "-disposition:a:1", "0",
         "-c:a", "flac", source], check=True, capture_output=True)
    assert _onset(_samples(tr._slice_audio_from(source, 0.0, tmp_path))) == pytest.approx(1, abs=0.05)
    assert _onset(diarization._prepare_audio_16k_mono(source)[0]) == pytest.approx(1, abs=0.05)
    from core.backends import cloud_stt, google_cloud_stt, nvidia_asr
    assert _onset(nvidia_asr._decode_window(source, 0.0, 3.0)) == pytest.approx(1, abs=0.05)
    for module in (cloud_stt, google_cloud_stt):
        piece = module._encode_chunk_flac(source, 0.0, 3.0)
        try:
            assert _onset(diarization._prepare_audio_16k_mono(piece)[0]) == pytest.approx(1, abs=0.05)
        finally:
            os.unlink(piece)


@needs_ffmpeg
def test_a_repaired_copy_uses_the_default_track(tmp_path):
    source = str(tmp_path / "film.mkv")
    subprocess.run(
        [_FFMPEG, "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "sine=440:duration=2", "-f", "lavfi", "-i", "sine=440:duration=2,adelay=1000",
         "-map", "0:a", "-map", "1:a", "-disposition:a:0", "0", "-disposition:a:1", "default",
         "-c:a", "flac", source], check=True, capture_output=True)
    copy = media_audio.repair_audio(source, None, tmp_path, lambda: False)
    assert copy is not None and _onset(_samples(str(copy.path))) == pytest.approx(1, abs=0.05)

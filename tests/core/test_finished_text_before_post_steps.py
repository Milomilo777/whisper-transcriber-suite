"""Finished text survives everything between the decoder and the written files."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.backends.base import LanguageInfo
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)

_WHOLE = [{"start": 0.0, "end": 1.0, "text": "whole file"}]


def _kept() -> list[Path]:
    return sorted((cp.user_data_dir() / "transcript-recovery").glob("*.output-recovery.json"))


class _Engine:
    def transcribe_to_segments(self, *args, **kwargs):
        return [{"start": 0.0, "end": 1.0, "text": "last words"}], LanguageInfo("en", 0.9)


def _run(engine: str, task, monkeypatch, log=None) -> None:
    if engine == "whisper":
        install_model(monkeypatch, [Segment(0.0, 1.0)], duration=1.988)
        tr.transcribe(task, log_cb=log)
    else:
        tr._transcribe_via_alt_backend(engine, task, None, log, None, backend=_Engine())


def _clip_task(case):
    task = output_task(case)
    task.clip_start = 0.5
    return task


def _whole_file_checkpoint(case) -> bytes:
    task = output_task(case)
    tr._write_periodic_checkpoint(task, list(_WHOLE), 1.0, "en", 0.9, None)
    path = cp.checkpoint_path(str(case.audio))
    return path.read_bytes()


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp", "cloud_stt"])
def test_a_time_range_is_on_disk_before_the_post_steps(endpoint_case, monkeypatch, engine):
    before = _whole_file_checkpoint(endpoint_case)
    task = _clip_task(endpoint_case)
    seen = []

    def post(*args, **kwargs):
        seen.extend(json.loads(path.read_text(encoding="utf-8")) for path in _kept())
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    _run(engine, task, monkeypatch)
    record, = seen
    assert record["segments"][0]["text"] == "last words"
    assert record["segments"][0]["start"] == pytest.approx(0.5)
    assert record["source_path"] == str(endpoint_case.audio)
    assert record["run"]["clip_start"] == 0.5 and record["run"]["clip_end"] is None
    assert record["run"]["source_size"] == endpoint_case.audio.stat().st_size
    # The written files replace the copy; the whole-file progress is not ours.
    assert task.output_paths and not _kept()
    assert cp.checkpoint_path(str(endpoint_case.audio)).read_bytes() == before


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp"])
def test_cancel_during_speaker_detection_keeps_the_time_range(endpoint_case, monkeypatch, engine):
    before = _whole_file_checkpoint(endpoint_case)
    task = _clip_task(endpoint_case)

    def post(*args, **kwargs):
        task.cancelled = True
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    _run(engine, task, monkeypatch)
    saved = Path(task.output_paths.by_format["partial_srt"])
    assert "last words" in saved.read_text(encoding="utf-8")
    assert not _kept(), "one readable copy is enough"
    assert cp.checkpoint_path(str(endpoint_case.audio)).read_bytes() == before


def test_cancel_keeps_the_copy_when_the_subtitles_cannot_be_written(endpoint_case, monkeypatch):
    task = _clip_task(endpoint_case)

    def post(*args, **kwargs):
        task.cancelled = True
        return 0

    def refuse(*args, **kwargs):
        raise OSError("read-only folder")

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    monkeypatch.setattr(tr, "get_writer", refuse)
    _run("whisper", task, monkeypatch)
    assert any("last words" in path.read_text(encoding="utf-8") for path in _kept())


def test_a_death_in_the_post_steps_leaves_the_text_and_says_where(endpoint_case, monkeypatch):
    task = _clip_task(endpoint_case)
    log = []

    def die(*args, **kwargs):
        raise SystemExit(3)

    monkeypatch.setattr(tr, "_run_post_pipeline", die)
    with pytest.raises(SystemExit):
        _run("whisper", task, monkeypatch, log.append)
    kept, = _kept()
    assert any(str(kept) in line for line in log)


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp"])
def test_a_whole_file_whose_checkpoint_failed_is_kept_too(endpoint_case, monkeypatch, engine):
    task = output_task(endpoint_case)
    seen = []

    def refuse(*args, **kwargs):
        raise OSError("checkpoint folder is full")

    monkeypatch.setattr(cp, "write_checkpoint", refuse)
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda *a, **kw: seen.extend(_kept()) or 0)
    _run(engine, task, monkeypatch)
    assert len(seen) == 1 and not _kept()


def test_a_saved_whole_file_needs_no_second_copy(endpoint_case, monkeypatch):
    seen = []
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda *a, **kw: seen.extend(_kept()) or 0)
    _run("whisper", output_task(endpoint_case), monkeypatch)
    assert not seen


def test_a_decoder_error_in_a_time_range_keeps_the_text_before_it(endpoint_case, monkeypatch):
    def broken():
        yield Segment(0.0, 1.0)
        raise RuntimeError("damaged packet")

    install_model(monkeypatch, broken(), duration=1.988)
    with pytest.raises(RuntimeError, match="damaged packet"):
        tr.transcribe(_clip_task(endpoint_case))
    kept, = _kept()
    assert "last words" in kept.read_text(encoding="utf-8")

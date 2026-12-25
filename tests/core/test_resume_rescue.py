"""A resumed run reads skipped speech again in the whole transcript, like a run that was not stopped."""
from __future__ import annotations

import os
import types

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.paths import AudioInputChanged
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)

SAVED = [{"start": 0.0, "end": 4.0, "text": "before the gap"}, {"start": 40.0, "end": 50.0, "text": "after it"}]
FOUND = {"start": 5.0, "end": 9.0, "text": "speech that was skipped"}


@pytest.fixture
def run(endpoint_case, monkeypatch):  # noqa: F811
    """Resume a 60-second file whose saved half has a gap; ``rescue`` stands for the second reading."""
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.0)
    monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (cursor, ""))
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0.0, 9.0, "the rest")], duration=10.0)
    tr._write_periodic_checkpoint(task, SAVED, 50.0, "en", 0.99, None)

    def resume(rescue):
        monkeypatch.setattr(tr, "_rescue_collapsed", rescue)
        return tr.resume_transcription(task)

    return types.SimpleNamespace(task=task, resume=resume, case=endpoint_case, seen=[])


def _texts(cues):
    return [cue["text"] for cue in cues]


def test_the_whole_transcript_is_checked_on_the_whole_recording(run):
    def rescue(task, segments, audio_path, kwargs, want_words, language, duration, *a, **kw):
        run.seen.append((_texts(segments), audio_path, language, duration))
        kw["check_input"]()
        return [segments[0], dict(FOUND), *segments[1:]]

    assert run.resume(rescue)
    assert run.seen == [(["before the gap", "after it", "the rest"], run.task.file_path, "en", 60.0)]
    assert _texts(run.case.writes[-1]) == ["before the gap", FOUND["text"], "after it", "the rest"]


def test_a_transcript_without_a_gap_is_left_alone(run, monkeypatch):
    monkeypatch.setattr("core.collapse_rescue.find_suspect_spans", lambda segments, duration: [])
    monkeypatch.setattr(tr, "_maybe_denoise", lambda path, **kw: run.seen.append(path) or (path, ""))
    assert run.resume(lambda *a, **kw: pytest.fail("nothing to read again"))
    assert len(run.seen) == 1  # the tail
    assert _texts(run.case.writes[-1]) == ["before the gap", "after it", "the rest"]


@pytest.mark.parametrize("replaced", ["the prepared sound", "the recording"])
def test_the_second_reading_hears_the_prepared_sound(run, monkeypatch, tmp_path, replaced):
    prepared = tmp_path / "prepared.wav"
    prepared.write_bytes(b"clean")
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)
    monkeypatch.setattr("core.separator.separate_vocals", lambda path, **kw: str(prepared)
                        if path == run.task.file_path else path)

    def rescue(task, segments, audio_path, *a, **kw):
        run.seen.append(audio_path)
        kw["check_input"]()
        if replaced == "the recording":
            os.utime(task.file_path, (1, 1))
        else:
            prepared.write_bytes(b"another recording")
        with pytest.raises(AudioInputChanged):
            kw["check_input"]()
        return segments

    assert run.resume(rescue)
    assert run.seen == [str(prepared)]


def test_a_replaced_recording_is_not_read(run):
    def rescue(task, segments, *a, **kw):
        os.utime(task.file_path, (1, 1))
        with pytest.raises(AudioInputChanged):
            kw["check_input"]()
        run.seen.append("checked")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run.resume(rescue)
    assert run.seen == ["checked"]


def test_a_cancel_during_the_second_reading_keeps_everything_and_can_go_on(run):
    def rescue(task, segments, *a, **kw):
        task.cancelled = True
        return [segments[0], dict(FOUND), *segments[1:]]

    assert run.resume(rescue)
    saved = cp.load_checkpoint(run.task.file_path)
    assert _texts(saved["segments"]) == ["before the gap", FOUND["text"], "after it", "the rest"]
    assert not saved.get("transcription_completed") and not run.case.writes


def test_a_crash_after_the_second_reading_keeps_the_first_one(run, monkeypatch):
    enforce = tr._enforce_audio_end

    def fail(task, segments, **kw):
        if len(segments) == 4:
            raise MemoryError
        return enforce(task, segments, **kw)

    monkeypatch.setattr(tr, "_enforce_audio_end", fail)
    with pytest.raises(MemoryError):
        run.resume(lambda task, segments, *a, **kw: [segments[0], dict(FOUND), *segments[1:]])
    assert _texts(cp.load_checkpoint(run.task.file_path)["segments"]) == ["before the gap", "after it", "the rest"]

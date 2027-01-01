"""B1: a diarisation failure must reach the UI, not only the console log.

_run_post_pipeline caught diarisation errors and only ``log()``-ed them, so
the job still ended "done" and the transcript was saved without speaker
labels with no user-visible notice. Like the existing ``no_speech`` flag
(core/task.py -> worker "done" event -> app result card), the post pipeline
now sets ``task.speaker_labels_failed`` and the app renders one short notice.
"""
from __future__ import annotations

import sys
import types as _t

import pytest


@pytest.fixture(autouse=True)
def own_folder(monkeypatch, tmp_path):
    """The task has a relative path, and its early copy is written beside it."""
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def transcriber(monkeypatch):
    """Import core.transcriber with faster_whisper stubbed (cheap to load)."""
    if "core.transcriber" not in sys.modules:
        fake_fw = _t.ModuleType("faster_whisper")
        fake_fw.WhisperModel = object  # type: ignore[attr-defined]
        sys.modules.setdefault("faster_whisper", fake_fw)
    import core.transcriber as t
    return t


def _stub_config(monkeypatch, transcriber):
    monkeypatch.setattr(transcriber, "config", {
        "diarization_enabled": True,
        "diarization_num_speakers": -1,
        "diarization_cluster_threshold": 0.5,
        "alignment": "none",
        "hallucination_detect_enabled": False,
        "auto_chapters_enabled": False,
    })


def _stub_diarization(monkeypatch, diarize):
    fake_diar = _t.ModuleType("core.diarization")
    fake_diar.is_available = lambda: True  # type: ignore[attr-defined]
    fake_diar.availability_reason = lambda: ""  # type: ignore[attr-defined]
    fake_diar.diarize = diarize  # type: ignore[attr-defined]
    fake_diar.assign_speakers_to_segments = lambda segs, diar: segs  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "core.diarization", fake_diar)
    import core as _core_pkg
    monkeypatch.setattr(_core_pkg, "diarization", fake_diar, raising=False)


def test_diarization_failure_sets_the_speaker_labels_failed_flag(
    transcriber, monkeypatch
):
    """A diarisation crash must set the task's UI-notice flag."""

    def _boom(*_a, **_k):
        raise RuntimeError("sherpa-onnx exploded")

    _stub_config(monkeypatch, transcriber)
    _stub_diarization(monkeypatch, _boom)
    task = transcriber.TranscriptionTask("talk.wav")

    speaker_count = transcriber._run_post_pipeline(task, [], "en", None)

    assert speaker_count == 0
    assert task.speaker_labels_failed is True


def test_diarization_success_keeps_the_flag_off(transcriber, monkeypatch):
    """A successful diarisation must not mark the run as label-less."""

    _stub_config(monkeypatch, transcriber)
    _stub_diarization(
        monkeypatch,
        lambda *a, **k: [],  # no diar segments, but no failure either
    )
    task = transcriber.TranscriptionTask("talk.wav")

    transcriber._run_post_pipeline(task, [], "en", None)

    assert task.speaker_labels_failed is False


def test_diarization_without_overlap_warns_for_speech_only(transcriber, monkeypatch):
    _stub_config(monkeypatch, transcriber)
    _stub_diarization(monkeypatch, lambda *a, **k: [_t.SimpleNamespace(speaker="Speaker 01")])
    task = transcriber.TranscriptionTask("talk.wav")
    transcriber._run_post_pipeline(task, [{"start": 1, "end": 2, "text": "speech"}], "en", None)
    assert task.speaker_labels_missing and not task.speaker_labels_failed
    transcriber._run_post_pipeline(task, [], "en", None)
    assert not task.speaker_labels_missing


@pytest.mark.parametrize("overlap", [True, False])
def test_clip_counts_only_speakers_in_the_transcript(transcriber, monkeypatch, overlap):
    from core import diarization as diar

    _stub_config(monkeypatch, transcriber)
    monkeypatch.setattr(transcriber, "_release_asr_for_diarization", lambda: None)
    monkeypatch.setattr(diar, "is_available", lambda: True)
    turns = [diar.DiarSegment(0, 10, "A"), diar.DiarSegment(20, 30, "B")]
    monkeypatch.setattr(diar, "diarize", lambda *a, **kw: turns)
    task = transcriber.TranscriptionTask("talk.wav")
    start = 20 if overlap else 30
    task.clip_start, task.clip_end = start, start + 10
    rows = [{"start": start, "end": start + 4, "text": "Hello"}]
    assert transcriber._run_post_pipeline(task, rows, "en", None) == int(overlap)
    assert rows[0].get("speaker") == ("B" if overlap else None)
    assert task.speaker_labels_missing is (not overlap)
    assert task.speaker_labels_failed is False


@pytest.mark.parametrize("available", [False, True])
def test_existing_speakers_survive_local_detection_failure(transcriber, monkeypatch, available):
    from core import diarization as diar

    _stub_config(monkeypatch, transcriber)
    monkeypatch.setattr(transcriber, "_release_asr_for_diarization", lambda: None)
    monkeypatch.setattr(diar, "is_available", lambda: available)
    monkeypatch.setattr(diar, "availability_reason", lambda: "missing model")

    def fail(*args, **kwargs):
        raise RuntimeError("local model error")

    monkeypatch.setattr(diar, "diarize", fail)
    task = transcriber.TranscriptionTask("talk.wav")
    rows = [{"start": 0, "end": 2, "text": "Hello", "speaker": "A"}]
    messages = []
    transcriber._run_post_pipeline(task, rows, "en", messages.append)
    assert rows[0]["speaker"] == "A"
    # The server reports a local failure independently of the saved labels.
    assert task.speaker_labels_failed and not task.speaker_labels_missing
    from core import worker

    events = []
    monkeypatch.setattr(worker, "emit", lambda event, **fields: events.append(fields))
    monkeypatch.setattr(worker, "_report_gpu_fallback", lambda: None)
    monkeypatch.setattr(worker, "record", lambda: None)
    worker._emit_done(task, task.file_path, "test")
    assert not events[0]["speaker_labels_failed"] and not events[0]["speaker_labels_missing"]
    assert any("missing model" in m or "local model error" in m for m in messages)
    assert not any("without speaker labels" in m for m in messages)


@pytest.mark.parametrize("during", [False, True])
@pytest.mark.parametrize("stage", ["speakers", "alignment"])
def test_replacement_audio_cannot_supply_labels_or_timings(
    transcriber, monkeypatch, tmp_path, stage, during
):
    from contextlib import ExitStack
    from core import alignment, diarization as diar

    audio = tmp_path / "talk.wav"
    audio.write_bytes(b"original")
    task = transcriber.TranscriptionTask(str(audio))
    _stub_config(monkeypatch, transcriber)
    transcriber.config["diarization_enabled"] = stage == "speakers"
    transcriber.config["alignment"] = "stable_ts" if stage == "alignment" else "none"
    monkeypatch.setattr(transcriber, "_release_asr_for_diarization", lambda: None)
    monkeypatch.setattr(diar, "is_available", lambda: True)
    monkeypatch.setattr(alignment, "is_available", lambda: True)
    calls = []

    def analyze(path, *args, **kwargs):
        calls.append(path)
        audio.write_bytes(b"replacement")
        if stage == "speakers":
            return [diar.DiarSegment(0, 2, "Other")]
        args[0][0]["words"] = [{"word": "Hello", "start": 1, "end": 2}]
        return True

    monkeypatch.setattr(diar, "diarize", analyze)
    monkeypatch.setattr(alignment, "refine_word_timestamps_in_place", analyze)
    rows = [{"start": 0, "end": 2, "text": "Hello"}]
    with ExitStack() as stack:
        assert transcriber._prepare_task_input(task, stack)
        if not during:
            audio.write_bytes(b"replacement")
        assert transcriber._run_post_pipeline(task, rows, "en", None) == 0
    assert bool(calls) == during
    assert task.speaker_labels_failed == (stage == "speakers")
    assert rows == [{"start": 0, "end": 2, "text": "Hello"}]


def test_diarization_disabled_keeps_the_flag_off(transcriber, monkeypatch):
    """Diarisation being switched off is a choice, not a failure."""
    _stub_config(monkeypatch, transcriber)
    transcriber.config["diarization_enabled"] = False

    task = transcriber.TranscriptionTask("talk.wav")
    transcriber._run_post_pipeline(task, [], "en", None)

    assert task.speaker_labels_failed is False


@pytest.mark.parametrize("labels", [["00"], ["00", "01"], []])
def test_count_assigned_speakers(transcriber, monkeypatch, labels):
    _stub_config(monkeypatch, transcriber)
    turns = [_t.SimpleNamespace(speaker=s) for s in ("00", "01")]
    _stub_diarization(monkeypatch, lambda *a, **k: turns)
    messages = []
    cues = [dict(text="می‌روم", speaker=s) for s in labels * 2]
    task = transcriber.TranscriptionTask("talk.wav")
    assert transcriber._run_post_pipeline(task, cues, "fa", messages.append) == len(labels)
    assert f"Diarisation: {len(labels)} speaker(s) — {', '.join(labels)}" in messages

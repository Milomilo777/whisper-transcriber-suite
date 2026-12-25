"""Finishing a job should retire exactly its own saved progress."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.task import TranscriptionTask, relocate_task
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)


def test_finishing_first_run_keeps_second_worker_progress(endpoint_case, monkeypatch):
    first = output_task(endpoint_case)
    second = output_task(endpoint_case)
    # The first decoder found no speech, so it has no checkpoint of its own.
    install_model(monkeypatch, [])
    saved = []

    def while_first_postprocesses(*args, **kwargs):
        # A second worker starts on the same file during post-processing.
        tr._protect_existing_checkpoint(second, None)
        tr._write_periodic_checkpoint(
            second, [{"start": 0.0, "end": 0.7, "text": "second run"}], 0.7, "en", 0.9, None,
        )
        saved.append(cp.load_owned_checkpoint(second.file_path, second.run_id))
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", while_first_postprocesses)
    tr.transcribe(first)
    assert first.no_speech and first.output_paths and saved[0] is not None
    assert cp.load_owned_checkpoint(second.file_path, second.run_id) == saved[0]


def _save(task, text, *, complete=False):
    tr._write_periodic_checkpoint(
        task, [{"start": 0.0, "end": 0.7, "text": text}], 0.7, "en", 0.9, None,
        transcription_completed=complete,
    )


@pytest.mark.parametrize("competing", [False, True])
def test_selected_resume_advances_even_if_receipt_probe_fails(endpoint_case, monkeypatch, competing):
    original = output_task(endpoint_case)
    _save(original, "before")
    assert original.resume_checkpoint_id
    resumed = output_task(endpoint_case)
    resumed.resume_from_checkpoint = original.resume_checkpoint_id
    with monkeypatch.context() as patch:
        patch.setattr(cp, "has_resume_checkpoint", lambda *args: False)
        _save(resumed, "middle")
    assert cp.load_owned_checkpoint(resumed.file_path, resumed.run_id)["segments"][0]["text"] == "middle"
    if competing:
        other = output_task(endpoint_case)
        tr._protect_existing_checkpoint(other, None)
        _save(other, "other")
    _save(resumed, "last", complete=True)
    expected = "other" if competing else "last"
    assert cp.load_checkpoint(resumed.file_path)["segments"][0]["text"] == expected
    tr._clear_finished_checkpoint(resumed, resumed=True)
    assert cp.has_checkpoint(resumed.file_path) == competing


@pytest.mark.parametrize("complete", [True, False])
def test_fresh_write_preserves_the_foreign_transcript(endpoint_case, complete):
    first, second = output_task(endpoint_case), output_task(endpoint_case)
    first.whisper_task = "translate"
    _save(first, "finished elsewhere", complete=complete)
    path = cp.checkpoint_path(first.file_path)
    original = path.read_bytes()
    tr._protect_existing_checkpoint(second, None)
    assert path.read_bytes() == original
    _save(second, "new partial")
    assert cp.load_owned_checkpoint(second.file_path, second.run_id)
    _save(second, "final", complete=True)
    tr._clear_finished_checkpoint(second)
    assert not path.exists()
    kept, = [
        p for p in path.parent.glob(f"{path.name}.unverified-*") if p.read_bytes() == original
    ]
    assert "finished elsewhere" in cp.recovery_text_path(kept).read_text(encoding="utf-8")


@pytest.mark.parametrize("prior", [False, True])
def test_late_periodic_write_cannot_replace_a_concurrent_run(endpoint_case, prior):
    first, second = output_task(endpoint_case), output_task(endpoint_case)
    tr._protect_existing_checkpoint(first, None)
    if prior:
        _save(first, "initial")
    tr._protect_existing_checkpoint(second, None)
    _save(second, "second worker")
    saved = cp.load_owned_checkpoint(second.file_path, second.run_id)
    assert saved
    _save(first, "delayed write")
    tr._clear_finished_checkpoint(first)
    assert cp.load_owned_checkpoint(second.file_path, second.run_id) == saved


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("replace", [False, True])
def test_unselected_resume_retires_only_consumed_progress(endpoint_case, monkeypatch, legacy, replace):
    task = output_task(endpoint_case)
    _save(task, "original", complete=True)
    path = cp.checkpoint_path(task.file_path)
    if legacy:
        data = cp.load_checkpoint(task.file_path)
        for field in ("resume_id", "owner_run_id", "source_file_stamp", "requested_language"):
            data.pop(field, None)
        path.write_text(json.dumps(data), encoding="utf-8")

    def during_post(*args):
        if replace:
            _save(output_task(endpoint_case), "newer")
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", during_post)
    assert tr.resume_transcription(output_task(endpoint_case))
    if replace:
        assert cp.load_checkpoint(task.file_path)["segments"][0]["text"] == "newer"
    else:
        assert not path.exists()


@pytest.mark.usefixtures("tail_only_decoder")
def test_legacy_tail_cannot_supersede_progress_published_during_decode(endpoint_case, monkeypatch):
    initial, other = output_task(endpoint_case), output_task(endpoint_case)
    _save(initial, "original")
    path = cp.checkpoint_path(initial.file_path)
    data = cp.load_checkpoint(initial.file_path)
    for field in ("resume_id", "owner_run_id", "source_file_stamp", "requested_language"):
        data.pop(field, None)
    path.write_text(json.dumps(data), encoding="utf-8")

    def tail():
        _save(other, "another worker")
        yield Segment(0.1, 0.4, "tail")

    install_model(monkeypatch, tail(), duration=endpoint_case.duration - 0.7)
    task = output_task(endpoint_case)
    assert tr.resume_transcription(task) and task.output_paths
    assert cp.load_owned_checkpoint(other.file_path, other.run_id)["segments"][0]["text"] == "another worker"


@pytest.mark.parametrize("mode", ["locate", "retry", "ordinary", "server"])
def test_success_retires_owned_checkpoint_without_file_ids(endpoint_case, monkeypatch, mode):
    task = output_task(endpoint_case)
    if mode == "locate":
        task = relocate_task(TranscriptionTask("missing.wav"), task.file_path)
        task.output_formats = ["srt"]
    elif mode == "server":
        from core.server.jobs import Job, _ServerTask
        task = _ServerTask(Job("a" * 32, "upload", ["srt"], media_path=task.file_path))
    elif mode == "retry":
        task.retry_output_id = "012345abcdef"
    install_model(monkeypatch, [Segment(0.0, 1.0, "saved speech")])
    # Only the source volume lacks file IDs. Checkpoint storage is ordinary.
    fields = list(endpoint_case.audio.stat())
    fields[1] = 0
    note = cp.note_source_identity
    monkeypatch.setattr(cp, "note_source_identity",
                        lambda path, **kw: note(path, observed=os.stat_result(fields)))
    path = cp.checkpoint_path(task.file_path)

    def check_saved(*args, **kwargs):
        assert cp._has_checkpoint_owner(path, task.run_id)
        assert task.resume_checkpoint_id == ""
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", check_saved)
    tr.transcribe(task)
    assert task.output_paths and all(Path(p).is_file() for p in task.output_paths)
    assert not cp.has_checkpoint(task.file_path)


def test_owner_alone_cannot_retire_a_receipted_generation(endpoint_case):
    first = output_task(endpoint_case)
    newer = output_task(endpoint_case)
    newer.run_id = first.run_id
    _save(newer, "later generation")
    tr._clear_finished_checkpoint(first)
    assert cp.has_resume_checkpoint(newer.file_path, newer.resume_checkpoint_id)


def test_only_the_writer_can_retire_progress_without_file_ids(endpoint_case):
    task = output_task(endpoint_case)
    fields = list(endpoint_case.audio.stat())
    fields[1] = 0
    tr._note_run_identity(task, observed=os.stat_result(fields))
    _save(task, "first")
    _save(task, "second")
    tr._clear_finished_checkpoint(output_task(endpoint_case))
    assert cp.load_checkpoint(task.file_path)["segments"][0]["text"] == "second"
    tr._clear_finished_checkpoint(task)
    assert not cp.has_checkpoint(task.file_path)


@pytest.mark.parametrize("route", ["fresh", "resume", "locate"])
@pytest.mark.parametrize("kind", ["receipt", "legacy", "unreadable"])
def test_quarantine_cannot_move_progress_saved_after_inspection(endpoint_case, monkeypatch, route, kind):
    original = output_task(endpoint_case)
    _save(original, "old track")
    path = cp.checkpoint_path(original.file_path)
    if kind == "legacy":
        data = cp.load_checkpoint(original.file_path)
        data.pop("resume_id")
        path.write_text(json.dumps(data), encoding="utf-8")
    elif kind == "unreadable":
        path.write_bytes(b"{")

    later = output_task(endpoint_case)
    taking_aside = cp.quarantine_checkpoint

    def interleave(*args, **kwargs):
        _save(later, "newer progress")
        assert later.resume_checkpoint_id
        return taking_aside(*args, **kwargs)

    monkeypatch.setattr(cp, "quarantine_checkpoint", interleave)
    task = output_task(endpoint_case)
    task.audio_track = 1
    task.preserve_existing_run = route == "locate"
    with pytest.raises(cp.CheckpointNotKeptError, match="changed"):
        if route == "resume":
            tr.resume_transcription(task)
        else:
            tr._protect_existing_checkpoint(task, None)
    assert cp.has_resume_checkpoint(later.file_path, later.resume_checkpoint_id)
    assert not list(path.parent.glob(path.name + ".unverified-*"))


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_failed_reread_is_not_proof_of_corrupt_progress(endpoint_case, monkeypatch, error):
    import builtins

    fresh, later = output_task(endpoint_case), output_task(endpoint_case)
    path = cp.checkpoint_path(fresh.file_path)
    path.write_bytes(b"{")
    move = cp.quarantine_checkpoint
    original_open = builtins.open

    def deny_read(file, *a, **kw):
        if file == path:
            raise error("share unavailable")
        return original_open(file, *a, **kw)

    def interleave(*a, **kw):
        _save(later, "still resumable")
        with monkeypatch.context() as patch:
            patch.setattr(builtins, "open", deny_read)
            return move(*a, **kw)

    monkeypatch.setattr(cp, "quarantine_checkpoint", interleave)
    with pytest.raises(cp.CheckpointNotKeptError):
        tr._protect_existing_checkpoint(fresh, None)
    assert cp.has_resume_checkpoint(later.file_path, later.resume_checkpoint_id)

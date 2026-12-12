"""Finishing a job should retire exactly its own saved progress."""
from __future__ import annotations

import json

import pytest

from core import _checkpoint as cp, transcriber as tr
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

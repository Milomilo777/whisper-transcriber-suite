"""A late observation cannot identify the input already decoded."""

import os
import wave

from core import _checkpoint as cp, transcriber as tr
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


def test_failed_initial_stat_does_not_grant_a_receipt_for_replacement_media(
    endpoint_case, tmp_path, monkeypatch,
):
    task = output_task(endpoint_case)
    source = endpoint_case.audio
    other = tmp_path / "new.wav"
    with wave.open(str(other), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\1\0" * 48000)

    original_stat = os.stat

    def on_share(path, *args, **kwargs):
        if path == str(source):
            raise OSError("network share temporarily unavailable")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    with monkeypatch.context() as patch:
        patch.setattr(cp.os, "stat", on_share)
        tr._note_run_identity(task)

    # The decoder has consumed the original recording before the first save.
    task._audio_end = endpoint_case.duration
    segments = [{"start": 0.0, "end": 1.0, "text": "From the old recording"}]
    other.replace(source)
    tr._write_periodic_checkpoint(
        task, segments, 1.0, "en", 0.9, None, transcription_completed=True,
    )

    saved = cp.load_checkpoint(task.file_path)
    assert saved["segments"] == segments
    assert saved["source_size"] is None and saved["source_mtime"] is None
    assert not task.resume_checkpoint_id
    assert cp.load_owned_checkpoint(task.file_path, task.run_id) is None


def test_second_task_cannot_relabel_the_first_tasks_segments(endpoint_case, tmp_path):
    first = output_task(endpoint_case)
    tr._note_run_identity(first)
    source = endpoint_case.audio
    original_size = source.stat().st_size
    other = tmp_path / "new.wav"
    other.write_bytes(b"new recording")
    other.replace(source)
    tr._note_run_identity(output_task(endpoint_case))
    tr._write_periodic_checkpoint(
        first, [{"start": 0.0, "end": 1.0, "text": "Old"}], 1.0, "en", 0.9, None,
    )
    saved = cp.load_checkpoint(first.file_path)
    assert saved["source_size"] == original_size
    assert cp.media_identity_problem(saved)


def test_checkpoint_stat_does_not_replace_the_selected_source_tuple(endpoint_case):
    from app.services.transcription_service import transcribe_command
    from core.media_audio import repair_identity
    from core.task import source_unchanged

    task = output_task(endpoint_case)
    chosen = task.source_identity = repair_identity(endpoint_case.audio)
    tr._note_run_identity(task)
    assert source_unchanged(task)
    assert transcribe_command(task)["source_identity"] == list(chosen)
    tr._write_periodic_checkpoint(
        task, [{"start": 0., "end": .4, "text": "kept"}], .4, "en", 1., None,
    )
    assert cp.has_resume_checkpoint(task.file_path, task.resume_checkpoint_id)
    endpoint_case.audio.write_bytes(b"replaced")
    assert not source_unchanged(task)


def test_recording_a_checkpoint_identity_does_not_invent_a_selection(endpoint_case):
    from app.services.transcription_service import transcribe_command

    task = output_task(endpoint_case)
    tr._note_run_identity(task)
    assert "source_identity" not in transcribe_command(task)

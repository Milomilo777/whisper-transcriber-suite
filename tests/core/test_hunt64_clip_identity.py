"""Completed clip uploads should release their in-memory input metadata."""

from core import _checkpoint as cp, transcriber as tr
from core.task import TranscriptionTask
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model,  # noqa: F401
)


def test_finished_clips_release_unique_input_paths(endpoint_case, tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    monkeypatch.setattr(tr.media_audio, "probe_audio_tracks", lambda path: [])
    install_model(monkeypatch, [Segment(0.0, 1.0, "Spoken words")])
    for number in range(3):
        job = tmp_path / f"job-{number}"
        job.mkdir()
        source = job / "upload.wav"
        source.write_bytes(endpoint_case.audio.read_bytes())
        task = TranscriptionTask(str(source))
        task.clip_end = 1.5
        task.output_formats = ["txt"]
        tr.transcribe(task)
        assert task.output_paths
        source.unlink()

    assert not cp._RUN_IDENTITY


def test_clip_keeps_the_whole_file_identity_untouched(endpoint_case, monkeypatch):
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    task = TranscriptionTask(str(endpoint_case.audio))
    cp.note_source_identity(task.file_path)
    prior = dict(cp._RUN_IDENTITY)
    task.clip_end = 1.5
    tr._note_run_identity(task)
    assert cp._RUN_IDENTITY == prior
    assert all(cp._RUN_IDENTITY[key] is stamp for key, stamp in prior.items())

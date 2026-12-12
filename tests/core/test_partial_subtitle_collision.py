"""A failed transcription must not replace an existing subtitle file."""
from __future__ import annotations

from pathlib import Path

import pytest

from core import transcriber as tr
from core.backends.base import PartialResultError
from core.task import TranscriptionTask
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)


def _fail_after_speech(task, text):
    class Backend:
        def transcribe_to_segments(self, *args, **kwargs):
            raise PartialResultError(
                "next chunk failed", [{"start": 0.0, "end": 0.9, "text": text}] if text else [], "en",
            )

    with pytest.raises(PartialResultError, match="next chunk failed"):
        tr._transcribe_via_alt_backend("cloud", task, None, None, None, backend=Backend())


@pytest.mark.parametrize("previous", ["finished", "partial"])
def test_late_failure_preserves_both_subtitles(endpoint_case, monkeypatch, previous):
    media = endpoint_case.audio
    existing = media.with_suffix(".partial.srt")
    if previous == "finished":
        # The normal export of input.partial.wav has the very same name
        # as a failure recovery file for input.wav.
        other = media.with_suffix(".partial.wav")
        other.write_bytes(media.read_bytes())
        task = TranscriptionTask(str(other))
        task.output_formats = ["srt"]
        install_model(monkeypatch, [Segment(0.0, 1.2, "finished transcript")])
        tr.transcribe(task)
        assert existing in [Path(p) for p in task.output_paths]
    else:
        _fail_after_speech(output_task(endpoint_case), "earlier paid text")
    before = existing.read_bytes()
    assert before

    failed = output_task(endpoint_case)
    _fail_after_speech(failed, "newly recovered text")
    assert existing.read_bytes() == before
    assert len(failed.output_paths) == 1
    recovered = Path(failed.output_paths[0])
    assert recovered != existing and recovered.suffix == ".srt"
    assert "newly recovered text" in recovered.read_text(encoding="utf-8")
    from core import worker

    errors = []
    monkeypatch.setattr(worker, "_try_emit_failure", lambda event, data: errors.append(data) or True)
    worker._report_error(RuntimeError("failed"), failed)
    assert errors[0]["outputs"] == [str(recovered)]
    assert errors[0]["recovery_only"] is True
    monkeypatch.setattr(worker, "_try_emit_failure", lambda *a: False)
    monkeypatch.setattr(worker, "_emit_stderr_failure", lambda event, data: errors.append(data) or True)
    worker._report_error(RuntimeError("failed"), failed)
    assert errors[1]["recovery_only"] is True
    failed.cancelled = True
    monkeypatch.setattr(worker, "emit", lambda event, **data: errors.append(data))
    worker._emit_done(failed, failed.file_path, "stop")
    assert errors[-1]["outputs"] == [str(recovered)]
    assert errors[-1]["recovery_only"] is True


def test_empty_recovery_does_not_infer_old_partial(endpoint_case):
    from core.server import jobs
    from tests.core.test_server_jobs_c266 import _manager

    task = output_task(endpoint_case)
    endpoint_case.audio.with_suffix(".partial.srt").write_text("old", encoding="utf-8")
    _fail_after_speech(task, "")
    mgr = _manager(endpoint_case.audio.parent)
    job = jobs.Job(job_id="empty", kind="url", media_path=task.file_path,
                   work_dir=str(endpoint_case.audio.parent), formats=["srt"])
    job.outputs = mgr._collect_outputs(job, task)
    mgr._include_partial_output(job, task)
    assert not job.outputs


@pytest.mark.parametrize("save", [True, False])
def test_server_uses_only_this_runs_partial(tmp_path, monkeypatch, save):
    from core.server import jobs
    from tests.core.test_server_jobs_c266 import _manager, _wait

    def transcribe(task, *args):
        old = Path(task.file_path).with_suffix(".partial.srt")
        old.write_text("older text", encoding="utf-8")
        segments = [{"start": 0.0, "end": 1.0, "text": "new text"}]
        tr._save_partial_subtitles(task, segments, None)
        raise PartialResultError("interrupted", segments)

    if not save:
        def fail(*args):
            raise OSError("full")

        monkeypatch.setattr("core.convert._publish_new_output", fail)
    mgr = _manager(tmp_path, transcribe)
    mgr.start()
    try:
        job_id = mgr.submit_upload("talk.wav", b"RIFF0000", ["srt"])
        job = _wait(mgr, job_id)
        assert job.status == jobs.STATUS_ERROR
        assert mgr.output_path(job_id, "srt") is None
        partial = mgr.output_path(job_id, jobs.PARTIAL_OUTPUT_KEY)
        if save:
            assert Path(partial).name == "talk.partial (1).srt"
            archive = tmp_path / "server_outputs" / job_id[:12] / Path(partial).name
            assert "new text" in archive.read_text(encoding="utf-8")
        else:
            assert partial is None and not job.outputs
    finally:
        mgr.stop()


def test_purge_recognizes_numbered_partial_only_with_media(tmp_path):
    from tests.core.test_server_jobs_c266 import _manager

    mgr = _manager(tmp_path)
    recovered = tmp_path / "talk.partial (2).srt"
    recovered.write_text("kept", encoding="utf-8")
    assert not mgr._protected_files(str(tmp_path), None)
    (tmp_path / "talk.wav").write_bytes(b"media")
    assert mgr._protected_files(str(tmp_path), None) == [str(recovered)]

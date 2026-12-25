"""A device switch keeps the decoded part; a setting that changes the text does not."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.app import App
from core import transcriber as tr
from tests.core.test_hard_worker_death_resume import _app_task, _kill, _resume_enabled
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


def test_completed_resume_with_the_exact_receipt_can_export_on_cpu(endpoint_case, monkeypatch):
    tr.config["device"] = "cuda"
    worker = output_task(endpoint_case)
    tr._write_periodic_checkpoint(
        worker, [{"start": 0.0, "end": 1.0, "text": "Complete transcript"}],
        1.0, "en", 0.9, None, transcription_completed=True,
    )
    failed = _app_task(endpoint_case, worker.run_id)
    app = _kill(monkeypatch, failed)
    assert _resume_enabled(app, failed)
    tr.config["device"] = "cpu"
    app.queue = []
    app._active_dup_in_queue = lambda _: False
    app._task_has_checkpoint = lambda item: App._task_has_checkpoint(app, item)
    app.transcription_service = SimpleNamespace(ensure_worker_ready=lambda _: True)
    App.resume_task(app, failed)
    resumed, = app.queue
    assert resumed.resume_from_checkpoint == worker.resume_checkpoint_id

    def refuse(*args, **kwargs):
        raise AssertionError("Already decoded")

    monkeypatch.setattr(tr, "_slice_audio_from", refuse)
    monkeypatch.setattr(tr, "_whisper_runner", refuse)
    assert tr.resume_transcription(resumed)
    assert resumed.output_paths
    assert all("Complete transcript" in Path(p).read_text(encoding="utf-8") for p in resumed.output_paths)


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("key, before, after, resumes", [
    ("device", "cuda", "cpu", True), ("vad_enabled", True, False, False),
])
def test_partial_resume_continues_on_another_device_but_checks_the_decoding_settings(
    endpoint_case, monkeypatch, key, before, after, resumes,
):
    monkeypatch.setitem(tr.config, key, before)
    worker = output_task(endpoint_case)
    tr._write_periodic_checkpoint(
        worker, [{"start": 0.0, "end": 1.0, "text": "Partial transcript"}],
        1.0, "en", 0.9, None,
    )
    resumed = output_task(endpoint_case)
    resumed.resume_from_checkpoint = worker.resume_checkpoint_id
    assert resumed.resume_from_checkpoint
    monkeypatch.setitem(tr.config, key, after)
    tails = []

    class TailReached(BaseException):
        pass

    def slice_tail(_source, start, *_args, **_kwargs):
        tails.append(start)
        raise TailReached

    monkeypatch.setattr(tr, "_ensure_default_backend_loaded", lambda *_args: None)
    monkeypatch.setattr(tr, "_slice_audio_from", slice_tail)
    if resumes:
        with pytest.raises(TailReached):
            tr.resume_transcription(resumed)
        assert tails == [1.0]  # Only the rest is decoded.
    else:
        assert tr.resume_transcription(resumed) is False and not tails
    assert tr._checkpoint.has_resume_checkpoint(worker.file_path, worker.resume_checkpoint_id)
    assert not resumed.output_paths

"""The error row can adopt only its own resumable progress."""
import pytest

from app.services.transcription_service import TranscriptionService
from app.widgets.tabs import can_resume
from core import transcriber as tr
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


@pytest.mark.parametrize("engine,eligible", [("tinyasr", True), ("whisper_cpp", False)])
def test_dead_worker_receipt(endpoint_case, engine, eligible):
    tr.config["transcribe_backend"] = engine
    worker = output_task(endpoint_case)
    worker.language = "fa"
    tr._write_periodic_checkpoint(worker, [{"start": 0., "end": 1., "text": "می‌شود"}],
                                  1., "fa", 0., None, periodic=True)
    assert worker.published_checkpoint_id
    row = output_task(endpoint_case)
    row.status = "error"
    TranscriptionService._adopt_owned_checkpoint(row)
    assert not can_resume(row)
    row.run_id = worker.run_id
    TranscriptionService._adopt_owned_checkpoint(row)
    assert can_resume(row) is eligible
    assert row.resume_checkpoint_id == worker.resume_checkpoint_id

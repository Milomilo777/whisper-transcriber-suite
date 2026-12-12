"""The special Word writer never targets the ordinary .docx name."""
from pathlib import Path

from app.services.transcription_service import TranscriptionService
from core.transcriber import _smtv_output_path
from tests.core.test_hard_worker_death_resume import _app_task, _kill, _save
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401
from tests.core.test_worker_lifecycle_c251b import _app


def test_unrelated_word_document_cannot_count_as_an_smtv_export(endpoint_case, monkeypatch):
    writer = output_task(endpoint_case)
    writer.output_formats = ["smtv_docx"]
    task = _app_task(endpoint_case, writer.run_id, output_formats=["smtv_docx"])
    task._pre_dispatch_outputs = TranscriptionService(_app())._snapshot_previous_outputs(task)
    receipt = _save(writer)
    assert receipt
    notes = Path(task.file_path).with_suffix(".docx")
    assert not notes.exists()
    assert notes != Path(_smtv_output_path(str(notes.with_suffix("")), "en"))
    notes.write_bytes(b"meeting notes from another program")

    _kill(monkeypatch, task)

    assert task.status == "error"
    assert task.resume_checkpoint_id == receipt
    assert str(notes) not in (task.output_paths or [])

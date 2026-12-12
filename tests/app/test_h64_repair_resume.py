"""Clearing the queue must leave a failed repair's saved transcript resumable."""

from types import SimpleNamespace
import json
from unittest.mock import Mock

from app import app as main
from core import _checkpoint as cp, media_audio, transcriber
from core.history import HistoryDB
from core.task import task_run_options
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


def test_clear_completed_keeps_audio_needed_by_restart_offer(endpoint_case, tmp_path, monkeypatch):
    task = output_task(endpoint_case)
    repair = cp.partials_dir() / "repaired-audio-123-abcd1234.wav"
    repair.write_bytes(endpoint_case.audio.read_bytes())
    task.repair_name = repair.name
    task.repair_identity = media_audio.repair_identity(repair)
    transcriber._write_periodic_checkpoint(
        task, [{"start": 0.0, "end": 1.0, "text": "Already decoded"}],
        1.0, "en", 0.9, None, transcription_completed=True,
    )
    receipt = task.resume_checkpoint_id
    assert receipt and cp.has_resume_checkpoint(task.file_path, receipt)
    saved = cp.load_checkpoint(task.file_path)
    assert not transcriber._checkpoint_track_problem(task, saved)
    task.status = "error"
    db = HistoryDB(tmp_path / "history.db")
    app = SimpleNamespace(
        queue=[task], workers=[], history=db, refresh=Mock(), log=Mock(),
        _when_worker_ready=lambda ready, **kwargs: ready(),
    )
    try:
        row = db.insert_transcription(task.file_path)
        db.finish_transcription(row, "error", run_options={
            **task_run_options(task), "resume_checkpoint_id": receipt,
        })
        main.App.clear_completed(app)
        assert not app.queue
        monkeypatch.setattr(main.messagebox, "askyesno", lambda *args, **kwargs: True)
        main.App._maybe_offer_crash_resume(app)
        restored, = app.queue
        assert restored.resume_from_checkpoint == receipt
        assert not transcriber._checkpoint_track_problem(restored, saved)
    finally:
        db.close()


def test_other_source_checkpoint_holds_the_same_repair(endpoint_case, tmp_path):
    task = output_task(endpoint_case)
    repair = cp.partials_dir() / "repaired-audio-123-abcd1234.wav"
    repair.write_bytes(b"required by the comparison")
    task.repair_name = repair.name
    task.repair_identity = media_audio.repair_identity(repair)
    other = cp.checkpoint_path(str(tmp_path / "other.wav"))
    other.write_text(json.dumps({"repair_name": repair.name, "segments": []}), encoding="utf-8")
    app = SimpleNamespace(queue=[], workers=[])
    main.App._dismiss_repaired_audio(app, task)
    assert repair.exists()
    other.unlink()
    main.App._dismiss_repaired_audio(app, task)
    assert not repair.exists()

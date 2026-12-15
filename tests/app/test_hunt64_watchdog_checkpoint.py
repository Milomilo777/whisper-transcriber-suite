"""An unresponsive worker can have already saved all its text."""
import time
from unittest.mock import Mock

from app.services import transcription_service as ts
from core._checkpoint import load_owned_checkpoint
from core.history import HistoryDB
from tests.core.test_hard_worker_death_resume import _app_task, _resume_enabled, _save
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


def test_watchdog_termination_preserves_resume(endpoint_case, tmp_path, monkeypatch):
    writer = output_task(endpoint_case)
    receipt = _save(writer, completed=True)
    assert receipt
    task = _app_task(endpoint_case, writer.run_id)
    db = HistoryDB(tmp_path / "history.db")
    try:
        task.history_id = db.insert_transcription(task.file_path)
        app = _app(queue=[task], history=db)
        service = ts.TranscriptionService(app)
        monkeypatch.setattr(service, "_post_usage_stats", Mock())
        monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
        proc = _Alive()
        app.workers.append({
            "id": 1, "token": "wedged", "process": proc, "task": task,
            "ready": True, "temporary": False,
            "last_event_at": time.monotonic() - service.LIVENESS_TIMEOUT_S - 1,
        })

        def terminate(worker):
            # A responsive decoder can flush one final save while the
            # watchdog is stopping it. The earlier receipt is now stale.
            nonlocal receipt
            previous = receipt
            receipt = _save(writer, completed=True)
            assert receipt and receipt != previous
            proc.dead = True
            app.worker_events.put({
                "event": "worker_exit", "return_code": -9, "_pid": proc.pid,
                "_worker_id": worker["id"], "_token": worker["token"],
            })

        monkeypatch.setattr(service, "stop_worker", terminate)
        service._poll_once()
        service._poll_once()

        assert proc.dead and task.status == "error"
        assert load_owned_checkpoint(task.file_path, writer.run_id)
        assert _resume_enabled(app, task)
        assert db.list_resumable_transcription_failures()[0]["run_options"]["resume_checkpoint_id"] == receipt
    finally:
        db.close()

"""A finished rerun must still be linked to the original after shutdown."""
from app.services.transcription_service import TranscriptionService
from core.history import HistoryDB
from core.task import TranscriptionTask, task_run_options
from tests.app.test_exit_settles_finished_jobs import _done, _exit, _row, _write
from tests.core.test_worker_lifecycle_c251b import _app


def test_shutdown_links_the_exact_comparison_result(tmp_path):
    task = TranscriptionTask(_write(tmp_path / "talk.wav", "media"))
    original = _write(tmp_path / "talk.json", '[{"start":0,"end":1,"text":"one"}]')
    task.comparison_source = original
    task.output_formats = ["json"]
    task.status = "running"
    db = HistoryDB(tmp_path / "history.db")
    try:
        task.history_id = db.insert_transcription(task.file_path, run_options=task_run_options(task))
        db.mark_transcriptions_closed_by_user([task.history_id])
        app = _app(history=db, queue=[task], workers=[{"id": 1, "task": task, "process": None}])
        result = _write(tmp_path / "talk (1).json", '[{"start":0,"end":1,"text":"two"}]')
        app.worker_events.put(_done(task, [result]))
        app.worker_events.put(_exit())

        assert TranscriptionService(app).settle_done_on_exit() == 1
        assert _row(db, task.history_id)["status"] == "finished"
        assert db.transcript_comparison_for(result) == (original, result, None)
        assert db.transcript_comparison_for(original) == (original, result, None)
    finally:
        db.close()

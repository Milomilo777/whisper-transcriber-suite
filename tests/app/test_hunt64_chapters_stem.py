"""Ordinary recordings can end in '.chapters' before their extension."""
from app.domain.task_outputs import pick_transcript_json
from app.services.transcription_service import TranscriptionService
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.app.test_exit_settles_finished_jobs import _done, _exit, _row, _write
from tests.core.test_worker_lifecycle_c251b import _app


def test_exit_accepts_json_named_after_the_recording(tmp_path):
    task = TranscriptionTask(_write(tmp_path / "meeting.chapters.wav", "media"))
    task.output_formats = ["json"]
    task.status = "running"
    db = HistoryDB(tmp_path / "history.db")
    try:
        task.history_id = db.insert_transcription(task.file_path)
        db.mark_transcriptions_closed_by_user([task.history_id])
        app = _app(history=db, queue=[task], workers=[{"id": 1, "task": task, "process": None}])
        path = _write(tmp_path / "meeting.chapters.json", '[{"start":0,"end":1,"text":"hello"}]')
        assert pick_transcript_json([path], task.file_path, must_exist=True) == path
        app.worker_events.put(_done(task, [path]))
        app.worker_events.put(_exit())

        assert TranscriptionService(app).settle_done_on_exit() == 1
        assert _row(db, task.history_id)["status"] == "finished"
    finally:
        db.close()

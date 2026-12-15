"""Age-based housekeeping must not delete a finished transcript awaiting resume."""

import time
from types import SimpleNamespace

from app import app as desktop
from core import _checkpoint as cp, transcriber as tr
from core.history import HistoryDB
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task


def test_sweep_keeps_accepted_complete_transcript_while_worker_loads(endpoint_case, monkeypatch, tmp_path):
    task = output_task(endpoint_case)
    started = int(time.time())
    later = started + 15 * 86400
    database = tmp_path / "history.db"
    with HistoryDB(database) as history:
        history.insert_transcription(task.file_path, started_at=started)
        segments = [{"start": 0.0, "end": 1.0, "text": "already transcribed"}]
        tr._write_periodic_checkpoint(task, segments, 1.0, "en", 0.9, None, transcription_completed=True)
        assert cp.load_owned_checkpoint(task.file_path, task.run_id)["transcription_completed"]

    monkeypatch.setattr(time, "time", lambda: later)
    with HistoryDB(database) as history:
        assert history.mark_interrupted_on_launch() == 1
        waiting = []
        app = SimpleNamespace(history=history, queue=[], log=lambda message: None,
                              refresh=lambda: None, _when_worker_ready=lambda run, **kw: waiting.append(run))
        monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *args, **kw: True)
        desktop.App._maybe_offer_crash_resume(app)
        ready, = waiting
        cp.sweep_partials()
        assert cp.has_checkpoint(task.file_path)
        ready()
        resumed, = app.queue
        assert resumed.resume
        assert tr.resume_transcription(resumed)
        assert endpoint_case.writes[-1][0]["text"] == "already transcribed"

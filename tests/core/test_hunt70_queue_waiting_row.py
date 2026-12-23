"""A batch file that failed before it started keeps its History row when it is run again.

The row stayed "waiting" beside the new run's row, so the next launch offered to transcribe
a file that had been transcribed already.
"""
from types import SimpleNamespace

import pytest

from app.app import App
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app, _svc


@pytest.mark.parametrize("action", ["rerun", "resume"])
def test_the_new_run_takes_over_the_waiting_row(tmp_path, action):
    audio = tmp_path / "talk.wav"
    audio.write_bytes(b"audio")
    history = HistoryDB(tmp_path / "history.db")
    row = history.record_waiting_batch([(str(audio), "", "transcribe", {})])[0]

    failed = TranscriptionTask(str(audio))
    failed.status = "error"  # "the file changed" or "the model changed", both before dispatch
    failed.waiting_history_id = failed.history_id = row

    app = _app(history=history, output_formats=None)
    app.queue.append(failed)
    app.transcription_service = SimpleNamespace(ensure_worker_ready=lambda _: True)
    app._active_dup_in_queue = lambda _: False
    app._task_has_checkpoint = lambda _: True
    (App._start_reruns if action == "rerun" else App._bulk_resume)(app, [failed])

    service = _svc(app)
    service._dispatch_command_async = lambda *a: None
    service.start_worker()
    app.workers[0]["ready"] = True
    service.dispatch_waiting()

    (only,) = history.list_transcriptions()
    assert (only["id"], only["status"]) == (row, "running")
    history.close()

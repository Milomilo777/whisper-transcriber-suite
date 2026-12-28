"""Re-run takes the failed row's place; the saved progress of that row must stay reachable."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.app import App
from app.services import transcription_service as ts
from core.task import TranscriptionTask


def _app(tmp_path):
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x")
    old = TranscriptionTask(str(media))
    old.status, old.error_reason = "error", "The audio could not be decoded."
    old.resume_checkpoint_id = "receipt-1"
    dismissed: list = []
    app = SimpleNamespace(
        queue=[old], log=lambda _m: None, refresh=lambda: None, workers=[], app_config={}, _closing=False,
        history=SimpleNamespace(cancel_waiting_transcription=dismissed.append,
                                dismiss_interrupted_transcriptions=dismissed.append),
        transcription_service=SimpleNamespace(ensure_worker_ready=lambda _owner: True,
                                              send_control=lambda _task, _action: False),
        _release_waiting_download=lambda _task: None, download_queue=[], dismissed=dismissed,
    )
    app._task_has_checkpoint = lambda task: App._task_has_checkpoint(app, task)  # type: ignore[arg-type]
    app._active_dup_in_queue = lambda path, **kw: App._active_dup_in_queue(app, path, **kw)  # type: ignore[arg-type]
    return app, old


def _rerun(app, old) -> TranscriptionTask:
    import time

    callbacks = []
    app.after = lambda ms, fn: callbacks.append(fn)
    App._start_reruns(app, [old])  # type: ignore[arg-type]
    deadline = time.monotonic() + 5
    while callbacks:
        assert time.monotonic() < deadline
        time.sleep(.01)
        callbacks.pop(0)()
    (new,) = app.queue
    assert new is not old and new.status == "waiting"
    return new


@pytest.mark.parametrize("end", [App.cancel, App.remove_task])
def test_a_rerun_that_never_started_gives_the_old_row_back(tmp_path, end):
    app, old = _app(tmp_path)
    old.waiting_history_id, old.resume_interrupted_ids = 7, (3,)
    end(app, _rerun(app, old))
    assert app.queue == [old]
    assert App._resumable_tasks(app, app.queue) == [old]  # type: ignore[arg-type]
    assert app.dismissed == []  # what the next launch offers is the old row's again


def test_the_old_progress_can_be_resumed_after_the_cancel(tmp_path):
    app, old = _app(tmp_path)
    App.cancel(app, _rerun(app, old))  # type: ignore[arg-type]
    App._bulk_resume(app, [old])  # type: ignore[arg-type]
    (resumed,) = app.queue
    assert resumed.resume and resumed.resume_from_checkpoint == "receipt-1"
    App.remove_task(app, resumed)  # type: ignore[arg-type]
    assert app.queue == [old]


@pytest.mark.parametrize("end,left", [(App.cancel, 1), (App.remove_task, 0)])
def test_without_saved_progress_nothing_comes_back(tmp_path, end, left):
    app, old = _app(tmp_path)
    old.resume_checkpoint_id = ""
    new = _rerun(app, old)
    end(app, new)
    assert app.queue == [new][:left]


def test_a_run_that_started_owns_the_file(tmp_path):
    app, old = _app(tmp_path)
    new = _rerun(app, old)
    new.status = "running"
    App.cancel(app, new)  # type: ignore[arg-type]
    assert app.queue == [new]


def test_a_rerun_that_fails_before_it_starts_leaves_both_rows(tmp_path):
    app, old = _app(tmp_path)
    new = _rerun(app, old)
    new.status = "error"
    ts._end_unstarted(app, new)
    assert app.queue == [old, new]


def test_the_next_launch_still_offers_the_old_progress(tmp_path):
    from core.history import HistoryDB

    app, old = _app(tmp_path)
    app.history = HistoryDB(tmp_path / "h.db")
    try:
        row = app.history.insert_transcription(file_path=old.file_path, model="m", language="", task="transcribe",
                                               run_options={})
        app.history.finish_transcription(row, status="error", output_paths=[], duration_seconds=0.0, language="",
                                         word_count=0, error="x", run_options={"resume_checkpoint_id": "receipt-1"})
        old.history_id = row
        App.cancel(app, _rerun(app, old))  # type: ignore[arg-type]
        assert [r["id"] for r in app.history.list_resumable_transcription_failures()] == [row]
    finally:
        app.history.close()

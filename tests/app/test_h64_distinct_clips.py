"""Two intervals of the same input must survive batch actions and recovery."""

from types import SimpleNamespace
from unittest.mock import Mock

from app import app as main
from core import _checkpoint as cp
from core.history import HistoryDB
from core.task import TranscriptionTask, task_run_options


def _clip(path, start):
    task = TranscriptionTask(str(path))
    task.clip_start = start
    task.clip_end = start + 15.0
    return task


def test_re_run_selected_queues_both_different_clips(tmp_path):
    source = tmp_path / "show.wav"
    source.touch()
    selected = [_clip(source, start) for start in (10.0, 60.0)]
    for task in selected:
        task.status = "finished"
    app = main.App.__new__(main.App)
    app.queue = selected.copy()
    app.refresh = Mock()
    app.log = Mock()
    app.transcription_service = Mock()
    app.transcription_service.ensure_worker_ready.return_value = True
    app._bulk_rerun(selected)

    waiting = [t for t in app.queue if t.status == "waiting"]
    assert {(t.clip_start, t.clip_end) for t in waiting} == {(10, 25), (60, 75)}


def test_recovery_cannot_retire_a_different_unqueued_clip(tmp_path, monkeypatch):
    source = tmp_path / "show.wav"
    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    answer = Mock(return_value=True)
    monkeypatch.setattr(main.messagebox, "askyesno", answer)
    db = HistoryDB(tmp_path / "history.db")
    app = SimpleNamespace(
        history=db, queue=[], log=Mock(), refresh=Mock(),
        _when_worker_ready=lambda ready, **kw: ready(),
    )
    try:
        source.touch()
        db.insert_transcription(str(source), run_options=task_run_options(_clip(source, 10.0)))
        db.mark_interrupted()
        # The drive is missing at startup, so the first interruption is still pending.
        source.unlink()
        main.App._maybe_offer_crash_resume(app)
        answer.assert_not_called()
        source.touch()
        db.insert_transcription(str(source), run_options=task_run_options(_clip(source, 60.0)))
        db.mark_interrupted()
        assert len(db.list_interrupted_transcriptions()) == 2
        assert not cp.has_checkpoint(str(source))

        main.App._maybe_offer_crash_resume(app)
        answer.assert_called_once()
        queued = {t.clip_start for t in app.queue}
        deferred = {r["run_options"]["clip_start"] for r in db.list_interrupted_transcriptions()}
        assert queued and queued | deferred == {10, 60}
        assert queued == {10, 60}
        assert deferred == queued
        assert {t.resume_interrupted_ids[0] for t in app.queue} == {
            row["id"] for row in db.list_interrupted_transcriptions()
        }
        # A second exit before either worker starts must offer both ranges.
        reopened = SimpleNamespace(history=db, queue=[], log=Mock(), refresh=Mock(),
                                   _when_worker_ready=lambda ready, **kw: ready())
        main.App._maybe_offer_crash_resume(reopened)
        assert {t.clip_start for t in reopened.queue} == {10, 60}
        for task in reopened.queue:
            db.insert_transcription(task.file_path, run_options=task_run_options(task),
                                    resume_interrupted_ids=task.resume_interrupted_ids)
        assert not db.list_interrupted_transcriptions()
    finally:
        db.close()


def test_interrupted_located_clip_keeps_its_settings_without_resuming(tmp_path, monkeypatch):
    source = tmp_path / "located.wav"
    source.touch()
    clip = _clip(source, 10.0)
    clip.preserve_existing_run = True
    clip.task_settings = {"word_timestamps": False}
    monkeypatch.setattr(main.messagebox, "askyesno", lambda *a, **kw: True)
    with HistoryDB(tmp_path / "history.db") as db:
        db.insert_transcription(str(source), run_options=task_run_options(clip))
        db.mark_interrupted()
        app = SimpleNamespace(history=db, queue=[], log=Mock(), refresh=Mock(),
                              _when_worker_ready=lambda ready, **kw: ready())
        main.App._maybe_offer_crash_resume(app)
        restored, = app.queue
        assert not restored.resume
        assert restored.task_settings == clip.task_settings

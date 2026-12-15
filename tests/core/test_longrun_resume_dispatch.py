"""Every accepted checkpoint needs a recovery path until worker dispatch."""
import time
from types import SimpleNamespace

import pytest

from app import app as ui
from core import _checkpoint as cp
from core.history import HistoryDB


@pytest.mark.parametrize("action", ["decline", "cancel", "dispatch"])
def test_whole_file_offer_leaves_unseen_ranges_eligible(tmp_path, monkeypatch, action):
    from tests.core.test_task_settings import _service_with

    media = tmp_path / "lecture.wav"
    media.touch()
    path = tmp_path / "history.db"
    monkeypatch.setattr(cp, "has_checkpoint", lambda source: True)
    monkeypatch.setattr(cp, "quarantine_checkpoint", lambda *args: None)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: action != "decline")
    monkeypatch.setattr(ui.desktop_alert, "job_ended", lambda *args: None)
    with HistoryDB(path) as db:
        whole = db.insert_transcription(str(media))
        clips = [db.insert_transcription(str(media), run_options={"clip_end": end}) for end in (20, 40)]
        db.mark_interrupted()
        svc, worker, sent = _service_with({}, [], monkeypatch)
        app = svc.app
        app.history = db
        app.refresh = lambda: None
        app.transcription_service = svc
        app._when_worker_ready = lambda run, **kw: run()
        app._release_waiting_download = lambda task: None
        ui.App._maybe_offer_crash_resume(app)
        if action != "decline":
            task, = app.queue
            assert task.resume_interrupted_ids == (whole,)
            if action == "dispatch":
                svc.dispatch_waiting()
                assert sent and worker["task"] is task
            else:
                ui.App.cancel(app, task)
    with HistoryDB(path) as db:
        assert sorted(row["id"] for row in db.list_interrupted_transcriptions()) == clips


def test_waiting_resumes_survive_a_second_interruption_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *args, **kwargs: True)
    history = tmp_path / "history.db"

    def reopen():
        with HistoryDB(history) as db:
            db.mark_interrupted()
            app = SimpleNamespace(
                history=db, queue=[], log=lambda message: None, refresh=lambda: None,
                _when_worker_ready=lambda callback, **kwargs: callback(),
            )
            ui.App._maybe_offer_crash_resume(app)
            return [task.file_path for task in app.queue if task.resume]

    sources = []
    with HistoryDB(history) as db:
        for i in range(2):
            path = tmp_path / f"lecture-{i}.wav"
            path.write_bytes(b"media")
            sources.append(str(path))
            db.insert_transcription(str(path), model="small")
            cp.write_checkpoint(
                str(path), backend="faster_whisper", model_name="small", language="en",
                language_probability=0.99, cfg_fingerprint="test", last_end_time=1.0,
                segments=[{"start": 0, "end": 1, "text": f"completed {i}"}],
                checkpoint_time=time.time(), transcription_completed=True,
            )

    assert sorted(reopen()) == sorted(sources)
    # Lose just the in-memory queue before dispatch_waiting gets its next turn.
    assert all(cp.has_checkpoint(path) for path in sources)
    assert sorted(reopen()) == sorted(sources)


@pytest.mark.parametrize("action", ["cancel", "remove_task", "close", "replacement"])
def test_only_explicit_cancel_retires_the_waiting_failure_offer(tmp_path, monkeypatch, action):
    from tests.core.test_task_settings import _service_with

    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr(ui.desktop_alert, "job_ended", lambda *args: None)
    media = tmp_path / "example.wav"
    media.write_bytes(b"media")
    receipt = "a" * 32

    def save(db, row, selected):
        cp.write_checkpoint(
            str(media), backend="faster_whisper", model_name="small", language="en",
            language_probability=0.9, cfg_fingerprint="test", last_end_time=1.0,
            segments=[{"start": 0, "end": 1, "text": "kept"}],
            checkpoint_time=time.time(), resume_id=selected, owner_run_id="c" * 16,
        )
        db.finish_transcription(row, "error", run_options={"resume_checkpoint_id": selected})

    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        row = db.insert_transcription(str(media))
        save(db, row, receipt)
        svc, _, _ = _service_with({}, [], monkeypatch)
        app = svc.app
        app.history = db
        app.refresh = lambda: None
        app.transcription_service = svc
        app._when_worker_ready = lambda run, **kw: run()
        app._release_waiting_download = lambda task: None
        ui.App._maybe_offer_crash_resume(app)
        task, = app.queue
        if action == "replacement":
            receipt = "b" * 32
            save(db, row, receipt)
        if action == "remove_task":
            ui.App.remove_task(app, task)
        elif action != "close":
            ui.App.cancel(app, task)
    with HistoryDB(path) as db:
        assert db.list_transcriptions()[0]["status"] == "error"
        assert cp.has_resume_checkpoint(str(media), receipt)
        offers = db.list_resumable_transcription_failures()
        assert [r["id"] for r in offers] == ([row] if action in ("close", "replacement") else [])


def test_batch_crash_retains_waiting_order_and_reuses_rows(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from core.task import TranscriptionTask
    from tests.core.test_task_settings import _service_with

    tasks = []
    for name in ("first", "second", "removed", "fourth"):
        source = tmp_path / f"{name}.wav"
        source.touch()
        task = TranscriptionTask(str(source))
        task.output_formats = ["txt"]
        tasks.append(task)
    monkeypatch.setattr("app.dialogs.media_audio.choose_queued_audio", lambda *a: True)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    with HistoryDB(tmp_path / "history.db") as db:
        service, worker, sent = _service_with({}, [], monkeypatch)
        app = service.app
        app.history, app._closing = db, False
        app._ensure_transcribe_ready = lambda: True
        app._same_job_active = lambda t: False
        app.pb, app.nb, app.t2 = {}, SimpleNamespace(select=lambda t: None), None
        app.refresh = lambda: None
        ui.App._enqueue_checked_batch(app, tasks)
        assert [row["status"] for row in db.list_transcriptions()] == ["waiting"] * 4
        ui.App._dismiss_waiting_resume(app, tasks[2])
        app.queue.remove(tasks[2])
        service.dispatch_waiting()
        assert len(sent) == 1
        db.finish_transcription(tasks[0].history_id, "finished")
        assert db.mark_interrupted() == 2
        app.queue.clear()
        worker["task"] = None
        app._when_worker_ready = lambda run, **kw: run()
        ui.App._maybe_offer_crash_resume(app)
        assert [t.file_path for t in app.queue] == [tasks[1].file_path, tasks[3].file_path]
        assert all(not t.resume and t.output_formats == ["txt"] for t in app.queue)
        service.dispatch_waiting()
        assert worker["task"].history_id == tasks[1].history_id
        assert len(db.list_transcriptions()) == 4


@pytest.mark.parametrize("action", ["cancel", "remove_task", "dispatch"])
def test_waiting_resume_retires_only_on_cancel_or_committed_dispatch(tmp_path, monkeypatch, action):
    from tests.core.test_task_settings import _service_with

    media = tmp_path / "talk.wav"
    media.touch()
    monkeypatch.setattr(cp, "has_checkpoint", lambda path: True)
    prompts = []
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: prompts.append(True) or True)
    with HistoryDB(tmp_path / "history.db") as db:
        ids = [db.insert_transcription(str(media)) for _ in range(2)]
        db.mark_interrupted()
        svc, worker, sent = _service_with({}, [], monkeypatch)
        app = svc.app
        app.history = db
        app.refresh = lambda: None
        app.transcription_service = svc
        ready = []
        app._when_worker_ready = lambda run, **kw: ready.append(run)
        app._release_waiting_download = lambda task: None
        monkeypatch.setattr(ui.desktop_alert, "job_ended", lambda *args: None)
        ui.App._maybe_offer_crash_resume(app)
        ui.App._maybe_offer_crash_resume(app)
        callback, = ready
        callback()
        ui.App._maybe_offer_crash_resume(app)
        assert len(prompts) == 1
        task, = app.queue
        assert sorted(r["id"] for r in db.list_interrupted_transcriptions()) == ids
        with db._txn() as conn:
            conn.execute("CREATE TRIGGER deny_retirement BEFORE UPDATE OF status ON transcriptions "
                         "BEGIN SELECT RAISE(ABORT, 'busy'); END")
        if action == "dispatch":
            svc.dispatch_waiting()
            assert not sent and worker["task"] is None
            assert len(db.list_transcriptions()) == 2
            assert len(db.list_interrupted_transcriptions()) == 2
            with db._txn() as conn:
                conn.execute("DROP TRIGGER deny_retirement")
            svc.dispatch_waiting()
            assert len(sent) == 1 and worker["task"] is task
            assert db.list_transcriptions()[0]["status"] == "running"
        else:
            retries = []
            app.after = lambda ms, retry: retries.append(retry)
            getattr(ui.App, action)(app, task)
            assert task.cancelled or task not in app.queue
            with db._txn() as conn:
                conn.execute("DROP TRIGGER deny_retirement")
            retry, = retries
            retry()
        assert not db.list_interrupted_transcriptions()
        assert {r["status"] for r in db.list_transcriptions() if r["id"] in ids} == {"cancelled"}

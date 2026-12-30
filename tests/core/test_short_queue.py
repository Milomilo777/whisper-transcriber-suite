"""Short local recordings may reuse only their own worker's probe and idle slot."""
from pathlib import Path

import pytest

from app.domain.queue_estimate import move_waiting
from app.services import transcription_service as service
from core import hardware, media_audio, transcriber as tr
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.core.test_transcription_endpoint_bounds import Segment, endpoint_case, install_model, output_task
from tests.core.test_worker_lifecycle_c251b import _app, _svc


@pytest.mark.parametrize("case", ["same", "changed", "long", "unknown", "missing", "remote", "other"])
def test_probe_is_bound_to_one_short_source(endpoint_case, monkeypatch, case):
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0.1, 1.0, "می‌خوانم 中文")])
    duration = {"long": "600", "unknown": "N/A"}.get(case, "2.488")
    streams = [] if case == "missing" else [{"channels": 1}]
    fmt = "hls" if case == "other" else "wav"
    monkeypatch.setattr(media_audio, "_probe", lambda *_: {
        "format": {"format_name": fmt, "duration": duration}, "streams": streams})
    monkeypatch.setattr(tr, "keeps_file_identity", lambda path: case != "remote")
    calls = []
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda path, cb: calls.append(path) or 2.488)

    def delay(path):
        if case == "changed":
            with open(path, "ab") as f:
                f.write(b"extra")
        return 0.0

    monkeypatch.setattr(media_audio, "audio_delay", delay)
    if case == 'changed':
        with pytest.raises(RuntimeError, match='source file changed'):
            tr.transcribe(task)
        assert calls == [task.file_path]
        return
    tr.transcribe(task)
    assert calls == ([] if case == "same" else [task.file_path])
    assert "می‌خوانم 中文" in next(Path(p) for p in task.output_paths if p.endswith(".txt")).read_text("utf-8")


@pytest.fixture
def batch(tmp_path, monkeypatch):
    callbacks, sent = [], []
    monkeypatch.setattr(service.desktop_alert, "job_ended", lambda *a: None)
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: 4096)
    with HistoryDB(tmp_path / "jobs.db") as history:
        app = _app(history=history, parallel_workers=1, after_idle=callbacks.append,
                   app_config={"transcribe_backend": "faster_whisper", "output_formats": ["txt"]},
                   show_last_result=lambda t: None, note_finished_language=lambda t: None,
                   offer_first_file_result=lambda t: None, note_job_success=lambda **kw: None)
        svc = _svc(app)
        svc._dispatch_command_async = lambda w, t, cmd: sent.append((t, cmd))
        for name in ("می‌خوانم", "خواندن", "中文", "ภาษาไทย", "Tiếng Việt", "العَرَبِيَّة"):
            p = tmp_path / (name + ".wav")
            p.write_bytes(b"audio")
            task = TranscriptionTask(str(p))
            task.media_seconds = 2.5
            app.queue.append(task)
        yield app, svc, callbacks, sent


def start(app, svc, count=1):
    app.parallel_workers = count
    for _ in range(count):
        svc.start_worker()
        app.workers[-1].update(ready=True, spawn_backend="faster_whisper")
    svc.dispatch_waiting()


def complete(app, svc, worker):
    task = worker["task"]
    out = Path(task.file_path).with_suffix(".txt")
    out.write_text("می‌خوانم", "utf-8")
    app.worker_events.put(dict(event="done", task_id=task.task_id, outputs=[str(out)], word_count=1,
                               audio_duration=2.5, _token=worker["token"], _worker_id=worker["id"], _pid=4242))
    svc.poll()
    assert task.status == "finished"


@pytest.mark.parametrize("count", [1, 2])
def test_idle_refill_uses_current_order_once(batch, count):
    app, svc, callbacks, sent = batch
    start(app, svc, count)
    tasks = app.queue.copy()
    for worker in app.workers:
        complete(app, svc, worker)
    assert len(callbacks) == 1
    assert all(row["status"] == "finished" for row in app.history.list_transcriptions())
    assert move_waiting(app.queue, tasks[-1], 0)
    tasks[count].status = "paused"
    tasks[count + 1].status = "cancelled"
    app.app_config["output_formats"] = ["srt"]
    callbacks.pop()()
    assert [t for t, _ in sent] == tasks[:count] + [tasks[-1], tasks[count + 2]][:count]
    assert sent[-1][0].output_formats == ["srt"]
    svc.dispatch_waiting()
    assert len(sent) == 2 * count


@pytest.mark.parametrize("reason", ["exit", "closing", "nested", "live", "starting", "low", "scribe",
                                     "long", "unknown", "channels", "stale", "busy"])
def test_defer_to_normal_loop(batch, monkeypatch, reason):
    app, svc, callbacks, sent = batch
    start(app, svc)
    complete(app, svc, app.workers[0])
    if reason == "low":
        monkeypatch.setattr(hardware, "available_ram_mb", lambda: 1200)
    elif reason == "scribe":
        app.app_config["transcribe_backend"] = "scribe"
    elif reason == "channels":
        app.queue[1].separate_channels = True
    elif reason in ("long", "unknown"):
        app.queue[1].media_seconds = 300 if reason == "long" else None
    elif reason == "stale":
        app.workers[0]["stale"] = True
    elif reason == "busy":
        svc.dispatch_waiting()
    else:
        setattr(app, {"exit": "_exit_waiting", "closing": "_closing", "nested": "_in_loop",
                      "live": "live_session", "starting": "_live_startup"}[reason], True)
    callbacks.pop()()
    assert len(sent) == (2 if reason == "busy" else 1)
    if reason == "stale":
        assert len(app.workers) == 1 and app.workers[0]["stale"]


@pytest.mark.parametrize("duration,delay", [(3, 25), (None, 100), (60, 100)])
def test_short_job_books_only_one_poll(batch, duration, delay):
    app, svc, callbacks, sent = batch
    app.queue[0].media_seconds = duration
    start(app, svc)
    ticks = []
    app.after = lambda ms, fn: ticks.append(ms)
    svc._ensure_poll_scheduled()
    svc._ensure_poll_scheduled()
    assert ticks == [delay]


@pytest.mark.parametrize("count", [1, 2])
def test_restart_between_history_and_idle(batch, count, monkeypatch):
    from app import app as ui
    from tests.app.test_waiting_restart import recover

    app, svc, callbacks, sent = batch
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    app._history_owner = True
    app._when_worker_ready = lambda cb, **kw: cb()
    app._run_input_check = lambda work, done: done(work())
    app._launch_download_ids = set()
    app.show_task_in_queue = lambda *args: None
    tasks, app.queue = app.queue, []
    for task in tasks:
        ui._queue_approved(app, task)
    start(app, svc, count)
    for worker in app.workers:
        complete(app, svc, worker)
    assert len(callbacks) == 1
    callbacks.clear()
    app.workers.clear()
    for _ in range(2):
        app._accepted_crash_resume = False  # A fresh window has not offered recovery yet.
        assert [t.file_path for t in recover(app)] == [t.file_path for t in tasks[count:]]
    assert len(app.history.list_transcriptions()) == len(tasks)


@pytest.mark.parametrize("reason", ["failed_save", "cancel", "channel", "resume", "download", "restored", "sample"])
def test_only_persisted_ordinary_completions_wake_queue(batch, reason, monkeypatch):
    app, svc, callbacks, sent = batch
    start(app, svc)
    task = app.queue[0]
    if reason == "failed_save":
        monkeypatch.setattr(app.history, "finish_transcription", lambda *a, **kw: False)
    elif reason == "cancel":
        task.cancelled = True
    elif reason == "download":
        from types import SimpleNamespace
        task.source_download = SimpleNamespace(status="transcribing", history_id=0)
    elif reason == "restored":
        task.download_id = 8
    elif reason == "channel":
        task.separate_channels = True
    elif reason == "sample":
        task.sample_model = "sample"
    else:
        task.resume = True
    complete(app, svc, app.workers[0])
    assert not callbacks


def test_two_slots_do_not_take_alias_or_rerun_after_switch(batch):
    from core.task_settings import model_selection
    app, svc, callbacks, sent = batch
    start(app, svc, 2)
    app.queue[1].queue_file_id = app.queue[2].queue_file_id = (1, 11)
    complete(app, svc, app.workers[0])
    callbacks.pop()()
    assert sent[-1][0] is app.queue[3]
    complete(app, svc, app.workers[0])
    app.queue[4].queue_selection = model_selection(app.app_config)
    app.app_config["whisper_model"] = "another"
    callbacks.pop()()
    assert len(sent) == 3 and app.queue[4].status == "error"



@pytest.mark.parametrize("state", ["live", "low", "network", "stopping", "paused", "mapped"])
def test_short_timer_is_local_and_active_only(batch, monkeypatch, state):
    app, svc, _, _ = batch
    start(app, svc)
    if state == "live":
        app.live_session = object()
    elif state == "paused":
        app.queue[0].status = "paused"
    elif state == "mapped":
        monkeypatch.setattr("core.history._on_windows_share", lambda path: True)
    elif state == "network":
        monkeypatch.setattr("core.history._on_windows_share", lambda path: False)
        app.queue[0].file_path = "//share/folder/短.wav"
    elif state == "low":
        monkeypatch.setattr(hardware, "available_ram_mb", lambda: 1024)
    else:
        app._exit_waiting = True
    ticks = []
    app.after = lambda ms, fn: ticks.append(ms)
    svc._ensure_poll_scheduled()
    assert ticks == [100]


@pytest.mark.parametrize("checks", [2, 3])
def test_worker_lost_during_refill_does_not_spawn(batch, monkeypatch, checks):
    app, svc, callbacks, sent = batch
    start(app, svc)
    complete(app, svc, app.workers[0])
    worker = app.workers[0]
    idle = iter([[worker]] * checks)
    monkeypatch.setattr(svc, "idle_workers", lambda: next(idle, []))
    monkeypatch.setattr(svc, "active_workers", lambda: [])
    callbacks.pop()()
    assert len(app.workers) == len(sent) == 1


def test_normalized_probe_must_read_the_decoder_path(tmp_path, monkeypatch):
    # On POSIX, resolving .. before a symlink can name another file.
    p = tmp_path / "中文.wav"
    p.write_bytes(b"audio")
    folder = tmp_path / "folder"
    folder.mkdir()
    task = TranscriptionTask(str(folder / ".." / p.name))
    monkeypatch.setattr(media_audio, "_probe", lambda *_: {
        "format": {"format_name": "wav", "duration": "2"}, "streams": [{"channels": 1}]})
    monkeypatch.setattr(tr, "keeps_file_identity", lambda path: True)
    assert tr._choose_default_track(task, None) is None


def test_history_retries_keep_normal_interval(batch, monkeypatch):
    app, svc, callbacks, sent = batch
    start(app, svc)
    complete(app, svc, app.workers[0])
    row = app.queue[1]
    svc._history_insert_failures[id(row)] = service._MAX_HISTORY_INSERT_ATTEMPTS - 1

    def locked(*args, **kwargs):
        raise OSError("locked")

    monkeypatch.setattr(app.history, "insert_transcription", locked)
    callbacks.pop()()
    assert len(sent) == 1 and row.status == "waiting"
    assert svc._history_insert_failures[id(row)] == service._MAX_HISTORY_INSERT_ATTEMPTS - 1



def test_drive_check_cannot_break_polling(batch, monkeypatch):
    app, svc, callbacks, sent = batch
    start(app, svc)

    def unavailable(path):
        raise OSError("drive unavailable")

    monkeypatch.setattr("core.history._on_windows_share", unavailable)
    ticks = []
    app.after = lambda ms, fn: ticks.append(ms)
    svc._ensure_poll_scheduled()
    assert ticks == [100]


@pytest.mark.parametrize("pending", [True, False])
def test_refill_never_advances_an_approval(batch, pending):
    app, svc, callbacks, sent = batch
    start(app, svc)
    complete(app, svc, app.workers[0])
    question = (app.queue[-1], 30)
    if pending:
        app.workers[0]["scribe_question"] = question
    else:
        svc._asking_scribe = app.queue[-1]
    callbacks.pop()()
    assert len(sent) == 1
    if pending:
        assert app.workers[0]["scribe_question"] is question


@pytest.mark.parametrize("remote", ["worker", "job"])
def test_refill_leaves_remote_pool_to_normal_loop(batch, remote):
    app, svc, callbacks, sent = batch
    start(app, svc)
    complete(app, svc, app.workers[0])
    if remote == "worker":
        app.workers[0]["lan_worker"] = True
    else:
        app.queue[-1].lan_host = "example.invalid"
    pools = []
    svc._dispatch_pool = lambda *a, **kw: pools.append(a)
    callbacks.pop()()
    assert not pools and len(sent) == 1

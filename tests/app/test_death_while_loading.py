"""A worker that dies while the model loads is not a Cancel, and the chosen files stay in the Queue."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.domain.log_line import to_person
from app.services import transcription_service as ts
from core import worker_exit
from core._errors import OUT_OF_MEMORY_NOTE
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app
from tests.timing import HANG_TIMEOUT

NOT_STARTED = "The transcription engine or model could not start; try the file again."
SEGFAULT = NOT_STARTED if sys.platform == "win32" else "The engine stopped (SIGSEGV, 11). Try again."
ILLEGAL = NOT_STARTED if sys.platform == "win32" else "The engine stopped (SIGILL, 4). Try again."


class Worker:
    """A worker process that ends with ``code`` after its last lines."""

    pid = 4242
    stdin = None

    def __init__(self, code, lines=()):
        self.code, self.lines, self.ended = code, lines, threading.Event()
        self.stdout = self._read()

    def _read(self):
        assert self.ended.wait(HANG_TIMEOUT)
        yield from (json.dumps(line) + "\n" for line in self.lines)

    def poll(self):
        return self.code if self.ended.is_set() else None

    def wait(self, timeout=None):
        return self.code


class Dialog:
    def __init__(self, _parent):
        self.success = False

    def mark_success_and_close(self):
        self.success = True

    def cancel(self):
        pass


@pytest.fixture
def host(monkeypatch, run_batch_checks_inline):
    """The add, Re-run and Resume paths over the real service; ``ends`` says how each load ends."""
    app = _app(app_config={"whisper_model": "large-v3", "transcribe_backend": "faster_whisper"},
               nb=Mock(), pb={}, t2="queue", history=None, download_queue=[], posted=[], ends=[], spawned=[])
    run_batch_checks_inline(app)
    app.logged = []
    app.log = app.logged.append
    app.post_to_main = app.posted.append
    app._model_bytes_present = lambda: True
    app._confirm_english_only_model = lambda **_kw: True
    app.model_setup_running = app._model_setup_scheduled = False
    for name in ("_ensure_transcribe_ready", "_same_job_active", "_active_dup_in_queue", "_task_has_checkpoint"):
        setattr(app, name, getattr(App, name).__get__(app))
    service = app.transcription_service = ts.TranscriptionService(app)
    for name in ("update_model_state", "_ensure_poll_scheduled"):
        monkeypatch.setattr(service, name, lambda *a, **k: None)
    monkeypatch.setattr(service, "_stop_in_background", lambda *a, **k: None)
    monkeypatch.setattr("app.dialogs.model_loading.ModelLoadingDialog", Dialog)
    monkeypatch.setattr(worker_exit.MemoryWatch, "explains", lambda _self, code: code == -9)

    def spawn(*_a, **_k):
        app.spawned.append(Worker(*app.ends.pop(0)) if app.ends and app.ends[0] else Worker(0))
        return app.spawned[-1]

    def wait_window(_dialog):
        if app.ends and app.ends[0] is None:  # the person clicks Cancel
            return
        process, seen = app.spawned[-1], []
        process.ended.set()
        while not seen or seen[-1]["event"] != "worker_exit":
            seen.append(app.worker_events.get(timeout=HANG_TIMEOUT))
        for event in seen:
            app.worker_events.put(event)
        service.poll()
        while app.posted:
            app.posted.pop(0)()

    monkeypatch.setattr(subprocess, "Popen", spawn)
    app.wait_window = wait_window
    app.said = lambda: [told for line in app.logged if (told := to_person(line))]
    return app


def _tasks(tmp_path, *names):
    made = []
    for name in names:
        (tmp_path / name).write_bytes(b"audio")
        made.append(TranscriptionTask(str(tmp_path / name)))
        made[-1].audio_check = ("ok", [object()])
    return made


@pytest.mark.parametrize("end, reason", [
    ((-9,), OUT_OF_MEMORY_NOTE),
    ((-11,), SEGFAULT),
    ((1,), NOT_STARTED),
    ((1, [{"event": "startup_error", "message": "bad file", "failure_site": "worker.model"}]), NOT_STARTED),
])
def test_the_chosen_files_stay_as_failed_rows_with_the_reason(host, tmp_path, end, reason):
    host._ask_model_download = Mock(return_value=False)
    tasks = _tasks(tmp_path, "talk.wav", "گفتگو.wav")
    host.ends = [end]
    host._enqueue_checked_batch(tasks)
    assert host.queue == tasks
    assert [(t.status, t.error_reason) for t in tasks] == [("error", reason)] * 2
    assert all(t.end_time for t in tasks)
    assert host.said() == [(reason, "problem")]
    plan = ts.plan_smaller_model_retry(tasks[0], host.app_config)
    assert (plan is not None) == (reason == OUT_OF_MEMORY_NOTE)
    host.nb.select.assert_called_with("queue")


@pytest.mark.parametrize("detail", [
    {"observed_code": "ct2_bad_alloc"},
    {"exception_family": "MemoryError"},
    {"message": "bad allocation"},
    {"message": "std::bad_alloc"},
    {"message": "can't start new thread"},
    {"message": OUT_OF_MEMORY_NOTE},
    {"message": OUT_OF_MEMORY_NOTE + " (RuntimeError: bad allocation)"},
    {"observed_code": [], "message": "bad allocation"},
])
def test_load_memory_keeps_rows_without_download(host, tmp_path, detail):
    tasks = _tasks(tmp_path, "talk.wav", "گفت‌وگو.wav")
    host.ends = [(1, [{"event": "startup_error", "failure_site": "worker.model", **detail}])]
    host._enqueue_checked_batch(tasks)
    assert not host._model_setup_scheduled
    assert host.queue == tasks and host.said() == [(OUT_OF_MEMORY_NOTE, "problem")]
    assert all(t.error_reason == OUT_OF_MEMORY_NOTE and ts.plan_smaller_model_retry(t, host.app_config)
               for t in tasks)
    host.transcription_service.dispatch_waiting()
    assert len(host.spawned) == 1


def test_damaged_model_still_schedules_download(host, tmp_path):
    host.ends = [(1, [{"event": "startup_error", "message": "bad allocation/model.bin is damaged",
                       "observed_code": "model_load_failed"}])]
    host._enqueue_checked_batch(_tasks(tmp_path, "talk.wav"))
    assert host._model_setup_scheduled and host.queue[0].error_reason == NOT_STARTED


def test_the_failed_rows_start_no_worker_by_themselves_and_run_again_together(host, tmp_path):
    tasks = _tasks(tmp_path, "talk.wav", "next.wav")
    host.ends = [(-9,), (-9,), (0, [{"event": "ready", "device": "cpu"}])]
    host._enqueue_checked_batch(tasks)
    host.transcription_service.dispatch_waiting()
    assert len(host.spawned) == 1
    App._start_reruns(host, tasks)
    assert len(host.spawned) == 2 and host.queue == tasks
    assert all(t.status == "error" and t.error_reason == OUT_OF_MEMORY_NOTE for t in tasks)


def test_one_file_from_the_box_becomes_a_failed_row(host, tmp_path):
    from core.media_audio import repair_identity

    task, = _tasks(tmp_path, "talk.wav")
    task.source_identity = repair_identity(tmp_path / "talk.wav")
    host.ends = [(-9,)]
    host._enqueue_checked_file(task)
    assert host.queue == [task] and task.error_reason == OUT_OF_MEMORY_NOTE
    assert "talk.wav" in host.said()[0][0]


@pytest.mark.parametrize("again", [App._start_reruns, App._bulk_resume])
def test_run_again_and_resume_keep_their_rows_and_say_why(host, tmp_path, again):
    old, = _tasks(tmp_path, "talk.wav")
    old.status, old.error_reason, old.resume_checkpoint_id = "error", "The first reason.", "saved"
    host.queue = [old]
    host.ends = [(-9,)]
    again(host, [old])
    assert host.queue == [old]
    assert (old.status, old.error_reason, old.resume_checkpoint_id) == ("error", "The first reason.", "saved")
    (text, kind), = host.said()
    assert kind == "problem" and "talk.wav" in text and "Not enough memory" in text


@pytest.mark.parametrize("again", [App._start_reruns, App._bulk_resume])
def test_a_cancel_of_run_again_and_resume_stays_a_cancel(host, tmp_path, again):
    old, = _tasks(tmp_path, "talk.wav")
    old.status, old.resume_checkpoint_id = "error", "saved"
    host.queue = [old]
    host.ends = [None]
    again(host, [old])
    assert host.queue == [old] and [text for text, _kind in host.said()] == ["Cancelled."]


def test_a_cancel_of_the_person_keeps_the_files_as_cancelled_rows(host, tmp_path):
    tasks = _tasks(tmp_path, "talk.wav", "next.wav")
    host.ends = [None]
    host._enqueue_checked_batch(tasks)
    assert host.queue == tasks and {t.status for t in tasks} == {"cancelled"}
    assert not any(t.error_reason for t in tasks)
    assert [text for text, _kind in host.said()] == ["Cancelled."]
    assert host.workers == []


@pytest.mark.parametrize("in_box", [True, False])
def test_a_cancel_leaves_one_file_in_the_box_or_in_the_queue(host, tmp_path, in_box):
    task, = _tasks(tmp_path, "talk.wav")
    host.fv = SimpleNamespace(get=lambda: task.file_path if in_box else "")
    host.ends = [None]
    host._enqueue_checked_file(task)
    assert host.queue == ([] if in_box else [task])


def test_a_downloaded_model_that_does_not_load_fails_its_waiting_files(host, tmp_path):
    task, = _tasks(tmp_path, "talk.wav")
    task.status, task.waiting_model = "paused", "large-v3"
    host.queue = [task]
    host.status_var = Mock()
    host.ends = [(-9,)]
    App._continue_model_waits(host, [task], installed=True, checked=True)
    assert (task.status, task.waiting_model, task.error_reason) == ("error", "", OUT_OF_MEMORY_NOTE)
    assert ts.plan_smaller_model_retry(task, host.app_config) is not None


def test_a_chosen_soundtrack_is_kept_on_the_failed_row(host, tmp_path, monkeypatch):
    from app.dialogs import media_audio

    task, = _tasks(tmp_path, "film.mkv")
    task.audio_check = ("ok", [object(), object()])
    monkeypatch.setattr(media_audio, "choose_audio_track", lambda *_a: 1)
    host.ends = [(-9,)]
    host._enqueue_checked_batch([task])
    assert host.queue == [task] and task.audio_track == 1


def test_a_smaller_model_that_dies_too_leads_to_the_next_smaller_one(host, tmp_path, monkeypatch):
    failed, = _tasks(tmp_path, "talk.wav")
    failed.status, failed.error_reason = "error", OUT_OF_MEMORY_NOTE
    failed.failed_model, failed.failed_backend, failed.resume_checkpoint_id = "large-v3", "faster_whisper", "saved"
    host.queue = [failed]
    host.ends = [(-9,)]
    first = ts.plan_smaller_model_retry(failed, host.app_config)
    host._switch_transcribe_model = lambda _slug: True
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *_a, **_k: True)
    App._retry_with_smaller_model(host, failed)
    after = ts.plan_smaller_model_retry(failed, host.app_config)
    assert after is not None and after.smaller_model != first.smaller_model
    assert host.queue == [failed] and failed.resume_checkpoint_id == "saved"


def test_the_comparison_of_a_transcript_says_it_in_a_box(host, tmp_path, monkeypatch):
    media, = _tasks(tmp_path, "talk.wav")
    told = Mock()
    monkeypatch.setattr("app.app.show_error", told)
    host._selected_transcribe_language = lambda: "en"
    host.ends = [(-9,)]
    assert not App.queue_transcript_comparison(host, media.file_path, str(tmp_path / "talk.json"), {})
    assert "Not enough memory" in told.call_args.args[2] and host.queue == []


@pytest.mark.parametrize("engine, code, incompatible", [
    ("whisper_cpp", code, True) for code in (-4, 132, 0xC000001D, -1073741795)
] + [("faster_whisper", -4, False), ("whisper_cpp", -11, False)])
def test_cpp_load_exit(host, tmp_path, engine, code, incompatible):
    host.app_config["transcribe_backend"] = engine
    tasks = _tasks(tmp_path, "می‌روم.wav", "語.wav")
    host.ends = [(code,)]
    host._enqueue_checked_batch(tasks)
    expected = ("whisper.cpp cannot run on this processor. Use Faster-Whisper." if incompatible
                else ILLEGAL if code == -4 else SEGFAULT)
    assert tasks[0].error_reason == expected
    assert host.said() == [(expected, "problem")]


def test_cpp_probe_startup_error(host, tmp_path, monkeypatch):
    told = Mock()
    monkeypatch.setattr("app.widgets.error_dialog.show_error", told)
    host.app_config["transcribe_backend"] = "whisper_cpp"
    tasks = _tasks(tmp_path, "語.wav")
    message = "whisper.cpp cannot run on this processor. Use Faster-Whisper."
    host.ends = [(1, [{"event": "startup_error", "message": message}])]
    host._enqueue_checked_batch(tasks)
    assert tasks[0].error_reason == message
    assert told.call_args.args[2] == message


@pytest.mark.parametrize("trace, incompatible", [
    ("Windows fatal exception: code 0xc000001d", True),
    ("Windows fatal exception: code 0xc0000005", False),
])
def test_cpp_worker_abort(host, tmp_path, monkeypatch, trace, incompatible):
    def output(worker):
        assert worker.ended.wait(HANG_TIMEOUT)
        yield trace + "\n"
        yield "Thread 0x00000774 (most recent call first):\n"

    monkeypatch.setattr(Worker, "_read", output)
    host.app_config["transcribe_backend"] = "whisper_cpp"
    tasks = _tasks(tmp_path, "می‌روم.wav")
    host.ends = [(3,)]
    host._enqueue_checked_batch(tasks)
    expected = "whisper.cpp cannot run on this processor. Use Faster-Whisper." if incompatible else NOT_STARTED
    assert tasks[0].error_reason == expected


def test_memory_failure_retires_model_waits(host, tmp_path):
    from core.history import HistoryDB

    tasks = _tasks(tmp_path, "درس‌یک.wav", "中文.wav")
    with HistoryDB(tmp_path / "history.db") as host.history:
        ids = host.history.record_waiting_batch([(t.file_path, "", "transcribe", {}) for t in tasks],
                                                waiting_model="large-v3")
        for task, row in zip(tasks, ids):
            task.waiting_history_id = task.history_id = row
            task.status, task.waiting_model = "paused", "large-v3"
        host.queue, host.status_var, host.ends = tasks, Mock(), [(-9,)]
        App._continue_model_waits(host, tasks, installed=True, checked=True)
        assert all(t.error_reason == OUT_OF_MEMORY_NOTE for t in tasks)
        assert not host.history.model_waits()

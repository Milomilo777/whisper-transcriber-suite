"""A worker killed hard (no error event) still leaves its own checkpoint resumable.

The worker's error event is the only place that names the checkpoint receipt. After a
kill -9 / TerminateProcess the app has just the run id it sent, which every periodic
checkpoint carries as ``owner_run_id``. These tests drive the real checkpoint writer and
the real service event pump with a fake dead process; no Tk root is created.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.services import transcription_service as ts
from core import _checkpoint as cp, transcriber as tr
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401 - fixture import
    Segment, endpoint_case, install_model, output_task,
)
from tests.core.test_worker_lifecycle_c251b import _app

PRIOR = [{"start": 0.0, "end": 1.0, "text": "prior"}]


class _Dead:
    pid = 4242

    def poll(self):
        return -9

    def wait(self, timeout=None):
        return -9


def _save(task, segments=PRIOR, *, completed=False):
    """The worker's own periodic write (what runs inside the worker process)."""
    tr._write_periodic_checkpoint(task, segments, 1.0, "en", 0.9, None, transcription_completed=completed)
    return task.resume_checkpoint_id


def _app_task(case, run_id, **extra):
    """The app-side row: same job and run id the worker was given, none of its in-process state."""
    task = TranscriptionTask(str(case.audio))
    task.run_id = run_id
    task.status = "running"
    task.start_time = time.time() - 5
    task.output_formats = ["srt", "json", "txt"]
    for key, value in extra.items():
        setattr(task, key, value)
    return task


def _kill(monkeypatch, task, **app_extra):
    """Deliver the worker_exit of a hard-killed worker through the real event pump."""
    app = _app(**app_extra)
    service = ts.TranscriptionService(app)
    monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **k: None)
    monkeypatch.setattr(service, "_run_finish_hooks", lambda *a, **k: None)
    app.workers.append({"id": 1, "token": "kill", "process": _Dead(), "ready": True, "task": task,
                        "temporary": False, "last_event_at": time.monotonic()})
    app.worker_events.put({"event": "worker_exit", "return_code": -9, "_pid": 4242,
                           "_worker_id": 1, "_token": "kill"})
    service.poll()
    return app


def _resume_enabled(app, task):
    from app.app import App
    from app.widgets.tabs import button_states_for_status

    return App._task_has_checkpoint(app, task) and button_states_for_status(task.status, True)["resume"]


@pytest.mark.usefixtures("tail_only_decoder")
def test_hard_kill_with_an_owned_checkpoint_enables_resume_and_resumes_it(endpoint_case, monkeypatch):
    from app.app import App

    worker_task = output_task(endpoint_case)
    receipt = _save(worker_task)
    assert receipt
    path = cp.checkpoint_path(worker_task.file_path)
    before = path.read_bytes()
    task = _app_task(endpoint_case, worker_task.run_id)
    assert task.resume_checkpoint_id == ""

    app = _kill(monkeypatch, task)

    assert task.status == "error"
    assert task.resume_checkpoint_id == receipt
    assert _resume_enabled(app, task)
    assert path.read_bytes() == before, "reading the checkpoint must never rewrite it"

    queued = []
    app.queue = queued
    app._active_dup_in_queue = lambda _: False
    app._task_has_checkpoint = lambda item: App._task_has_checkpoint(app, item)
    app.transcription_service = SimpleNamespace(ensure_worker_ready=lambda _: True)
    App.resume_task(app, task)
    assert queued[0].resume
    assert queued[0].resume_from_checkpoint == receipt

    install_model(monkeypatch, [Segment(0.1, 0.6, "recovered", [])], duration=endpoint_case.duration - 1.0)
    assert tr.resume_transcription(queued[0])
    assert [row["text"] for row in endpoint_case.writes[-1]] == ["prior", "recovered"]


def _cancel(monkeypatch, task):
    """The worker's "done" event after a Cancel, through the real event pump."""
    task.cancelled, task.status = True, "cancelled"
    app = _app()
    service = ts.TranscriptionService(app)
    monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **k: None)
    app.workers.append({"id": 1, "token": "cancel", "process": None, "ready": True, "task": task,
                        "temporary": False, "last_event_at": time.monotonic()})
    app.worker_events.put({"event": "done", "cancelled": True, "task_id": ts.task_correlation_id(task),
                           "_worker_id": 1, "_token": "cancel"})
    service.poll()
    return app


@pytest.mark.usefixtures("tail_only_decoder")
def test_a_cancelled_run_resumes_from_its_own_checkpoint_without_losing_text(endpoint_case, monkeypatch):
    from app.app import App

    worker_task = output_task(endpoint_case)
    receipt = _save(worker_task)
    task = _app_task(endpoint_case, worker_task.run_id)

    app = _cancel(monkeypatch, task)

    assert task.status == "cancelled"
    assert task.resume_checkpoint_id == receipt
    assert _resume_enabled(app, task)

    app.queue = [task]
    app._active_dup_in_queue = lambda _: False
    app._task_has_checkpoint = lambda item: App._task_has_checkpoint(app, item)
    app.transcription_service = SimpleNamespace(ensure_worker_ready=lambda _: True)
    App.resume_task(app, task)
    (resumed,) = app.queue  # in place of the cancelled row, not beside it
    assert resumed is not task and resumed.resume_from_checkpoint == receipt

    install_model(monkeypatch, [Segment(0.1, 0.6, "recovered", [])], duration=endpoint_case.duration - 1.0)
    assert tr.resume_transcription(resumed)
    assert [row["text"] for row in endpoint_case.writes[-1]] == ["prior", "recovered"]


@pytest.mark.parametrize("writer", ["nobody", "other-run"])
def test_a_cancelled_run_without_its_own_checkpoint_offers_no_resume(endpoint_case, monkeypatch, writer):
    if writer == "other-run":
        assert _save(output_task(endpoint_case))
    task = _app_task(endpoint_case, "0123456789abcdef")

    app = _cancel(monkeypatch, task)

    assert task.status == "cancelled" and task.resume_checkpoint_id == ""
    assert not _resume_enabled(app, task)


def test_a_resume_cancelled_while_it_waits_can_be_resumed_again():
    from unittest.mock import MagicMock

    from app.app import App

    task = TranscriptionTask("talk.mp3")
    task.status, task.resume, task.resume_from_checkpoint = "waiting", True, "1" * 32
    app = MagicMock()
    app.history = None
    app.transcription_service.send_control.return_value = False
    App.cancel(app, task)
    assert task.status == "cancelled"
    assert App._task_has_checkpoint(app, task)
    assert task.resume_checkpoint_id == "1" * 32


def test_hard_kill_without_a_checkpoint_keeps_resume_disabled(endpoint_case, monkeypatch):
    task = _app_task(endpoint_case, "0123456789abcdef")

    app = _kill(monkeypatch, task)

    assert task.status == "error"
    assert task.resume_checkpoint_id == ""
    assert not _resume_enabled(app, task)


@pytest.mark.parametrize("writer", ["other-run", "no-owner"])
def test_hard_kill_never_adopts_another_runs_checkpoint(endpoint_case, monkeypatch, writer):
    other = output_task(endpoint_case)
    if writer == "no-owner":
        other.run_id = ""
    foreign = _save(other)
    assert foreign
    path = cp.checkpoint_path(other.file_path)
    before = path.read_bytes()
    task = _app_task(endpoint_case, "0123456789abcdef")

    app = _kill(monkeypatch, task)

    assert task.status == "error"
    assert task.resume_checkpoint_id == ""
    assert not _resume_enabled(app, task)
    assert path.read_bytes() == before


def test_hard_kill_of_a_job_without_a_run_id_adopts_nothing(endpoint_case, monkeypatch):
    other = output_task(endpoint_case)
    other.run_id = ""
    assert _save(other)
    task = _app_task(endpoint_case, "")

    _kill(monkeypatch, task)

    assert task.resume_checkpoint_id == ""


def test_hard_kill_adopts_nothing_when_the_source_changed_since_the_checkpoint(endpoint_case, monkeypatch):
    worker_task = output_task(endpoint_case)
    assert _save(worker_task)
    endpoint_case.audio.write_bytes(endpoint_case.audio.read_bytes() + b"more")
    task = _app_task(endpoint_case, worker_task.run_id)

    _kill(monkeypatch, task)

    assert task.resume_checkpoint_id == ""


def test_hard_kill_adopts_nothing_from_a_checkpoint_without_segments(endpoint_case, monkeypatch):
    worker_task = output_task(endpoint_case)
    _save(worker_task, [])
    assert cp.has_checkpoint(worker_task.file_path)
    task = _app_task(endpoint_case, worker_task.run_id)

    _kill(monkeypatch, task)

    assert task.resume_checkpoint_id == ""


@pytest.mark.parametrize("completed,adopted", [(False, False), (True, True)])
def test_hard_kill_follows_the_workers_own_rule_for_other_engines(endpoint_case, monkeypatch, completed, adopted):
    monkeypatch.setattr(tr, "_current_backend_and_model", lambda: ("cloud_engine", "model"))
    worker_task = output_task(endpoint_case)
    _save(worker_task, completed=completed)
    assert cp.has_checkpoint(worker_task.file_path)
    assert bool(worker_task.resume_checkpoint_id) is adopted
    task = _app_task(endpoint_case, worker_task.run_id)

    _kill(monkeypatch, task)

    assert task.resume_checkpoint_id == worker_task.resume_checkpoint_id


def test_hard_kill_takes_the_audio_track_the_worker_chose(endpoint_case, monkeypatch):
    worker_task = output_task(endpoint_case)
    worker_task.audio_track = 1  # picked inside the worker; the app row never heard of it
    receipt = _save(worker_task)
    task = _app_task(endpoint_case, worker_task.run_id)
    assert task.audio_track is None

    _kill(monkeypatch, task)

    assert task.resume_checkpoint_id == receipt
    assert task.audio_track == 1


def test_hard_kill_offers_the_resume_again_after_a_restart(endpoint_case, monkeypatch, tmp_path):
    worker_task = output_task(endpoint_case)
    receipt = _save(worker_task)
    history = HistoryDB(tmp_path / "history.db")
    task = _app_task(endpoint_case, worker_task.run_id)
    task.history_id = history.insert_transcription(str(endpoint_case.audio))

    _kill(monkeypatch, task, history=history, app_config={"output_formats": ["srt", "json", "txt"]},
          show_last_result=lambda _t: None, note_job_success=lambda: None)

    (row,) = history.list_resumable_transcription_failures()
    assert row["run_options"]["resume_checkpoint_id"] == receipt
    assert cp.has_resume_checkpoint(row["file_path"], receipt)


def test_owned_checkpoint_lookup_rejects_bad_ids_and_unreadable_files(endpoint_case):
    worker_task = output_task(endpoint_case)
    receipt = _save(worker_task)
    source = worker_task.file_path
    assert cp.load_owned_checkpoint(source, worker_task.run_id)["resume_id"] == receipt
    for bad in ("", "short", worker_task.run_id.upper(), worker_task.run_id + "0", None):
        assert cp.load_owned_checkpoint(source, bad) is None
    path = cp.checkpoint_path(source)
    path.write_bytes(path.read_bytes()[:-40])  # a torn body behind a valid header
    assert cp.load_owned_checkpoint(source, worker_task.run_id) is None
    path.unlink()
    assert cp.load_owned_checkpoint(source, worker_task.run_id) is None


def _refused_resume(monkeypatch, task):
    """The worker's answer when it cannot continue: an error event without a receipt."""
    app = _app()
    service = ts.TranscriptionService(app)
    monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **k: None)
    monkeypatch.setattr(service, "_run_finish_hooks", lambda *a, **k: None)
    app.workers.append({"id": 1, "token": "t", "process": SimpleNamespace(pid=4242, poll=lambda: None),
                        "ready": True, "task": task, "temporary": False, "last_event_at": time.monotonic()})
    app.worker_events.put({"event": "error", "message": "The saved checkpoint could not be resumed.",
                           "file_path": task.file_path, "resume_checkpoint_id": "", "_pid": 4242,
                           "_worker_id": 1, "_token": "t"})
    service.poll()
    return app


@pytest.mark.parametrize("away", [True, False])
def test_a_resume_while_the_recording_is_away_can_be_tried_again(endpoint_case, monkeypatch, away):
    worker_task = output_task(endpoint_case)
    receipt = _save(worker_task)
    task = _app_task(endpoint_case, "feedfacefeedface", resume=True, resume_from_checkpoint=receipt)
    if away:
        endpoint_case.audio.rename(endpoint_case.audio.with_suffix(".unplugged"))
    else:
        endpoint_case.audio.write_bytes(b"another recording")

    app = _refused_resume(monkeypatch, task)

    assert task.status == "error"
    assert task.resume_checkpoint_id == (receipt if away else "")
    assert _resume_enabled(app, task) is away
    assert ("File not found" in task.error_reason) is away
    if away:
        endpoint_case.audio.with_suffix(".unplugged").rename(endpoint_case.audio)
        assert cp.load_selected_checkpoint(str(endpoint_case.audio), receipt)["segments"] == PRIOR

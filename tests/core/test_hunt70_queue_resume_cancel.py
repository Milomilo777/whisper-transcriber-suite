"""A Resume that ran and was cancelled continues from its own newest checkpoint.

Every checkpoint write has a new receipt. The row kept the receipt the Resume started
from, so the next Resume asked for a file that was no longer on disk and failed.
"""
from unittest.mock import MagicMock

from app.app import App
from tests.core.test_hard_worker_death_resume import (  # noqa: F401 - fixture import
    PRIOR, _app_task, _cancel, _save, endpoint_case,
)
from tests.core.test_transcription_endpoint_bounds import output_task


def _resume_attempt(case, receipt, run_id):
    return _app_task(case, run_id, resume=True, resume_from_checkpoint=receipt)


def _press_cancel(task):
    app = MagicMock()
    app.history = None
    app.transcription_service.send_control.return_value = True  # a worker holds the task
    App.cancel(app, task)


def test_a_resume_cancelled_while_it_runs_keeps_the_newest_checkpoint(endpoint_case, monkeypatch):
    first = output_task(endpoint_case)
    old = _save(first)
    assert old

    worker_task = output_task(endpoint_case)
    worker_task.resume, worker_task.resume_from_checkpoint = True, old
    new = _save(worker_task, PRIOR + [{"start": 1.0, "end": 2.0, "text": "more"}])
    assert new and new != old

    task = _resume_attempt(endpoint_case, old, worker_task.run_id)
    _press_cancel(task)
    _cancel(monkeypatch, task)  # the worker's "done" arrives

    assert task.status == "cancelled"
    assert task.resume_checkpoint_id == new


def test_a_resume_cancelled_before_its_first_save_keeps_the_old_checkpoint(endpoint_case, monkeypatch):
    old = _save(output_task(endpoint_case))
    task = _resume_attempt(endpoint_case, old, "0123456789abcdef")

    _press_cancel(task)
    _cancel(monkeypatch, task)

    assert task.status == "cancelled"
    assert task.resume_checkpoint_id == old

"""The Queue row's one status cell, the line under the list, and the row a new run replaces.

Status, progress bar and speed were three columns to read together, the last two mostly empty.
"""
from __future__ import annotations

import types

import pytest

from app.app import _drop_replaced_row
from app.widgets.tabs import queue_detail_line, queue_status_cell


def _task(status: str, **fields) -> types.SimpleNamespace:
    return types.SimpleNamespace(**{"status": status, "progress": 0, "live_eta_s": None, **fields})


@pytest.mark.parametrize(("task", "shown"), [
    (_task("waiting"), "waiting"),
    (_task("running"), "transcribing"),  # no percentage yet: the model is loading
    (_task("running", progress=35.4), "35%"),
    (_task("running", progress=35, live_eta_s=360.0), "35% · 6 min left"),
    (_task("running", progress=35, live_eta_s=float("nan")), "35%"),
    (_task("paused", progress=35, live_eta_s=360.0), "paused · 35%"),
    (_task("paused", progress=0), "paused"),
    (_task("cancelled", progress=35), "cancelled · 35%"),
    (_task("cancelled"), "cancelled"),
    (_task("finished", progress=100), "finished"),
    (_task("finished", progress=100, no_speech=True), "no speech found"),
    (_task("error", progress=35), "error"),
    (_task("running", progress="?"), "transcribing"),
])
def test_status_cell(task, shown) -> None:
    cell = queue_status_cell(task)
    assert cell.split(" ", 1)[1].strip() == shown, cell


def test_the_line_under_the_list_belongs_to_one_selected_job() -> None:
    running = _task("running", progress=40, live_speed_x=4.83, live_eta_s=360.0, live_audio_s=600.0)
    assert queue_detail_line([]) == ""
    assert queue_detail_line([running, running]) == ""
    assert queue_detail_line([running])
    assert queue_detail_line([_task("error")]) == queue_detail_line([_task("waiting")]) == ""


@pytest.mark.parametrize("fields", [{}, {"source_download": object()}])  # a download's job is seen here only
def test_the_line_says_why_the_selected_job_is_slow(fields) -> None:
    job = _task("running", progress=3, live_speed_x=0.3, live_eta_s=11_700.0, **fields)
    worker = {"task": job, "downgraded": True, "device": "cpu", "requested_device": "cuda"}
    speed, why = queue_detail_line([job], [worker]).split("\n")
    assert speed == queue_detail_line([job]) == queue_detail_line([job], [{**worker, "device": "cuda"}])
    assert "The graphics card could not be used, so this takes much longer." in why
    job.status = "paused"
    assert queue_detail_line([job], [worker]) == why
    job.status = "waiting"
    assert queue_detail_line([job], [worker]) == ""


@pytest.mark.parametrize(("status", "stays"), [("error", False), ("cancelled", False), ("finished", True)])
def test_a_new_run_takes_the_place_of_a_failed_or_cancelled_row(status, stays) -> None:
    """The same file stood in the list twice. A finished job keeps its row: it has a result."""
    old, other, new = _task(status), _task("error"), _task("waiting")
    app = types.SimpleNamespace(queue=[old, other, new])
    _drop_replaced_row(app, old)  # type: ignore[arg-type]
    assert app.queue == ([old, other, new] if stays else [other, new])

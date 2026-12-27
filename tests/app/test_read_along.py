import _tkinter
import time
import tkinter as tk
import pytest

from app.domain.draft_text import accept, plain_text
from app.widgets.read_along import open_draft
from core.task import TranscriptionTask
from tests.timing import HANG_TIMEOUT


def test_index_is_authoritative_even_for_overlapping_times():
    job = TranscriptionTask("lecture.wav")
    accept(job, 0, [[80, 92, "سلام‌جهان"], [80, 85, "old"]])
    accept(job, 1, [[79, 85, "世界"]])
    assert plain_text(job) == "سلام‌جهان\n世界"
    accept(job, 3, [[90, 92, "gap"]])
    assert "gap" not in plain_text(job)
    accept(job, 0, [])
    assert plain_text(job) == ""


def test_open_ten_thousand_and_replace_tail():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    try:
        job = TranscriptionTask("lecture.wav")
        job.status = "running"
        accept(job, 0, [[i, i+1, f"lecture {i}"] for i in range(10000)])
        win = open_draft(root, job)
        assert open_draft(root, job) is win
        assert win.box.count <= 150
        idle = tk.BooleanVar(root)
        deadline = time.monotonic() + HANG_TIMEOUT
        while win.box.count < 10000:
            assert time.monotonic() < deadline, win.box.count
            before = win.box.count
            # Measure one dispatch, excluding the time between calls. The
            # next slice must let Tk paint idle work before inserting more.
            start = time.perf_counter()
            handled = root.tk.dooneevent(_tkinter.DONT_WAIT)
            assert time.perf_counter() - start < 1
            if not handled:
                time.sleep(.002)
            if win.box.count != before:
                if before:
                    assert idle.get()
                assert win.box.count - before <= 150
                if win.box.count < 10000:
                    idle.set(False)
                    root.after_idle(idle.set, True)
        assert win.box.count == 10000
        win.copy_all()
        assert root.clipboard_get().splitlines()[-1] == "lecture 9999"
        accept(job, 0, [[150, 152, "سلام‌جهان"]])
        win.box.sync(job)
        assert win.box.count == 1
        win.copy_all()
        assert root.clipboard_get() == "سلام‌جهان"
        job.status = "cancelled"
        assert "سلام" in plain_text(job)
    finally:
        root.destroy()

def test_worker_redelivery_cannot_replace_a_new_run():
    from tests.core.test_worker_lifecycle_c251b import _app, _svc
    job = TranscriptionTask("audio.wav")
    job.status, job.task_id = "running", "current"
    app = _app(queue=[job])
    service = _svc(app)
    service.start_worker()
    worker, = app.workers
    worker.update(task=job, ready=True)
    for task_id, run_id, text in [("current", job.run_id, "ไทย"), ("other", job.run_id, "wrong"),
                                  ("current", "older", "old")]:
        app.worker_events.put({"event": "cues", "first": 0, "items": [[4, 5, text]],
                               "task_id": task_id, "run_id": run_id, "_worker_id": worker["id"],
                               "_token": worker["token"], "_pid": worker["process"].pid})
    service._poll_once()
    assert plain_text(job) == "ไทย"

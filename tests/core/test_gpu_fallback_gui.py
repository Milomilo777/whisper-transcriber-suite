"""What the desktop parent does with the worker's ``warning`` event (no Tk root).

The event is for headless callers, but the desktop app reads the same pipe. It must (1) not trip over
the new event type or an unknown one, (2) fix the device badge when a running worker fell back to the
CPU after ``ready`` (the only case ``ready`` could not tell) and (3) never open a dialog for it: a
window in the middle of an unattended batch has nobody to answer it.
"""
from __future__ import annotations

import queue
from types import SimpleNamespace
from typing import Any

from app.services.transcription_service import TranscriptionService

WARNING = {
    "event": "warning", "code": "gpu_fallback_cpu", "device": "cpu", "requested_device": "cuda",
    "compute_type": "int8", "reason": "Library cublas64_12.dll is not found or cannot be loaded",
    "message": "The GPU could not be used, so transcription is running on the CPU ...",
}


class _Var:
    def __init__(self, value=""):
        self._v = value

    def set(self, v):
        self._v = v

    def get(self):
        return self._v


class _Proc:
    pid = 4242

    def poll(self):
        return None


def _gui(worker_overrides: dict[str, Any] | None = None):
    badges: list[tuple[str, str]] = []
    warns: list[tuple[bool, bool]] = []
    logs: list[str] = []
    worker = {"id": 1, "token": "tok", "process": _Proc(), "ready": True, "task": None,
              "device": "cuda", "compute_type": "float16", "requested_device": "cuda",
              "downgraded": False, "last_event_at": 0.0}
    worker.update(worker_overrides or {})
    app = SimpleNamespace(
        worker_events=queue.Queue(), workers=[worker], queue=[], app_config={"cpu_warning_shown": False},
        status_var=_Var(), after=lambda *a, **k: None, log=logs.append, model_status=logs.append,
        update_overall_progress=lambda: None, refresh=lambda: None, refresh_download_queue=lambda: None,
        apply_device_badge=lambda text, kind, w: badges.append((text, kind)),
        warn_cpu_once=lambda downgraded, dialog=True: warns.append((downgraded, dialog)),
    )
    return TranscriptionService(app), app, worker, badges, warns, logs  # type: ignore[arg-type]


def _send(app, worker, **event):
    app.worker_events.put({"_token": worker["token"], **event})


def test_a_worker_that_falls_back_after_ready_turns_the_badge_amber_without_a_dialog():
    service, app, worker, badges, warns, logs = _gui()
    service.update_model_state()
    assert badges[-1][1] == "gpu"
    _send(app, worker, **WARNING)
    service._poll_once()
    assert (worker["device"], worker["downgraded"], worker["requested_device"]) == ("cpu", True, "cuda")
    assert badges[-1] == ("GPU unavailable, using CPU (slower)", "cpu_downgraded")
    assert warns == [(True, False)]                       # logged, never a dialog
    assert app.app_config["cpu_warning_shown"] is False   # the once-ever dialog is still unspent


def test_a_load_time_downgrade_is_not_reported_twice():
    """``ready`` already said it; the warning right behind it changes nothing."""
    service, app, worker, badges, warns, logs = _gui()
    _send(app, worker, event="ready", device="cpu", compute_type="int8", requested_device="cuda",
          downgraded=True)
    service._poll_once()
    shown = len(warns)
    _send(app, worker, **WARNING)
    service._poll_once()
    assert len(warns) == shown                            # no second log line from the warning
    assert badges[-1][1] == "cpu_downgraded"


def test_a_fallback_never_opens_the_one_time_dialog_mid_batch():
    service, app, worker, badges, warns, logs = _gui()
    opened: list[bool] = []
    app.warn_cpu_once = lambda downgraded, dialog=True: opened.append(dialog)
    _send(app, worker, **WARNING)
    service._poll_once()
    assert opened == [False]


def test_the_event_changes_how_many_jobs_may_run_together():
    """A worker on the CPU is one job at a time (two jobs there both crawl)."""
    service, app, worker, *_ = _gui()
    assert service.worker_limit() == 2
    _send(app, worker, **WARNING)
    service._poll_once()
    assert service.worker_limit() == 1


def test_an_unknown_warning_code_is_only_logged():
    service, app, worker, badges, warns, logs = _gui()
    _send(app, worker, event="warning", code="something_newer", message="hello")
    service._poll_once()
    assert (worker["device"], worker["downgraded"]) == ("cuda", False)
    assert warns == [] and badges == []


def test_a_malformed_warning_does_not_wedge_the_event_loop():
    service, app, worker, badges, warns, logs = _gui()
    task = SimpleNamespace(progress=0, status="running", task_id="t1", file_path="x.wav")
    worker["task"] = task
    _send(app, worker, event="warning")                                # no code at all
    _send(app, worker, event="warning", code=None, device=object())    # nonsense values
    _send(app, worker, event="no_such_event_yet", anything=1)          # a type from the future
    _send(app, worker, event="progress", percent=42, task_id="t1")
    service._poll_once()
    assert task.progress == 42                                         # the loop reached the last event
    assert warns == []


def test_the_live_tab_reader_ignores_the_event():
    """The Live tab reads the same worker protocol; an event it does not know is skipped."""
    from app.services.live_service import LiveTranscriber

    reader = object.__new__(LiveTranscriber)  # _handle touches nothing for an unknown event
    assert reader._handle(dict(WARNING)) is None


def test_memory_warning_names_no_missing_library_or_driver(monkeypatch):
    from app import app as ui
    from core import config

    service, app, worker, _, _, logs = _gui()
    boxes = []
    monkeypatch.setattr(config, "save_config", lambda *a: None)
    monkeypatch.setattr(ui.messagebox, "showwarning", lambda title, msg, **kw: boxes.append(msg))
    app.warn_cpu_once = lambda *a, **kw: ui.App.warn_cpu_once(app, *a, **kw)
    _send(app, worker, event="ready", device="cpu", requested_device="cuda", downgraded=True,
          fallback_reason="CUDA failed with error out of memory. The model does not fit.")
    service._poll_once()
    assert len(boxes) == 1 and "CPU" in boxes[0]
    assert "cuBLAS" not in boxes[0] and "driver" not in boxes[0]
    worker.update(device="cuda", downgraded=False)
    logs.clear()
    _send(app, worker, **{**WARNING, "reason": "CUDA ran out of memory while transcribing"})
    service._poll_once()
    assert len(boxes) == 1 and logs and all("cuBLAS" not in str(item) for item in logs)


def test_gpu_restored_clears_amber_badge_silently():
    service, app, worker, badges, warns, _ = _gui()
    _send(app, worker, **WARNING)
    service._poll_once()
    _send(app, worker, event="gpu_restored", compute_type="float16")
    service._poll_once()
    assert badges[-1] == ("GPU", "gpu") and warns == [(True, False)]
    assert worker["compute_type"] == "float16" and not worker["downgraded"]


def test_missing_library_keeps_the_repair_advice(monkeypatch):
    from app import app as ui

    _, app, *_ = _gui()
    boxes = []
    monkeypatch.setattr(ui.messagebox, "showwarning", lambda title, msg, **kw: boxes.append(msg))
    ui.App.warn_cpu_once(app, True, reason=WARNING["reason"])
    assert "cuBLAS" in boxes[0] and "Re-detect hardware" in boxes[0]

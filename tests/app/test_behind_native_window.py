"""The queues keep going while a question or a file window of macOS is open.

Tk serves no ``after()`` timer there while such a window is open, so the next waiting file did not
start and a finished one was not taken in. ``mac_native.run_behind_native_windows`` calls
``App.work_behind_native_window`` from a timer of macOS instead. The first part needs no Mac: the
fake ``after`` never fires, as on a Mac. The last tests run on a Mac only.
"""
from __future__ import annotations

import faulthandler
import inspect
import sys
import time
import tkinter as tk
from queue import Queue
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from app import mac_native
from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services import transcription_service as ts
from app.services.download_service import DownloadService
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


@pytest.fixture
def rig(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """One job running and one waiting on one worker; ``after`` only notes what was booked."""
    files = [tmp_path / "one.wav", tmp_path / "two.wav"]
    for file in files:
        file.write_bytes(b"x")
    running, waiting = [TranscriptionTask(str(f)) for f in files]
    running.status = "running"
    running.start_time = time.time()
    worker = {"id": 1, "token": "one", "ready": True, "task": running, "process": _Alive(),
              "temporary": False, "last_event_at": time.monotonic()}
    booked: list[Any] = []
    app = _app(queue=[running, waiting], workers=[worker], parallel_workers=1, download_queue=[],
               download_current=None, _loop_errors={}, _log_loop_error=Mock(), loop=Mock(),
               after=lambda _ms, fn: booked.append(fn), update_idletasks=Mock())
    app.download_events = Queue()
    app.transcription_service = service = ts.TranscriptionService(app)
    app.download_service = DownloadService(app)
    monkeypatch.setattr(service, "_post_usage_stats", Mock())
    sent = Mock()
    monkeypatch.setattr(service, "_dispatch_command_async", sent)
    monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
    return SimpleNamespace(app=app, service=service, running=running, waiting=waiting, worker=worker,
                           booked=booked, sent=sent)


def _event(kind: str, **more: Any) -> dict[str, Any]:
    return {"event": kind, "_worker_id": 1, "_token": "one", **more}


def test_a_finished_job_is_taken_in_and_the_next_one_starts(rig: SimpleNamespace) -> None:
    out = rig.running.file_path + ".srt"
    with open(out, "w", encoding="utf-8") as stream:
        stream.write("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
    rig.app.worker_events.put(_event("progress", percent=80))
    rig.app.worker_events.put(_event("done", outputs=[out]))

    App.work_behind_native_window(rig.app)

    assert rig.running.status == "finished"
    assert rig.waiting.status == "running" and rig.worker["task"] is rig.waiting
    assert rig.sent.call_count == 1
    App.work_behind_native_window(rig.app)
    assert rig.sent.call_count == 1, "a file is handed over once"
    assert rig.app.update_idletasks.called, "Tk draws nothing by itself then"


def test_it_books_no_second_poll_or_loop(rig: SimpleNamespace) -> None:
    """The timers of Tk wait for the window to close; one more of each would never end."""
    rig.service._ensure_poll_scheduled()
    booked = list(rig.booked)
    for _ in range(3):
        rig.app.worker_events.put(_event("heartbeat"))
        App.work_behind_native_window(rig.app)
    assert rig.booked == booked
    assert not rig.app.loop.called


@pytest.mark.parametrize("event", [
    _event("startup_error", message="no model"), _event("ready", device="cpu", downgraded=True)])
def test_what_opens_a_window_waits_in_order(rig: SimpleNamespace, event: dict[str, Any]) -> None:
    rig.app.app_config.pop("cpu_warning_shown", None)
    rig.app.worker_events.put(_event("progress", percent=10))
    rig.app.worker_events.put(event)
    rig.app.worker_events.put(_event("progress", percent=20))

    App.work_behind_native_window(rig.app)

    assert rig.running.progress == 10
    assert [e["event"] for e in rig.app.worker_events.queue] == [event["event"], "progress"]


def test_the_sample_clip_whose_viewer_opens_waits(rig: SimpleNamespace) -> None:
    rig.running.open_when_done = True
    rig.app.worker_events.put(_event("done", outputs=[]))
    App.work_behind_native_window(rig.app)
    assert rig.running.status == "running"


def test_nothing_runs_inside_the_step_that_opened_the_window(rig: SimpleNamespace) -> None:
    seen: list[str] = []

    def opens_a_question(*_a: Any) -> None:
        seen.append("in")
        rig.app.worker_events.put(_event("progress", percent=55))
        App.work_behind_native_window(rig.app)  # the timer fires while the question is open
        seen.append("out")

    rig.service._handle_worker_warning = opens_a_question
    rig.app.worker_events.put(_event("warning"))
    rig.service._poll_once = Mock(wraps=rig.service._poll_once)
    rig.service.poll()
    assert seen == ["in", "out"] and rig.service._poll_once.call_count == 1

    step = Mock(side_effect=lambda: App.work_behind_native_window(rig.app))
    rig.app.refresh = step
    App.loop(rig.app)
    assert step.call_count == 1

    rig.app.refresh = Mock()
    App.work_behind_native_window(rig.app)
    assert rig.app.refresh.called, "the guard ends with the step"


def test_downloads_go_on(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    first, second = [VideoDownloadTask(f"https://example.org/{i}", str(tmp_path), "MP4", {}) for i in range(2)]
    first.status = "running"
    rig.app.download_queue, rig.app.download_current = [first, second], first
    monkeypatch.setattr("core._threads.safe_thread", Mock())
    booked = list(rig.booked)
    rig.app.download_events.put(("done", first, "cancelled"))
    first.cancelled = True

    App.work_behind_native_window(rig.app)

    assert first.status == "cancelled" and rig.app.download_current is second
    assert rig.booked == booked


def test_nothing_runs_while_the_app_closes(rig: SimpleNamespace) -> None:
    rig.app._closing = True
    rig.app.worker_events.put(_event("progress", percent=99))
    App.work_behind_native_window(rig.app)
    assert not rig.sent.called and rig.running.progress != 99


def test_the_app_starts_the_timer_once_it_is_built() -> None:
    source = inspect.getsource(App.__init__)
    assert source.index("mac_native.run_behind_native_windows(") > source.index("self.after(300, self.loop)")


def test_the_timer_exists_on_a_mac_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mac_native.sys, "platform", "linux")
    app = Mock()
    assert mac_native.run_behind_native_windows(app, Mock()) is False
    assert not app.createcommand.called


def test_the_app_starts_without_the_native_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mac_native.sys, "platform", "darwin")
    monkeypatch.setattr(mac_native.ctypes, "CDLL", Mock(side_effect=OSError("no such library")))
    app = Mock()
    assert mac_native.run_behind_native_windows(app, Mock()) is False
    assert not app.createcommand.called


# ------------------------------------------------------------------ on a real Mac

on_a_mac = pytest.mark.skipif(sys.platform != "darwin", reason="needs the windows of macOS")


def _until(root: tk.Misc, done: Any, seconds: float = 20) -> bool:
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        root.update()
        time.sleep(0.02)
    return bool(done())


@on_a_mac
@pytest.mark.parametrize("kind", ["question", "file"])
def test_the_work_runs_while_a_native_window_is_open(kind: str) -> None:
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    lib = mac_native._objc_runtime()
    timer: list[int] = []
    work: list[int] = []

    def step() -> None:
        work.append(len(timer))
        if len(work) == 4:
            mac_native._send(lib, None, mac_native._ns_app(lib), b"abortModal")

    def tick() -> None:
        timer.append(1)
        root.after(100, tick)

    # Without the timer the window would stay open for ever; no Python timeout ends a native loop.
    faulthandler.dump_traceback_later(60, exit=True)
    try:
        root.update()
        tick()
        assert mac_native.run_behind_native_windows(root, step)
        _until(root, lambda: len(timer) > 8)
        assert work == [], "it runs behind native windows only"
        if kind == "question":
            with pytest.raises(tk.TclError):  # no button was pressed: the test ended it
                messagebox.askyesno("t", "Quit anyway?", parent=root)
        else:
            filedialog.askopenfilename(parent=root)
        assert len(work) >= 4 and work[-1] == work[0], "Tk's own timer stood still meanwhile"
        assert _until(root, lambda: len(timer) > work[-1] + 3), "Tk's timers go on afterwards"
    finally:
        faulthandler.cancel_dump_traceback_later()
        root.destroy()

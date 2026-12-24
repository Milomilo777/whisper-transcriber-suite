"""The Work-offline bar must not poll the connection table on the Tk thread.

``tick`` called ``offline.poll_connections`` synchronously: that walks
psutil's per-process socket tables for the app AND every worker child,
which stalls Tk event processing for as long as it takes — every poll
cycle, while the bar is showing. The module's own NetworkLogWindow.verify
already runs its work off-thread; the bar must too.
"""
from __future__ import annotations

import threading
import time
import tkinter as tk
from queue import Queue
from types import SimpleNamespace
from typing import Callable

import pytest

from app.widgets import offline_status as osm
from core import offline
from tests.timing import HANG_TIMEOUT


@pytest.fixture(scope="module")
def root():
    try:
        r = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    yield r
    r.destroy()


class _Bridge:
    """post_to_main that just queues callbacks for the test to drain."""

    def __init__(self) -> None:
        self.queue: list[Callable[[], None]] = []

    def __call__(self, fn: Callable[[], None]) -> None:
        self.queue.append(fn)

    def drain(self) -> None:
        while self.queue:
            self.queue.pop(0)()


def test_tick_returns_before_a_slow_poll_finishes(root):
    bridge = _Bridge()
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    threads = []

    def slow_poll() -> offline.ConnectionCheck:
        threads.append(threading.current_thread())
        started.set()
        if threads[-1] is not threading.main_thread():
            release.wait(timeout=HANG_TIMEOUT)
        finished.set()
        return offline.ConnectionCheck(time.time(), True)

    bar = osm.OfflineStatusBar(root, post_to_main=bridge, poll=slow_poll)
    bar.pack()
    try:
        bar.tick()
        assert started.wait(timeout=HANG_TIMEOUT), "the poll never started"
        assert threads[0] is not threading.current_thread()
        assert not finished.is_set(), "tick blocked the Tk thread until the poll finished"
        release.set()
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline and bar.check is None:
            root.update()
            bridge.drain()
            time.sleep(0.02)
        assert bar.check is not None and bar.check.ok
    finally:
        release.set()
        bar.destroy()


def test_poll_failure_is_a_reported_check_not_a_crash(root):
    bridge = _Bridge()

    def bad_poll() -> offline.ConnectionCheck:
        raise RuntimeError("psutil exploded")

    bar = osm.OfflineStatusBar(root, post_to_main=bridge, poll=bad_poll)
    bar.pack()
    try:
        bar.tick()
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline and bar.check is None:
            root.update()
            bridge.drain()
            time.sleep(0.02)
        assert bar.check is not None
        assert bar.check.ok is False
        assert "psutil exploded" in (bar.check.error or "")
    finally:
        bar.destroy()


def test_offline_bar_recovers_lost_poll(root, monkeypatch):
    posted = _Bridge()
    workers = []
    monkeypatch.setattr(osm.threading, "Thread", lambda target, **kw: SimpleNamespace(
        start=lambda: workers.append(target)))
    result = offline.ConnectionCheck(time.time(), False, error="unavailable")
    bar = osm.OfflineStatusBar(root, post_to_main=posted, poll=lambda: result)
    bar.pack()
    try:
        bar.check = offline.ConnectionCheck(time.time(), True)
        bar.tick()
        assert bar._after_id is not None
        bar.check = offline.ConnectionCheck(time.time() - osm.FRESH_SECONDS - 1, True)
        bar.tick()
        assert "too old" in bar.text_var.get()
        assert len(workers) == 1
        workers.pop()()
        assert posted.queue
        bar.tick()  # no delivery from the main queue
        assert bar.check is result and not bar._polling
        assert bar._after_id is not None
        bar.tick()
        posted.drain()  # a delayed callback must not finish the next poll
        assert bar._polling and len(workers) == 1
    finally:
        bar.destroy()


def test_a_bar_hidden_during_a_poll_does_not_start_polling_again(root):
    bridge = _Bridge()
    started = threading.Event()
    release = threading.Event()

    def slow_poll() -> offline.ConnectionCheck:
        started.set()
        release.wait(timeout=HANG_TIMEOUT)
        return offline.ConnectionCheck(time.time(), True)

    bar = osm.OfflineStatusBar(root, post_to_main=bridge, poll=slow_poll)
    bar.pack()
    try:
        bar.tick()
        assert started.wait(timeout=HANG_TIMEOUT), "the poll never started"
        bar.check = offline.ConnectionCheck(time.time(), True)
        bar.hide()  # unpacks and cancels the timer while the poll is in the air
        assert bar.check is None
        release.set()
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline and bar._polling:
            root.update()
            bridge.drain()
            time.sleep(0.02)
        assert not bar._polling
        assert bar.check is None
        assert bar._after_id is None, "a hidden bar re-armed its poll timer"
    finally:
        release.set()
        bar.destroy()


def test_reopening_a_bar_discards_the_previous_sessions_poll(root):
    posted: Queue[Callable[[], None]] = Queue()
    release = threading.Event()
    calls = []

    def poll():
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            assert release.wait(timeout=HANG_TIMEOUT)
        return offline.ConnectionCheck(time.time(), True, processes=len(calls))

    bar = osm.OfflineStatusBar(root, post_to_main=posted.put, poll=poll)
    anchor = tk.Frame(root)
    anchor.pack()
    try:
        bar.show(before=anchor)
        bar.hide()
        bar.show(before=anchor)
        release.set()
        posted.get(timeout=HANG_TIMEOUT)()  # stale completion starts a fresh poll
        assert bar.check is None
        posted.get(timeout=HANG_TIMEOUT)()
        assert bar.check is not None and bar.check.processes == 2
    finally:
        release.set()
        bar.destroy()
        anchor.destroy()


@pytest.mark.parametrize("start_fails", [False, True])
def test_verify_recovers_missing_completion(root, monkeypatch, start_fails):
    posted, timers = _Bridge(), []
    monkeypatch.setattr(offline, "is_offline", lambda: True)
    monkeypatch.setattr(offline, "self_test", lambda: [offline.ProbeResult("probe", True, "refused")])
    win = osm.NetworkLogWindow(root, get_check=lambda: None, post_to_main=posted)

    def worker(target, **kw):
        def start():
            if start_fails:
                raise RuntimeError("no thread")
            target()
        return SimpleNamespace(start=start)

    monkeypatch.setattr(osm.threading, "Thread", worker)
    monkeypatch.setattr(win, "after", lambda delay, fn: timers.append(fn) or "timer")
    monkeypatch.setattr(win, "after_cancel", lambda token: timers.clear())
    try:
        win.verify()
        if not start_fails:
            assert posted.queue and timers
            timers.pop()()
        assert not win._verifying and not win.verify_button.instate(["disabled"])
        assert win._probes[0].detail == ("no thread" if start_fails else "refused")
        if not start_fails:
            win.verify()
            posted.queue.pop(0)()  # The first callback finally arrives.
            assert win._verifying
            posted.drain()
            assert not win._verifying and not timers
    finally:
        win.destroy()


def test_copy_uses_displayed_network_log(root, monkeypatch):
    monkeypatch.setattr(offline, "is_offline", lambda: True)
    check = offline.ConnectionCheck(time.time(), True)
    win = osm.NetworkLogWindow(root, get_check=lambda: check, post_to_main=_Bridge())
    try:
        copied = []
        monkeypatch.setattr(win, "clipboard_clear", copied.clear)
        monkeypatch.setattr(win, "clipboard_append", copied.append)
        visible = win.text.get("1.0", "end-1c")
        connection = offline.OpenConnection(12, "new process", "TCP", "192.0.2.1:443", False)
        check = offline.ConnectionCheck(time.time(), True, outside=(connection,))
        win.copy_all()
        assert copied == [visible]
        win.refresh()
        win.copy_all()
        assert connection.remote in copied[0]
    finally:
        win.destroy()


def test_privacy_log_follows_the_running_server_webhook(root, monkeypatch):
    from app.app import App

    monkeypatch.setattr(root, "app_config", {"server_webhook_url": "https://example.test/saved"}, raising=False)
    monkeypatch.setattr(root, "post_to_main", lambda fn: root.after_idle(fn), raising=False)
    handle = SimpleNamespace(is_running=lambda: True, webhook_url="https://example.test/live")
    monkeypatch.setattr(root, "_server_handle", handle, raising=False)
    win = App.open_network_log(root)
    try:
        assert "Web access webhook:" in win.content()
        assert "example.test" not in win.content()
        handle.is_running = lambda: False
        win.refresh()
        assert "Web access webhook:" not in win.text.get("1.0", "end")
    finally:
        win.destroy()


def test_check_privacy_answers_first_and_keeps_the_log_behind_details(root, monkeypatch):
    offline_on = [False]
    monkeypatch.setattr(offline, "is_offline", lambda: offline_on[0])
    config = {"transcribe_backend": "cloud_stt"}
    win = osm.NetworkLogWindow(root, get_check=lambda: None, post_to_main=_Bridge(), get_config=lambda: config)
    try:
        assert win.title() == "Check privacy"
        assert "is sent to an online service" in win.answer.cget("text")
        assert "Google Gemini API" in win.uses.cget("text")
        assert "App configuration" not in win.uses.cget("text") and "App configuration" in win.content()
        assert not win.details.is_open
        win.show_details()
        assert win.details.is_open
        offline_on[0] = True
        win.refresh()
        assert win.answer.cget("text") == "Your recordings and transcripts stay on this computer."
        assert win.uses.cget("text") == "Work offline is on, so the app makes no network connection."
    finally:
        win.destroy()

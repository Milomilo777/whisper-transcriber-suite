"""A second start hands its files to the open window and ends (core.second_start)."""
from __future__ import annotations

import json
import os
import queue
import socket
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import gui
from core import second_start
from tests.timing import HANG_TIMEOUT

pytestmark = pytest.mark.skipif(sys.platform == "darwin", reason="macOS shows the open window itself")


@pytest.fixture
def window(tmp_path, monkeypatch):
    """An open app: its thread (``run_main``) runs what the listener posts."""
    monkeypatch.setattr(second_start, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(second_start, "answers", True)
    calls: queue.Queue = queue.Queue()
    app = SimpleNamespace(shown=[], closing=False, calls=calls, busy=False)

    def main_thread():
        while (call := calls.get()) is not None:
            call()

    def post(call):
        if not app.busy:
            calls.put(call)

    thread = threading.Thread(target=main_thread, daemon=True)
    thread.start()
    app.stop = second_start.listen(app.shown.append, post, lambda: app.closing)
    app.file, = tmp_path.glob("running-*.json")
    yield app
    app.stop()
    calls.put(None)
    thread.join(HANG_TIMEOUT)


def test_the_open_window_gets_the_files_with_their_full_path(window, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert second_start.hand_over([]) and second_start.hand_over(["گفتار (1).mp3", str(tmp_path / "b.wav")])
    assert window.shown == [[], [str(tmp_path / "گفتار (1).mp3"), str(tmp_path / "b.wav")]]


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX traversal")
def test_launch_keeps_missing_parent_missing_in_both_windows(window, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APPIMAGE", raising=False)
    (tmp_path / "voice.wav").touch()
    assert gui._split_launch_args(["missing/.."]) == (["missing/.."], [])
    path = gui._launch_path("missing/../voice.wav")
    assert not os.path.exists(path)
    assert second_start.hand_over([str(tmp_path / "missing/../voice.wav")])
    assert not os.path.exists(window.shown[0][0])


def test_a_closing_a_stuck_or_a_closed_app_lets_the_second_start_open(window, monkeypatch):
    monkeypatch.setattr(second_start, "_ANSWER_S", 0.2)
    window.closing = True
    assert not second_start.hand_over(["a.mp3"])
    window.closing, window.busy = False, True
    assert not second_start.hand_over(["a.mp3"])
    window.busy = False
    assert second_start.hand_over([])
    window.stop()
    assert not window.file.exists() and not second_start.hand_over(["a.mp3"])
    assert window.shown == [[]]


def test_an_answer_that_comes_too_late_does_not_open_the_files_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(second_start, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(second_start, "answers", True)
    monkeypatch.setattr(second_start, "_ANSWER_S", 0.2)
    shown, late = [], []
    stop = second_start.listen(shown.append, late.append, lambda: False)
    try:
        assert not second_start.hand_over(["a.mp3"])  # opens them itself now
        late[0]()
        assert shown == []
    finally:
        stop()


@pytest.mark.parametrize("change", [
    {"program": "elsewhere"}, {"display": ":7"}, {"secret": "wrong"}, {"port": "x"}, {"port": 99999999}, None])
def test_another_program_a_wrong_secret_or_a_damaged_file_opens_a_window(window, change):
    found = json.loads(window.file.read_text(encoding="utf-8"))
    window.file.write_text("[1" if change is None else json.dumps({**found, **change}), encoding="utf-8")
    assert not second_start.hand_over(["a.mp3"]) and window.shown == []


def test_strangers_on_the_port_do_not_end_the_listener(window):
    port = json.loads(window.file.read_text(encoding="utf-8"))["port"]
    for sent in (b"GET / HTTP/1.1\r\n\r\n", b"[]\n", b'{"secret": 1, "paths": []}\n', b"\xff\n", b""):
        with socket.create_connection(("127.0.0.1", port), timeout=HANG_TIMEOUT) as link:
            link.sendall(sent)
    assert second_start.hand_over([]) and window.shown == [[]]


def test_the_newest_window_answers_and_after_it_the_older_one(window, monkeypatch):
    monkeypatch.setattr(second_start, "_ANSWER_S", 0.2)
    newer: list = []
    stuck = False
    stop = second_start.listen(newer.append, lambda call: None if stuck else call(), lambda: False)
    os.utime(window.file, (1, 1))
    try:
        assert second_start.hand_over([]) and (window.shown, newer) == ([], [[]])
        stuck = True
        assert second_start.hand_over([]) and (window.shown, newer) == ([[]], [[]])
    finally:
        stop()
    assert second_start.hand_over([]) and window.shown == [[], []]


def test_what_a_crash_left_behind_costs_no_time_and_goes(window):
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    left = window.file.with_name("running-0.json")
    left.write_text(json.dumps({**json.loads(window.file.read_text(encoding="utf-8")), "port": port}), encoding="utf-8")
    os.utime(window.file, (1, 1))
    begin = time.monotonic()
    assert second_start.hand_over([]) and window.shown == [[]]
    assert time.monotonic() - begin < 1.5  # Windows itself tries a closed port for two seconds
    assert not left.exists() and window.file.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_only_the_person_can_read_the_secret(window):
    assert window.file.stat().st_mode & 0o077 == 0


def test_a_copy_opened_on_purpose_does_not_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(second_start, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(second_start, "answers", False)
    second_start.listen(lambda _paths: None, lambda _call: None, lambda: False)()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("argv, taken, asked, ran", [
    ([], True, [[]], []),
    ([], False, [[]], [[]]),
    ([__file__], True, [[__file__]], []),
    ([__file__], False, [[__file__]], [[__file__]]),
    (["--second-copy"], True, [], [[]]),
    (["--second-copy", __file__], True, [], [[__file__]]),
    (["--safe-mode"], True, [], [[]]),
    (["--wait-for-pid", "0"], True, [], [[]]),  # a restart: its window was open a moment ago
])
def test_what_a_start_does(monkeypatch, argv, taken, asked, ran):
    import app

    asks: list = []
    runs: list = []
    monkeypatch.setattr(second_start, "answers", True)
    monkeypatch.setattr(second_start, "hand_over", lambda paths: asks.append(paths) or taken)
    monkeypatch.setattr(app, "run", lambda paths=None: runs.append(paths or []))
    monkeypatch.setattr(gui, "_hold_app_mutex", lambda: None)
    monkeypatch.setattr(gui, "_activate_safe_mode", lambda: None)
    monkeypatch.setattr(gui, "_gui_ran", False)
    monkeypatch.setattr(sys, "argv", ["gui.py", *argv])
    assert gui.main() == 0
    assert (asks, runs) == (asked, ran)
    assert second_start.answers is ("--second-copy" not in argv)


@pytest.mark.parametrize("answers, flag", [(True, []), (False, ["--second-copy"])])
def test_a_second_copy_starts_again_as_one(monkeypatch, answers, flag):
    from core import process_exit

    started: list = []
    monkeypatch.setattr(second_start, "answers", answers)
    monkeypatch.setattr(process_exit, "_relaunch", [["python", __file__]])
    monkeypatch.setattr(process_exit.subprocess, "Popen", lambda command, **_options: started.append(command))
    process_exit._spawn_relaunch()
    assert started == [["python", __file__, *flag, "--wait-for-pid", str(os.getpid())]]


def test_the_running_app_answers_and_has_its_buttons(tmp_path, monkeypatch):
    import app
    from app import crash_report, dpi
    from app.widgets import platform
    from core import offline

    monkeypatch.setattr(second_start, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(second_start, "answers", True)
    monkeypatch.setattr(second_start, "_ANSWER_S", 0.2)
    monkeypatch.setattr(dpi, "enable_dpi_awareness", lambda: None)
    monkeypatch.setattr(offline, "install_network_guard", lambda: None)
    monkeypatch.setattr(crash_report, "install_excepthook", lambda: None)
    translated: list = []
    monkeypatch.setattr(platform, "translate_message_buttons", translated.append)
    asked: list = []

    class FakeApp:
        def __init__(self):
            self._closing, self.shown = False, []
            self.show_again = self.shown.append
            self.post_to_main = lambda call: call()

        def after(self, _ms, _call):
            return "after#1"

        def after_cancel(self, _timer):
            pass

        def mainloop(self):
            asked.append(second_start.hand_over([]))
            self._exit_prompt_open = True  # "Exit anyway?": the window may be gone in a moment
            asked.append(second_start.hand_over(["a.mp3"]))
            self._exit_prompt_open, self._closing = False, True
            asked.append(second_start.hand_over(["a.mp3"]))
            asked.append(self.shown)

    monkeypatch.setitem(sys.modules, "app.app", SimpleNamespace(App=FakeApp))
    monkeypatch.setattr(app, "_app_keepalive", None)
    app.run()
    assert asked == [True, False, False, [[]]]
    assert translated == [app._app_keepalive]
    assert list(tmp_path.glob("running*")) == []


@pytest.mark.parametrize("state, deiconified", [("withdrawn", True), ("iconic", True), ("normal", False), ("zoomed", False)])
def test_the_window_comes_to_the_front_and_opens_the_files(monkeypatch, state, deiconified):
    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", "win32")
    calls: list = []
    fake = SimpleNamespace(state=lambda: state, open_paths=calls.append,
                           **{name: (lambda name=name: calls.append(name))
                              for name in ("deiconify", "lift", "focus_force")})
    App.show_again(fake, ["a.mp3"])  # type: ignore[arg-type]
    # deiconify would give a maximised window its small size back.
    assert calls == [*(["deiconify"] if deiconified else []), "lift", "focus_force", ["a.mp3"]]


def test_full_profile_hands_over_only_its_own_files(tmp_path, monkeypatch):
    import errno
    profile = tmp_path / "full"
    monkeypatch.setattr(second_start, "user_data_dir", lambda: profile)
    monkeypatch.setattr("platformdirs.user_cache_dir", lambda *_: tmp_path / "cache")
    monkeypatch.setattr(second_start, "answers", True)
    replace = os.replace

    def full(src, dst):
        if os.path.dirname(dst) == str(profile):
            raise OSError(errno.ENOSPC, "full")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", full)
    shown = []
    stop = second_start.listen(shown.append, lambda call: call(), lambda: False)
    try:
        assert second_start.hand_over(["می‌روم.wav"])
        assert second_start.hand_over([])
        monkeypatch.setattr(second_start, "user_data_dir", lambda: tmp_path / "other")
        assert not second_start.hand_over([])
    finally:
        stop()
    assert not list(tmp_path.rglob("running-*"))

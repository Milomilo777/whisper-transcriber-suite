"""A second start hands its files to the open window and ends (core.second_start)."""
from __future__ import annotations

import json
import os
import queue
import socket
import sys
import threading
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
    app = SimpleNamespace(shown=[], closing=False, calls=calls, file=tmp_path / "running.json", busy=False)

    def main_thread():
        while (call := calls.get()) is not None:
            call()

    def post(call):
        if not app.busy:
            calls.put(call)

    thread = threading.Thread(target=main_thread, daemon=True)
    thread.start()
    app.stop = second_start.listen(app.shown.append, post, lambda: app.closing)
    yield app
    app.stop()
    calls.put(None)
    thread.join(HANG_TIMEOUT)


def test_the_open_window_gets_the_files_with_their_full_path(window, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert second_start.hand_over([]) and second_start.hand_over(["گفتار (1).mp3", str(tmp_path / "b.wav")])
    assert window.shown == [[], [str(tmp_path / "گفتار (1).mp3"), str(tmp_path / "b.wav")]]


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


def test_the_file_of_a_newer_window_stays(window):
    window.file.write_text("{}", encoding="utf-8")
    window.stop()
    assert window.file.read_text(encoding="utf-8") == "{}"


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

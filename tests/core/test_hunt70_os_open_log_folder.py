"""The log folder opens on Linux without waiting for the file manager on the window's thread."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from core import logging_setup
from tests.timing import HANG_TIMEOUT


class _Opener:
    def __init__(self, code: int | None, closed: threading.Event) -> None:
        self.code, self.closed = code, closed
        self.waited_on: list[threading.Thread] = []
        self.done = threading.Event()

    def wait(self, timeout: float | None = None) -> int:
        self.waited_on.append(threading.current_thread())
        try:
            if threading.current_thread() is not threading.main_thread():
                self.closed.wait(HANG_TIMEOUT)
            if self.code is None:
                raise subprocess.TimeoutExpired("xdg-open", timeout or 0)
            return self.code
        finally:
            self.done.set()


def _on_linux(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opener: _Opener) -> None:
    monkeypatch.setattr(logging_setup, "user_log_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "name", "posix")

    def run(*_a: Any, **_k: Any) -> None:
        pytest.fail("subprocess.run waits until the file manager is closed")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **_kw: opener)


def test_opening_the_log_folder_does_not_wait_for_the_file_manager(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    closed = threading.Event()
    opener = _Opener(None, closed)
    with monkeypatch.context() as patched:
        _on_linux(patched, tmp_path, opener)
        try:
            opened = logging_setup.open_log_folder()
            assert threading.main_thread() not in opener.waited_on
        finally:
            closed.set()
        assert opener.done.wait(HANG_TIMEOUT)
    assert opened == tmp_path


def test_a_failing_opener_is_logged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    closed = threading.Event()
    closed.set()
    opener = _Opener(3, closed)
    before = set(threading.enumerate())
    with monkeypatch.context() as patched, caplog.at_level(logging.WARNING):
        _on_linux(patched, tmp_path, opener)
        logging_setup.open_log_folder()
        for thread in set(threading.enumerate()) - before:
            thread.join(HANG_TIMEOUT)
    assert "Failed to open log folder" in caplog.text and "exit code 3" in caplog.text

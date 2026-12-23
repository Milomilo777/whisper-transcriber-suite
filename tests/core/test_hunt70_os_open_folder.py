""""Open folder" on Linux does not wait for a file manager that stays in the foreground."""
from __future__ import annotations

import os
import subprocess
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from app.widgets import platform as plat
from tests.timing import HANG_TIMEOUT


class _StaysOpen:
    """``xdg-open`` on a desktop where it runs the file manager in the foreground."""

    def __init__(self, cmd: list[str], **_kw: Any) -> None:
        self.cmd = cmd

    def wait(self, timeout: float | None = None) -> int:
        assert timeout is not None, "waited for the file manager to be closed"
        raise subprocess.TimeoutExpired(self.cmd, timeout)


def _on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plat, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(plat, "os", types.SimpleNamespace(name="posix", path=os.path))


def test_open_folder_on_linux_does_not_wait_for_the_file_manager(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    _on_linux(monkeypatch)
    started: list[list[str]] = []

    def popen(cmd: list[str], **kw: Any) -> _StaysOpen:
        started.append(cmd)
        return _StaysOpen(cmd, **kw)

    def run(cmd: list[str], **_kw: Any) -> None:
        pytest.fail("subprocess.run waits until the file manager is closed")

    monkeypatch.setattr(plat.subprocess, "Popen", popen)
    monkeypatch.setattr(plat.subprocess, "run", run)
    assert plat.open_folder(str(tmp_path)) is True
    assert started == [["xdg-open", str(tmp_path)]]


def test_open_folder_from_a_window_returns_while_the_file_manager_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    _on_linux(monkeypatch)
    closed = threading.Event()
    waited_on: list[threading.Thread] = []

    class _FileManager:
        def wait(self, timeout: float | None = None) -> int:
            waited_on.append(threading.current_thread())
            if threading.current_thread() is not threading.main_thread():
                closed.wait(HANG_TIMEOUT)
            raise subprocess.TimeoutExpired("xdg-open", timeout or 0)

    monkeypatch.setattr(plat.subprocess, "Popen", lambda cmd, **_kw: _FileManager())
    window = types.SimpleNamespace(after=lambda _ms, _func: "after#1")
    try:
        assert plat.open_folder(str(tmp_path), parent=window) is True  # type: ignore[arg-type]
        assert threading.main_thread() not in waited_on, "the Tk thread waited for the opener"
    finally:
        closed.set()


def test_open_folder_on_linux_still_reports_a_failed_opener(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    _on_linux(monkeypatch)
    shown: list[str] = []
    monkeypatch.setattr(plat.subprocess, "Popen",
                        lambda cmd, **_kw: types.SimpleNamespace(wait=lambda timeout=None: 3))
    monkeypatch.setattr(plat.messagebox, "showerror", lambda title, msg, **_k: shown.append(msg))
    assert plat.open_folder(str(tmp_path)) is False
    assert len(shown) == 1 and "exit code 3" in shown[0]

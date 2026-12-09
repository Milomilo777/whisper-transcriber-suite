"""measure_startup must clean up only the process it spawned.

The old cleanup ran ``taskkill /F /IM WhisperTranscriberSuite.exe``: /IM
matches EVERY process with that image name, so measuring while the real
installed app was open force-killed the user's session, and measuring a
renamed copy (the documented usage) leaked the measured app.

It must also recognise the app's real main window ("Whisper Transcriber Suite v<version>"),
and only one that belongs to the process it started.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import measure_startup as ms  # noqa: E402


def test_measure_kills_only_the_process_it_started(monkeypatch):
    class _Proc:
        pid = 4242

    seen: dict[str, object] = {}

    monkeypatch.setattr(ms.subprocess, "Popen", lambda *a, **k: _Proc())
    monkeypatch.setattr(
        ms.subprocess, "run", lambda cmd, **k: seen.setdefault("cmd", cmd)
    )
    monkeypatch.setattr(ms, "_find_window_with_title", lambda pid, title: 99)
    monkeypatch.setattr(ms.time, "sleep", lambda _s: None)

    assert ms.measure(Path("some.exe")) is not None

    cmd = list(seen["cmd"])  # type: ignore[arg-type]
    assert "/PID" in cmd and "4242" in cmd, cmd
    assert "/IM" not in cmd, cmd
    assert "/T" in cmd, cmd  # the spawned worker tree goes with it


# ---------------------------------------------------------------- the window it waits for


def test_window_title_is_the_apps_real_main_window_title():
    import core

    app_source = (Path(__file__).resolve().parent.parent / "app" / "app.py").read_text(encoding="utf-8")
    assert f'self._base_title = f"{ms.WINDOW_TITLE} v{{_APP_VERSION}}"' in app_source
    base = f"{ms.WINDOW_TITLE} v{core.__version__}"
    for title in (
        base,
        f"{base} \u2014 34% transcribing foo.mp4",
        f"{base} \u2014 Work offline",
    ):
        assert ms._is_app_window_title(title), title


@pytest.mark.parametrize("title", [
    "Transcription helper",              # the title this tool used to wait for: no window has it
    "Whisper Transcriber Suite",         # an app dialog, not the main window
    "About Whisper Transcriber Suite",
    "Notepad",
    "",
])
def test_other_titles_are_not_the_main_window(title):
    assert not ms._is_app_window_title(title)


def test_descendants_are_the_started_process_and_everything_below_it():
    parents = {1: 0, 10: 1, 11: 10, 12: 10, 13: 12, 20: 1, 21: 20, 0: 0}
    assert ms._descendants(10, parents) == {10, 11, 12, 13}
    assert ms._descendants(20, parents) == {20, 21}
    assert ms._descendants(99, parents) == {99}  # nothing below an unknown pid
    assert ms._descendants(0, {0: 0, 5: 0, 6: 5}) == {0, 5, 6}  # a self-parented root ends


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Win32 window enumeration")


@windows_only
def test_process_table_lists_this_process_under_its_parent():
    parents = ms._process_parents()
    assert parents[os.getpid()] == os.getppid()


@pytest.fixture
def native_window():
    """A real visible top-level window of this process, off screen, with the app's title."""
    from ctypes import wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateWindowExW.restype = wt.HWND
    user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    ]
    user32.DestroyWindow.argtypes = [wt.HWND]
    ws_visible, ws_popup = 0x10000000, 0x80000000
    tool_window, no_activate = 0x00000080, 0x08000000  # no taskbar button, never takes the focus
    hwnd = user32.CreateWindowExW(
        tool_window | no_activate, "STATIC", f"{ms.WINDOW_TITLE} v9.9.9", ws_visible | ws_popup,
        -32000, -32000, 10, 10, None, None, None, None,
    )
    user32.IsWindowVisible.argtypes = [wt.HWND]
    if not hwnd:
        pytest.skip("this session cannot create a window")
    if not user32.IsWindowVisible(hwnd):
        # A non-interactive session (a service, a windowless SSH login) never shows windows.
        user32.DestroyWindow(hwnd)
        pytest.skip("this session cannot show a window")
    try:
        yield hwnd
    finally:
        user32.DestroyWindow(hwnd)


@windows_only
def test_finds_a_window_of_the_started_process(native_window):
    assert ms._find_window_with_title(os.getpid(), ms.WINDOW_TITLE) == native_window


@windows_only
def test_finds_a_window_of_a_process_below_the_started_one(native_window):
    # A onefile build's bootloader is the started process; the app window belongs to its child.
    assert ms._find_window_with_title(os.getppid(), ms.WINDOW_TITLE) == native_window


@windows_only
def test_ignores_a_window_of_an_app_that_was_already_open(native_window):
    """The measured process is another one: this process's window is not its window."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert ms._find_window_with_title(other.pid, ms.WINDOW_TITLE) is None
    finally:
        other.kill()
        other.wait()

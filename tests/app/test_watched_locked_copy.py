"""A Windows copy that pauses keeps its full size and time, but holds the file locked."""
from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from app.app import _WATCH_EMPTY_CHECKS, App
from tests.app.test_file_input import _watch_app

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="share modes are a Windows thing")


def _lock(path: str) -> Callable[[], object]:
    """Open *path* the way a running copy does: nobody else may open it."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    handle = kernel32.CreateFileW(path, 0x40000000, 0, None, 3, 0, None)
    assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()
    return lambda: kernel32.CloseHandle(wintypes.HANDLE(handle))


def _media(tmp_path: Path) -> str:
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"x" * 100)
    return str(path)


def test_a_locked_file_is_queued_only_after_the_copy_lets_go(tmp_path: Path) -> None:
    media = _media(tmp_path)
    ready: list[Callable[[], None]] = []
    fake, timer = _watch_app(ready)
    release = _lock(media)
    try:
        App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
        for _ in range(6):
            aid, fn = timer.pending.popitem()
            fn()
        assert ready == [], "queued while another program still held the file"
    finally:
        release()
    timer.run_all()
    ready[0]()
    assert [t.file_path for t in fake.queue] == [media]


def test_a_file_that_stays_locked_is_not_dropped_silently(tmp_path: Path) -> None:
    media = _media(tmp_path)
    ready: list[Callable[[], None]] = []
    fake, timer = _watch_app(ready)
    release = _lock(media)
    try:
        App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
        for _ in range(_WATCH_EMPTY_CHECKS + 2):
            if not timer.pending:
                break
            aid, fn = timer.pending.popitem()
            fn()
        assert len(ready) == 1, "after the long wait the job is queued and reports the reason"
    finally:
        release()

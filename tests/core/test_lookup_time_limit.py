"""A yt-dlp that hangs ends at its time limit, with its children, and never keeps the caller waiting."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

import app.services.format_service as fs
from core import js_runtime, yt_dlp_update
from tests.core.test_format_service import _LookupApp
from tests.core.test_worker_lifecycle import HANG_TIMEOUT

psutil = pytest.importorskip("psutil")

# A loader that hands its output pipes to a hanging child, as the onefile yt-dlp does.
_LEAVE = (
    "import os, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
    "stdout=sys.stdout, stderr=sys.stderr, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))\n"
    "with open(sys.argv[1] + '.tmp', 'w') as f: f.write(str(child.pid))\n"
    "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
)
_LOADER = _LEAVE + "time.sleep(60)\n"


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + HANG_TIMEOUT
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.05)
    psutil.Process(pid).kill()     # do not leak it into the rest of the run
    return False


def _hang_after(monkeypatch, pid_file: Path):
    """Every yt-dlp start becomes a loader with a hanging child; the limit runs once both live."""
    class Loader(subprocess.Popen):
        def __init__(self, cmd, **kwargs):
            self.hangs = cmd[0] != "taskkill"  # ending the tree must really happen
            super().__init__([sys.executable, "-c", _LOADER, str(pid_file)] if self.hangs else cmd, **kwargs)

        def communicate(self, *args, **kwargs):
            if not self.hangs:
                return super().communicate(*args, **kwargs)
            deadline = time.monotonic() + HANG_TIMEOUT
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            kwargs["timeout"] = min(kwargs.get("timeout") or 60, 1)
            return super().communicate(*args, **kwargs)

    monkeypatch.setattr(yt_dlp_update.subprocess, "Popen", Loader)


def test_a_hanging_lookup_ends_with_its_child_and_reports_it(tmp_path, monkeypatch):
    pid_file = tmp_path / "child.pid"
    _hang_after(monkeypatch, pid_file)
    monkeypatch.setattr(fs, "yt_dlp_js_args", lambda _path=None: [])
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, name="": fn())
    monkeypatch.setattr(fs.smtv_mod, "parse_episode_id", lambda _u: None)
    app = _LookupApp("")
    started = time.monotonic()
    fs.FormatService(app).lookup_formats()  # type: ignore[arg-type]
    assert time.monotonic() - started < 40
    event = app.format_events.get_nowait()
    assert event[0] == "error" and "timed out" in event[2]
    assert _gone(int(pid_file.read_text()))


def test_a_hanging_version_check_ends_with_its_child(tmp_path, monkeypatch):
    pid_file = tmp_path / "child.pid"
    _hang_after(monkeypatch, pid_file)
    exe = tmp_path / "yt-dlp"
    exe.write_bytes(b"")
    started = time.monotonic()
    assert js_runtime.yt_dlp_version(str(exe)) == ()
    assert time.monotonic() - started < 40
    assert _gone(int(pid_file.read_text()))


def test_a_survivor_that_holds_the_output_does_not_block_the_limit(tmp_path):
    """The started process is gone, its child lives on and keeps the pipes: nothing links the two."""
    pid_file = tmp_path / "child.pid"
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            yt_dlp_update.run_killing_tree(
                [sys.executable, "-c", _LEAVE, str(pid_file)], timeout=3, capture_output=True, text=True)
        assert time.monotonic() - started < 40
    finally:
        try:
            psutil.Process(int(pid_file.read_text())).kill()
        except psutil.NoSuchProcess:
            pass

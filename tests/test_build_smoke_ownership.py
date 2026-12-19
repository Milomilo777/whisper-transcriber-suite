"""A Windows smoke run can coexist with a user's running copy of the same exe."""
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.timing import HANG_TIMEOUT


def test_smoke_does_not_check_or_stop_unrelated_copies_by_image_name():
    # Inspect the commands without ever running the build or killing a process.
    script = (Path(__file__).resolve().parents[1] / "build.bat").read_text(encoding="utf-8")
    unsafe = [
        line.strip() for line in script.splitlines()
        if re.match(r"(?i)^\s*@?(?:tasklist|taskkill)(?:\.exe)?\s", line)
        and re.search(r"(?i)(?:/IM\s|IMAGENAME\s+eq\s)", line)
        and not re.search(r"(?i)(?:/PID\s|PID\s+eq\s)", line)
    ]
    assert not unsafe, f"Another running copy also matches these commands: {unsafe}"
    assert r'python "%REPO%tools\build_smoke.py" "%EXE%"' in script


@pytest.mark.skipif(sys.platform != "win32", reason="Windows build")
@pytest.mark.parametrize("early_exit", [False, True])
def test_smoke_checks_only_its_child_and_cleans_up_its_tree(tmp_path, early_exit):
    from tools.build_smoke import smoke

    flags = subprocess.CREATE_NO_WINDOW
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=flags)
    try:
        assert not smoke([sys.executable, "-c", "raise SystemExit(0)"])
        assert other.poll() is None
        marker = tmp_path / "child alive.txt"
        child = f"import time; f = open({str(marker)!r}, 'w'); time.sleep(30)"
        launch = (
            "import os, subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', {child!r}], creationflags=subprocess.CREATE_NO_WINDOW)\n"
            f"while not os.path.exists({str(marker)!r}): time.sleep(0.01)\n"
            f"time.sleep({0 if early_exit else 30})"
        )
        assert smoke([sys.executable, "-c", launch], timeout_ms=5000) is not early_exit
        assert marker.exists()
        # A surviving descendant would still hold this file open on Windows.
        deadline = time.monotonic() + 5
        while True:
            try:
                marker.unlink()
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait(timeout=HANG_TIMEOUT)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows build")
def test_failed_job_assignment_stops_the_suspended_process(monkeypatch):
    import _winapi

    from core.local_llm_server import _WinJob
    from tools.build_smoke import smoke

    handles = []

    def refuse(self, pid):
        handles.append(_winapi.OpenProcess(0x00100001, False, pid))  # SYNCHRONIZE | PROCESS_TERMINATE
        raise OSError("cannot assign")

    monkeypatch.setattr(_WinJob, "assign", refuse)
    try:
        with pytest.raises(OSError, match="cannot assign"):
            smoke([sys.executable, "-c", "import time; time.sleep(30)"])
        assert _winapi.WaitForSingleObject(handles[0], 0) == _winapi.WAIT_OBJECT_0
    finally:
        for handle in handles:
            try:
                if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT:
                    _winapi.TerminateProcess(handle, 1)
                    _winapi.WaitForSingleObject(handle, 5000)
            finally:
                _winapi.CloseHandle(handle)

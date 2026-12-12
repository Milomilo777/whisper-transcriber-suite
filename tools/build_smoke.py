"""Check the lifetime of the Windows build without touching other instances."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def smoke(command: list[str], timeout_ms: int = 5000) -> bool:
    """Run the new copy in a private kill-on-close job, even during startup."""
    import _winapi
    import ctypes
    from ctypes import wintypes

    from core.local_llm_server import _WinJob

    resume = ctypes.WinDLL("kernel32", use_last_error=True).ResumeThread
    resume.argtypes = [wintypes.HANDLE]
    resume.restype = wintypes.DWORD
    # Assign the process before it can create children or hand off and exit.
    create_suspended = 0x00000004
    startup = subprocess.STARTUPINFO()
    startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    job = _WinJob()
    process = thread = None
    try:
        process, thread, pid, _ = _winapi.CreateProcess(
            command[0], subprocess.list2cmdline(command), None, None, False,
            subprocess.CREATE_NO_WINDOW | create_suspended, None,
            str(Path(command[0]).parent), startup,
        )
        try:
            job.assign(pid)
        except BaseException:
            _winapi.TerminateProcess(process, 1)
            raise
        if resume(thread) == 0xFFFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        return _winapi.WaitForSingleObject(process, timeout_ms) == _winapi.WAIT_TIMEOUT
    finally:
        job.close()
        if thread is not None:
            _winapi.CloseHandle(thread)
        if process is not None:
            try:
                if _winapi.WaitForSingleObject(process, 5000) != _winapi.WAIT_OBJECT_0:
                    raise TimeoutError("The smoke process did not stop.")
            finally:
                _winapi.CloseHandle(process)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(0 if smoke([sys.argv[1]]) else 3)

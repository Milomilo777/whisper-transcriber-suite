"""Measure the time from spawning WhisperTranscriberSuite.exe to its main window
becoming visible. Uses the Win32 EnumWindows API via ctypes so it has
no third-party dependencies.

Usage:
    python tools/measure_startup.py [path/to/WhisperTranscriberSuite.exe]

Default exe path: dist/WhisperTranscriberSuite.exe relative to repo root.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import subprocess
import sys
import time
from pathlib import Path


#: The app's base window title. The main window is "<base> v<version>" and gains " — ..." while a
#: job runs or Work offline is on (``app.app.App._base_title`` / ``_refresh_window_title``).
WINDOW_TITLE = "Whisper Transcriber Suite"


def _is_app_window_title(title: str, base: str = WINDOW_TITLE) -> bool:
    """True for the title of the app's main window: ``<base> v<version>`` and what follows it."""
    return title.startswith(base + " v")


def _descendants(root: int, parents: dict[int, int]) -> set[int]:
    """*root* and every process below it in *parents* (pid -> parent pid)."""
    tree = {root}
    grew = True
    while grew:
        grew = False
        for pid, parent in parents.items():
            if parent in tree and pid not in tree:
                tree.add(pid)
                grew = True
    return tree


def _process_parents() -> dict[int, int]:
    """pid -> parent pid of every running process (Toolhelp snapshot)."""

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
            ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
            ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot is None or snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    parents: dict[int, int] = {}
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(ProcessEntry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return parents


def _find_window_with_title(target_pid: int, expected_title: str) -> int | None:
    """Find a visible window of the process *target_pid* started, or of one below it, whose
    title is the app's main window title (see :func:`_is_app_window_title`).

    The window may belong to a child of the started process (a onefile build's bootloader
    starts the real app), so every process below it counts. A window of any other process
    never does, so an app instance that was already open before the measurement cannot end it
    early.
    """
    user32 = ctypes.windll.user32  # type: ignore
    tree = _descendants(target_pid, _process_parents())
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)  # type: ignore
    def callback(hwnd: int, _lparam: int) -> int:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if not _is_app_window_title(buf.value, expected_title):
            return True
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value not in tree:
            return True
        found.append(hwnd)
        return False

    user32.EnumWindows(callback, 0)
    return found[0] if found else None


def measure(exe: Path, timeout_s: float = 1200.0) -> float | None:
    start = time.time()
    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent))
    try:
        while time.time() - start < timeout_s:
            hwnd = _find_window_with_title(proc.pid, WINDOW_TITLE)
            if hwnd is not None:
                return time.time() - start
            time.sleep(0.1)
        return None
    finally:
        # Kill THIS process tree by pid, never by image name: /IM matches
        # every process with that name, so measuring a differently named
        # copy leaked the started app, and measuring while the real
        # installed app was open force-killed the user's session.
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(2)


def main() -> int:
    exe = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        Path(__file__).resolve().parent.parent / "dist" / "WhisperTranscriberSuite.exe"
    )
    if not exe.exists():
        print(f"exe not found: {exe}", file=sys.stderr)
        return 2
    print(f"measuring startup for {exe}")
    print(f"size: {exe.stat().st_size / (1024 * 1024):.1f} MB")

    runs: list[float] = []
    for i in range(3):
        elapsed = measure(exe)
        if elapsed is None:
            print(f"run {i + 1}: window did not appear within 1200 s")
            return 1
        print(f"run {i + 1}: {elapsed:.2f} s")
        runs.append(elapsed)

    runs.sort()
    print(f"median: {runs[len(runs) // 2]:.2f} s")
    print(f"min: {min(runs):.2f} s")
    print(f"max: {max(runs):.2f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())

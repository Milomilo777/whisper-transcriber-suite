"""A bounded, local breadcrumb for exits that cannot report over stdio."""
from __future__ import annotations

import faulthandler
import json
import os
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any

EXIT_FILE_ENV = "WHISPER_WORKER_EXIT_FILE"
_KEYS = ("last_stage", "observed_code", "exception_family", "run_id")
_MAX_BYTES = 512
_WRITE_LOCK = threading.Lock()
_SIGKILL = -9
_PROC = Path("/proc")
_CGROUPS = Path("/sys/fs/cgroup")
_LOW_MEMORY_MB = 512


def _closed_fields(fields: dict[str, str | None]) -> dict[str, str]:
    from .failure_clue import sanitise_clue

    clean = sanitise_clue({k: fields[k] for k in _KEYS if k in fields})
    return {k: clean[k] for k in _KEYS if clean.get(k) not in (None, "none", "other")}


def enable_native_trace() -> None:
    try:
        faulthandler.enable(file=sys.stderr)
    except (AttributeError, OSError, RuntimeError, ValueError):
        pass  # A windowless or embedded interpreter may have no stderr.


def record(stage: str | None = None, *, code: str | None = None,
           family: str | None = None, run_id: str | None = None) -> None:
    """Publish a small record atomically, even when both worker streams fail."""
    if not os.environ.get(EXIT_FILE_ENV):
        return
    try:
        fields: dict[str, str | None] = dict(zip(_KEYS, (stage, code, family, run_id)))
        _write(_closed_fields(fields) if any(fields.values()) else {})
    except Exception:  # Best effort, including under memory or disk pressure.
        pass


def _write(fields: dict[str, str]) -> None:
    name = os.environ.get(EXIT_FILE_ENV)
    if name:
        path = Path(name)
        pending = path.with_suffix(".new")
        with _WRITE_LOCK:
            pending.write_text(json.dumps(fields), encoding="ascii")
            pending.replace(path)


def record_bootstrap_error(exc: BaseException) -> None:
    """The normal worker reporter may not be importable yet."""
    if isinstance(exc, SystemExit) and exc.code in (None, 0):
        return
    if isinstance(exc, ImportError):
        code = "worker_import_failed"
    elif isinstance(exc, SystemExit):
        code = "worker_system_exit"
    else:
        code = "worker_python_error"
    fields = {"observed_code": code}
    if isinstance(exc, MemoryError):
        fields["exception_family"] = "MemoryError"
    try:
        _write(fields)
    except Exception:
        pass


def read(path: Path) -> dict[str, str]:
    """Read only registered evidence from the file of a dead worker."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) <= _MAX_BYTES:
            data = json.loads(raw)
            if isinstance(data, dict):
                return _closed_fields(data)
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def combine(breadcrumb: dict[str, str], stderr: dict[str, str],
            run_id: str | None) -> dict[str, str]:
    if breadcrumb.get("run_id") not in (None, run_id):
        return stderr
    result = dict(stderr)
    for key, value in breadcrumb.items():
        if key != "run_id" and (result.get(key) in (None, "none", "other") or
                                (key == "observed_code" and result.get(key) == "worker_native_abort")):
            result[key] = value
    if breadcrumb and result.get("observed_code") in (None, "none"):
        result["observed_code"] = "worker_exit_without_report"
    if result != stderr:
        result.pop("fingerprint", None)
    return result


class MemoryWatch:
    """Tells a worker the system killed for lack of memory from one killed by hand.

    Both end with signal 9, and the memory is free again once the worker is gone, so the
    signs are read while it lives. Only the last minute counts (one sample per heartbeat,
    every 5 s): an older shortage did not end this worker."""

    def __init__(self) -> None:
        self._samples: deque[tuple[tuple[str, int] | None, bool]] = deque(maxlen=12)

    def sample(self) -> None:
        if sys.platform != "win32":
            self._samples.append((_oom_kills(), _memory_short()))

    def explains(self, return_code: Any) -> bool:
        if return_code != _SIGKILL or not self._samples:
            return False
        before, now = self._samples[0][0], _oom_kills()
        if before and now and before[0] == now[0] and now[1] > before[1]:
            return True
        return any(short for _kills, short in self._samples)


def _oom_kills() -> tuple[str, int] | None:
    """How many programs Linux has killed for lack of memory, and the file that says so.

    The worker is in the app's control group; its counter leaves other programs out. The
    one of the whole system is for systems that do not count by group."""
    if sys.platform != "linux":
        return None
    files = []
    try:
        for line in (_PROC / "self/cgroup").read_text("utf-8").splitlines():
            if line.startswith("0::/"):
                files.append(_CGROUPS / line[4:] / "memory.events")
    except (OSError, ValueError):
        pass
    for path in (*files, _PROC / "vmstat"):
        try:
            for line in path.read_text("utf-8").splitlines():
                name, _space, count = line.partition(" ")
                if name == "oom_kill":
                    return str(path), int(count)
        except (OSError, ValueError):
            continue
    return None


def _memory_short() -> bool:
    if sys.platform == "darwin" and _mac_pressure() >= 2:
        return True
    from .hardware import available_ram_mb, system_ram_gb

    free = available_ram_mb()
    return free is not None and free < min(_LOW_MEMORY_MB, system_ram_gb() * 1024 / 16)


def _mac_pressure() -> int:
    """macOS' own verdict: 1 normal, 2 warning, 4 critical; 0 when it gives none."""
    import ctypes

    try:
        level = ctypes.c_int(0)
        size = ctypes.c_size_t(ctypes.sizeof(level))
        name = b"kern.memorystatus_vm_pressure_level"
        if ctypes.CDLL(None).sysctlbyname(name, ctypes.byref(level), ctypes.byref(size), None, 0) == 0:
            return level.value
    except (AttributeError, OSError):
        pass
    return 0

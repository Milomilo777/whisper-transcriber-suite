"""A bounded, local breadcrumb for exits that cannot report over stdio."""
from __future__ import annotations

import faulthandler
import json
import os
import sys
import threading
from pathlib import Path

EXIT_FILE_ENV = "WHISPER_WORKER_EXIT_FILE"
_KEYS = ("last_stage", "observed_code", "exception_family", "run_id")
_MAX_BYTES = 512
_WRITE_LOCK = threading.Lock()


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
        if key != "run_id" and result.get(key) in (None, "none", "other"):
            result[key] = value
    if breadcrumb and result.get("observed_code") in (None, "none"):
        result["observed_code"] = "worker_exit_without_report"
    if result != stderr:
        result.pop("fingerprint", None)
    return result

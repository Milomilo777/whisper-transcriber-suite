"""Disposable process boundary for UI hardware checks and engine readiness."""
from __future__ import annotations

import argparse
from concurrent.futures import Future
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Any, Callable

from .paths import PROFILE_ENV

_PROBE_LOCK = threading.Lock()
_ENGINE_PROBE_LOCK = threading.Lock()
_PENDING_LOCK = threading.Lock()
_PENDING: dict[str, Future[dict[str, Any]]] = {}
_UNREAPED_PROCESS: subprocess.Popen[Any] | None = None
_UNREAPED_ENGINE_PROCESS: subprocess.Popen[Any] | None = None
PROBE_TIMEOUT_S = 25.0
MAX_RESULT_BYTES = 2 * 1024 * 1024
# Engine checks only need loader, profile and model-cache settings. Arbitrary
# inherited variables can carry credentials unrelated to this operation.
_ENGINE_ENV = frozenset({
    "PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", PROFILE_ENV,
    "HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "TORCH_HOME",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "PYTHONNOUSERSITE",
    "_PYI_ARCHIVE_FILE", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL",
    "_PYI_SPLASH_IPC", "_PYI_LINUX_PROCESS_NAME",
})


def _command(operation: str, result: Path) -> list[str]:
    args = [operation, str(result)]
    if getattr(sys, "frozen", False):
        return [sys.executable, "--hardware-probe-worker", *args]
    # Embedded Python ignores PYTHONPATH. Pass the trusted source root as an
    # argument to constant code, rather than interpolating it into Python code.
    root = str(Path(__file__).resolve().parents[1])
    bootstrap = ("import sys;sys.path.insert(0,sys.argv.pop(1));"
                 "from core.hardware_probe import worker_main;worker_main()")
    from ._proc import python_command

    return [*python_command(), "-u", "-c", bootstrap, root, *args]


def _run_command(
    command: list[str], result: Path, timeout: float, *, engine: bool = False,
) -> dict[str, Any]:
    """Bound a native/GIL stall by terminating and reaping our own interpreter."""
    from . import _proc
    options = _proc.new_session_kwargs()
    if sys.platform == "win32":
        options["creationflags"] = options.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    if engine:
        options["env"] = {key: value for key, value in os.environ.items() if key in _ENGINE_ENV}
    global _UNREAPED_PROCESS, _UNREAPED_ENGINE_PROCESS
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **options)
    try:
        try:
            code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _proc.kill_process_tree(child, force=True, timeout=1.0)
            child.wait(timeout=2.0)
            raise
    finally:
        # Popen.__exit__ would wait without a deadline after a failed kill.
        # Retain the exact handle and refuse another probe until it exits.
        if child.poll() is None:
            if engine:
                _UNREAPED_ENGINE_PROCESS = child
            else:
                _UNREAPED_PROCESS = child
    if code:
        raise RuntimeError(f"Hardware probe process failed (exit {code})")
    with result.open("rb") as stream:
        data = stream.read(MAX_RESULT_BYTES + 1)
    if len(data) > MAX_RESULT_BYTES:
        raise ValueError("Hardware probe result is too large")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Invalid hardware probe result")
    if value.get("error"):
        raise RuntimeError(str(value["error"]))
    return value


_FOLDER_PREFIX = "wts-hardware-probe-"
_LEFTOVER_AGE_S = 3600.0  # far above every probe's own time limit


def _sweep_leftovers() -> None:
    """Remove the folder of a probe that was still running when the app closed."""
    import shutil
    import time

    try:
        with os.scandir(tempfile.gettempdir()) as entries:
            old = [entry.path for entry in entries
                   if entry.name.startswith(_FOLDER_PREFIX) and entry.is_dir(follow_symlinks=False)
                   and time.time() - entry.stat(follow_symlinks=False).st_mtime > _LEFTOVER_AGE_S]
    except OSError:
        return
    for path in old:
        shutil.rmtree(path, ignore_errors=True)


def query(
    operation: str, *, timeout: float = PROBE_TIMEOUT_S, request: dict[str, Any] | None = None,
    current: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    if operation not in ("cuda", "snapshot", "diagnostics", "engine", "device"):
        raise ValueError("Unknown hardware probe operation")
    if operation in ("engine", "device") or request is not None or current is not None:
        return _run_probe(operation, timeout, request, current)

    # A snapshot also answers CUDA checks. Share only overlapping requests
    # so a later recheck always sees changes to the hardware or drivers.
    with _PENDING_LOCK:
        pending = _PENDING.get(operation)
        if pending is None and operation == "cuda":
            pending = _PENDING.get("snapshot")
        leader = pending is None
        if pending is None:
            pending = _PENDING[operation] = Future()
    if not leader:
        answer = pending.result()
        return deepcopy({"cuda": answer["cuda"]} if operation == "cuda" else answer)
    try:
        result = _run_probe(operation, timeout, request, current)
        pending.set_result(deepcopy(result))
        return result
    except BaseException as error:
        pending.set_exception(error)
        raise
    finally:
        with _PENDING_LOCK:
            del _PENDING[operation]


def _run_probe(
    operation: str, timeout: float, request: dict[str, Any] | None, current: Callable[[], bool] | None,
) -> dict[str, Any]:
    engine = operation == "engine"
    lock = _ENGINE_PROBE_LOCK if engine else _PROBE_LOCK
    # UI callers run on background threads. Queue unrelated checks instead
    # of treating contention as a failed probe or a CPU-only machine.
    global _UNREAPED_ENGINE_PROCESS, _UNREAPED_PROCESS
    with lock:
        if current is not None and not current():
            raise RuntimeError("The engine selection changed")
        previous = _UNREAPED_ENGINE_PROCESS if engine else _UNREAPED_PROCESS
        if previous is not None and previous.poll() is None:
            raise RuntimeError("The previous hardware probe is still finishing")
        if engine:
            _UNREAPED_ENGINE_PROCESS = None
        else:
            _UNREAPED_PROCESS = None
        _sweep_leftovers()
        with tempfile.TemporaryDirectory(prefix=_FOLDER_PREFIX) as directory:
            result = Path(directory) / "result.json"
            if request is not None:
                result.with_name("request.json").write_text(json.dumps(request), encoding="utf-8")
            return _run_command(_command(operation, result), result, timeout, engine=engine)


NATIVE_COMPONENT_MODULES = (
    "numpy.core._multiarray_umath", "ctranslate2._ext",
    "av._core", "onnxruntime.capi.onnxruntime_pybind11_state", "PIL._imaging",
    "bidi.bidi", "google._upb._message", "sherpa_onnx.lib._sherpa_onnx", "hf_xet.hf_xet",
)


def _native_component_report() -> dict[str, Any]:
    import importlib
    for name in NATIVE_COMPONENT_MODULES:
        try:
            importlib.import_module(name)
        except Exception as error:
            raise RuntimeError("Required native component failed: " + name) from error
    return {"native_components": list(NATIVE_COMPONENT_MODULES)}


DECODE_ERROR = 73  # Handled failure, distinct from a native process crash.


class NativeDecodeError(RuntimeError):
    """The graphics engine itself rejected model loading or decoding."""


def worker_main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("cuda", "snapshot", "diagnostics", "native-components", "engine", "device", "cpp-load", "cpp-decode"))
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.operation == "cpp-decode":
        try:
            from .backends.vulkan_runner import worker
            worker(args.result)
        except NativeDecodeError:
            raise SystemExit(1) from None
        except Exception:
            raise SystemExit(DECODE_ERROR) from None
        return
    if args.operation == "cpp-load":
        # Here the argument is the input model, never a result file.
        from . import optional_deps, worker_exit
        from .backends.whisper_cpp import _open_model

        worker_exit.enable_native_trace()
        try:
            optional_deps.activate()
            from pywhispercpp.model import Model  # type: ignore[import-not-found]
            _open_model(Model, args.result)
        except Exception:
            raise SystemExit(1) from None
        return
    from dataclasses import asdict
    from ._gc_import_guard import gc_disabled_import

    try:
        with gc_disabled_import():
            if args.operation == "native-components":
                value: dict[str, Any] = _native_component_report()
            elif args.operation == "device":
                from .hardware import detect_device_for

                request = json.loads(args.result.with_name("request.json").read_text(encoding="utf-8"))
                device, _compute = detect_device_for(request)
                value = {"device": device}
            elif args.operation == "engine":
                from . import optional_deps
                from .backends.availability import engine_status, google_cloud_runtime_status

                optional_deps.activate()
                request = json.loads(args.result.with_name("request.json").read_text(encoding="utf-8"))
                if request["engine"] == "google_cloud_stt":
                    status = google_cloud_runtime_status(request["google_cloud_credentials_present"])
                else:
                    status = engine_status(request["engine"], request["config"], deep=True)
                value = asdict(status)
            else:
                from . import hardware as hw

                if args.operation == "diagnostics":
                    value = {"report": hw.diagnostics_report()}
                else:
                    status = hw.cuda_status()
                    value = {"cuda": asdict(status)}
                    if args.operation == "snapshot":
                        value["tiers"] = [asdict(tier) for tier in hw.probe_tiers(status)]
    except Exception as error:
        # Windowed PyInstaller reports an unhandled Python exception in a
        # dialog. Keep expected probe failures in the file protocol instead.
        value = {"error": str(error), "error_type": type(error).__name__}
    # A windowed frozen interpreter may have no stdout; use an owned file.
    pending = args.result.with_suffix(".pending")
    with pending.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    pending.replace(args.result)


if __name__ == "__main__":
    worker_main()

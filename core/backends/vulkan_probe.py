"""Opt-in, local whisper.cpp speed check and pre-publication CPU recovery."""
from __future__ import annotations

from contextlib import suppress
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable

from .. import distribution, hardware_probe, verified_download as downloads
from ..config import _write_text_atomic, user_cache_dir

ARCHIVE_HASH = "d2fcb589269d1a70ae164f1402adba977aad3504579dfb50fe993674527be11e"
ARCHIVE_SIZE = 38_798_245
_URL = ("https://api.nuget.org/v3-flatcontainer/whisper.net.runtime.vulkan/1.9.6/"
        "whisper.net.runtime.vulkan.1.9.6.nupkg")
_pending = ""
_TIMEOUT = 180


class _GraphicsFailure(RuntimeError):
    """A crashed decoder or a missing or changed graphics device."""


def supported() -> bool:
    return (sys.platform in ("win32", "linux") and sys.maxsize > 2**32
            and platform.machine().lower() in ("amd64", "x86_64") and not distribution.is_store_build())


def archive() -> Path:
    return user_cache_dir() / "whisper_cpp" / "vulkan-1.9.6.nupkg"


def _state() -> Path:
    return archive().with_suffix(".json")


def _read() -> tuple[str, int]:
    try:
        data = json.loads(_state().read_text("utf-8"))
        device, failures = data["device"], data["failures"]
        if isinstance(device, str) and type(failures) is int and 0 <= failures < 2:
            return device, failures
    except (KeyError, TypeError, OSError, ValueError):
        pass
    return "", 0


def _save(device: str, failures: int) -> None:
    _write_text_atomic(_state(), json.dumps(dict(device=device, failures=failures)))


def _lock():
    return downloads.exclusive_lock(_state().with_suffix(".guard"), "Graphics busy", strict=True)


def enabled() -> bool:
    return supported() and bool(_read()[0])


def enable() -> None:
    global _pending
    if not supported() or not _pending:
        raise RuntimeError("Run the graphics test first")
    _state().parent.mkdir(parents=True, exist_ok=True)
    with _lock():
        _save(_pending, 0)
        _pending = ""


def disable() -> None:
    global _pending
    _pending = ""
    if _state().exists():
        with _lock():
            _save("", 0)


def _device(log: bytes) -> str:
    name = re.search(rb"(?m)^ggml_vulkan: 0 = ([^\r\n|]+) \|", log)
    if name and b"whisper_backend_init_gpu: using Vulkan0 backend" in log:
        device = name[1].decode("utf-8", "replace")
        if re.search("AMD|Radeon|Intel|NVIDIA", device, re.I) and not re.search(
                "llvmpipe|lavapipe|swiftshader|software", device, re.I):
            return device
    raise _GraphicsFailure("No hardware Vulkan decode")


def _run(path: Path, audio: Any, language: str, prompt: str,
         stop: Callable[[], bool], gpu: bool = True) -> tuple[str, list[Any], str, float]:
    if not supported() or stop():
        raise RuntimeError("Graphics test unavailable")
    # Anonymous, delete-on-close PCM. The helper cannot reopen a changed source
    # or write an export. The original samples stay with the CPU backend.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp, tempfile.TemporaryFile() as stream:
        folder = Path(temp)
        stream.write(json.dumps([str(path.absolute()), language, prompt, gpu]).encode() + b"\n")
        pcm = memoryview(audio).cast("B")
        for offset in range(0, len(pcm), 1 << 20):
            if stop():
                raise TimeoutError("Decode interrupted")
            stream.write(pcm[offset:offset + (1 << 20)])
        stream.seek(0)
        command = hardware_probe._command("cpp-decode", folder)
        # Stay in the worker process group on POSIX for force-stop.
        child: subprocess.Popen[bytes] = subprocess.Popen(
            command, stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=False,
            env={k: v for k, v in os.environ.items() if k in hardware_probe._ENGINE_ENV},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            last = folder.stat().st_mtime_ns
            deadline = time.monotonic() + (_TIMEOUT if gpu else 600)
            while True:
                if stop() or time.monotonic() > deadline:
                    raise TimeoutError("Decode interrupted")
                try:
                    output, log = child.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    current = folder.stat().st_mtime_ns
                    if current != last:
                        last, deadline = current, time.monotonic() + _TIMEOUT
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)
        if child.returncode == hardware_probe.DECODE_ERROR:
            raise ValueError("Invalid graphics decode")
        if child.returncode:
            raise _GraphicsFailure("Isolated decoder stopped")
        if gpu:
            rows, detected = json.loads(output)
            return _device(log), rows, detected, 0.0
        rows, detected, elapsed = json.loads(output)
        return "CPU", rows, detected, elapsed


def _validate(rows: list[Any], ticks: int, *, benchmark: bool = False) -> list[Any]:
    last = 0
    if not isinstance(rows, list) or (benchmark and not rows):
        raise ValueError("Invalid graphics decode")
    result = []
    for start, end, text in rows:
        if not benchmark and isinstance(text, str) and not text.strip():
            continue
        if (type(start) is not int or type(end) is not int or not last <= start <= end
                or not isinstance(text, str)):
            raise ValueError("Invalid graphics decode")
        if benchmark:
            # Keep the known speech clip strict, including its original timing tolerance.
            if end > ticks + 10 or not text.strip():
                raise ValueError("Invalid graphics decode")
        elif start > ticks:
            raise ValueError("Invalid graphics decode")
        else:
            end = min(end, ticks)
        result.append((start, end, text))
        last = start
    return result


def _agrees(rows: list[Any], reference: list[Any]) -> bool:
    """The same words and length. Rounding differs between chips, so a comma or a line break may too."""
    ours, theirs = (re.findall(r"\w+", " ".join(row[2] for row in side).casefold()) for side in (rows, reference))
    return (bool(theirs) and SequenceMatcher(None, ours, theirs, False).ratio() >= .95
            and abs(rows[-1][1] - reference[-1][1]) <= 100)


def benchmark(hub_folder: str, cancel: threading.Event, status: Callable[[str], None]) -> float:
    from . import whisper_cpp as cpp
    from ..sample_clip import bundled_clip_path

    global _pending
    _pending = ""
    clip = bundled_clip_path()
    if not supported() or not clip or not cpp.is_available():
        raise RuntimeError("whisper.cpp unavailable")
    path = cpp.model_path_for_load(hub_folder)
    status("model")
    if path.exists() and not downloads.is_verified(
            path, cpp.DEFAULT_MODEL_SIZE_BYTES, cpp.DEFAULT_MODEL_SHA256,
            check_cancel=lambda: downloads.raise_if_cancelled(cancel, "checking model")):
        raise RuntimeError("Existing model could not be verified")
    if not path.exists():
        downloads.download_verified(cpp.DEFAULT_MODEL_URL, path, size=cpp.DEFAULT_MODEL_SIZE_BYTES,
                                    sha256=cpp.DEFAULT_MODEL_SHA256, what="downloading whisper.cpp", cancel_event=cancel)
    status("runtime")
    downloads.download_verified(_URL, archive(), size=ARCHIVE_SIZE, sha256=ARCHIVE_HASH,
                                what="downloading graphics support", cancel_event=cancel)
    status("test")
    audio = cpp._decode_audio(clip)

    def measure(gpu: bool) -> tuple[float, str, list[Any]]:
        start = time.monotonic()
        device, rows, _, cpu_seconds = _run(path, audio, "en", "", cancel.is_set, gpu)
        wall = time.monotonic() - start
        elapsed = wall if gpu else cpu_seconds
        return elapsed, device, _validate(rows, len(audio) // 160, benchmark=True)

    # First use compiles shaders. Time two further independent processes,
    # including model loading, against the already loaded CPU model.
    _, device, _ = measure(True)
    baseline, _, reference = measure(False)
    times = []
    for _ in range(2):
        elapsed, actual, rows = measure(True)
        if actual != device or not _agrees(rows, reference):
            raise RuntimeError("Graphics check disagreed with processor")
        times.append(elapsed)
    downloads.raise_if_cancelled(cancel, "testing graphics")
    ratio = baseline / max(times)
    if ratio >= 1.15:
        _pending = device
    return ratio


def attempt(path: Path, audio: Any, language: str, prompt: str, stop: Callable[[], bool],
            log: Callable[[str], None] | None) -> tuple[list[Any], str] | None:
    if not enabled() or stop():
        return None
    if len(audio) > 2**31 - 1:
        raise ValueError("Recording too long for whisper.cpp")
    # Serialize GPU use, not preferences. Another job can keep using CPU
    # and switching off during a decode always affects the next file.
    reserved = False
    try:
        with downloads.exclusive_lock(_state().with_suffix(".running"), "Graphics busy", strict=True):
            with _lock():
                device, prior = _read()
                if not device:
                    return None
                # Reserve before launch. A dead worker cannot loop on restart.
                _save(device, prior + 1)
                reserved = True
            restore = None
            try:
                actual, rows, detected, _ = _run(path, audio, language, prompt, stop)
                if device != actual:
                    raise _GraphicsFailure("Graphics device or language unavailable")
                if not isinstance(detected, str) or not detected:
                    raise ValueError("Graphics device or language unavailable")
                rows = _validate(rows, len(audio) // 160)
                result = [SimpleNamespace(t0=a, t1=b, text=t) for a, b, t in rows]
                restore = 0 if result else prior
            except (_GraphicsFailure, TimeoutError):
                raise
            except Exception:
                # Bad data and local setup errors say nothing about device health.
                restore = prior
                raise
            finally:
                if restore is None and stop():
                    restore = prior
                if restore is not None:
                    # Never discard a finished decode or undo a newer preference.
                    with suppress(OSError, downloads.DownloadError, ValueError), _lock():
                        state = json.loads(_state().read_text("utf-8"))
                        if state == dict(device=device, failures=prior + 1):
                            _save(device, restore)
            return result, detected
    except Exception:
        if reserved and not stop() and log:
            log("WARN: Using CPU after graphics failed.")
        return None

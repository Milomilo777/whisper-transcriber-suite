"""``whisper.cpp`` backend via pywhispercpp.

Quantised ggml models (e.g. ``ggml-large-v3-q5_0.bin`` ≈ 1.1 GB) are
much smaller than the faster-whisper download (~3 GB) and run on weak
CPUs that struggle with the float16 path. The trade-off is slightly
worse accuracy on edge cases.

The model is downloaded on demand into the selected hub's whisper_cpp
directory. Existing models in the original profile cache remain usable.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import logging
import math
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Callable, Iterator

from .. import offline
from ..keep_awake import keep_awake
from ..native_path import native_path
from .._gc_import_guard import gc_disabled_import
from .._errors import load_error_text
from .._liveness_tick import liveness_tick
from ..config import load_config, user_cache_dir
from .base import Backend, LanguageInfo

logger = logging.getLogger(__name__)


DEFAULT_MODEL_NAME = "ggml-large-v3-q5_0.bin"
DEFAULT_MODEL_URL = (
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/"
    f"{DEFAULT_MODEL_NAME}"
)
DEFAULT_MODEL_SIZE_BYTES = 1_081_140_203
DEFAULT_MODEL_SHA256 = "d75795ecff3f83b5faa89d1900604ad8c780abd5739fae406de19f23ecd98ad1"


def model_dir(hub_folder: str | None = None) -> Path:
    if hub_folder is None:
        hub_folder = str(load_config(fetch_online=False).get("hub_folder") or "")
    root = Path(hub_folder) if hub_folder else user_cache_dir()
    return root / "whisper_cpp"


def default_model_path() -> Path:
    return model_dir() / DEFAULT_MODEL_NAME


def default_model_present(path: Path | None = None) -> bool:
    """Use the pinned size for the bundled choice, including manual copies."""
    if path is None:
        path = model_path_for_load()
    try:
        return path.is_file() and path.stat().st_size == DEFAULT_MODEL_SIZE_BYTES
    except OSError:
        return False


def model_path_for_load(hub_folder: str | None = None) -> Path:
    selected = default_model_path() if hub_folder is None else model_dir(hub_folder) / DEFAULT_MODEL_NAME
    legacy = user_cache_dir() / "whisper_cpp" / DEFAULT_MODEL_NAME
    return legacy if not selected.exists() and legacy.is_file() else selected


def is_available() -> bool:
    """True iff pywhispercpp imports cleanly. Doesn't check the model file.

    pywhispercpp wraps native ggml bindings, a heavy C-extension package --
    see core/_gc_import_guard.py for why the import runs under a shared,
    process-wide GC-disable guard. Not cached -- an on-demand install must
    still be picked up by the next call.
    """
    with gc_disabled_import():
        try:
            import pywhispercpp  # type: ignore[import-not-found] # noqa: F401
        except Exception:  # noqa: BLE001 — a wrong-arch / missing native DLL
            # raises OSError/RuntimeError at import, not ImportError; a probe
            # must degrade to "unavailable", never crash.
            return False
        else:
            return True


PROCESSOR_ERROR = "whisper.cpp cannot run on this processor. Use Faster-Whisper."


def _processor_cache() -> Path | None:
    try:
        version = importlib.metadata.version("pywhispercpp")
        cpu = platform.processor()
        if not cpu:
            return None
        key = hashlib.sha256(f"{version}:{cpu}".encode()).hexdigest()
        return user_cache_dir() / "whisper_cpp" / f"processor-{key}"
    except (OSError, importlib.metadata.PackageNotFoundError):
        return None


def processor_blocked() -> bool:
    marker = _processor_cache()
    return marker is not None and marker.is_file()


def _check_processor(path: Path) -> bool:
    """Import alone succeeds even when ggml initialization traps on this CPU."""
    from .. import _proc, hardware_probe

    marker = _processor_cache()
    if marker is not None and marker.is_file():
        return False
    works = marker.with_name(marker.name + "-ok") if marker is not None else None
    if works is not None and works.is_file():
        return True  # one extra load per library version and processor
    try:
        result = subprocess.run(
            hardware_probe._command("cpp-load", path.absolute()), timeout=120,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            **_proc.new_session_kwargs(),
        )
    except subprocess.TimeoutExpired:
        return True  # A trap ends the helper at once. A slow disk proves nothing.
    code = result.returncode
    if code in (-4, 132, 0xC000001D, -1073741795) or (
        code == 3 and b"Windows fatal exception: code 0xc000001d" in result.stderr.splitlines()
    ):
        if marker is not None:
            with suppress(OSError):
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch(exist_ok=False)
        return False
    if code:
        raise RuntimeError(f"Hardware probe process failed (exit {code})")
    if works is not None:
        with suppress(OSError):
            works.parent.mkdir(parents=True, exist_ok=True)
            works.touch()
    return True


def availability_reason() -> str:
    if is_available():
        return ""
    return "pywhispercpp Python package not installed"


def download_default_model(
    *,
    log: Callable[[str], None] | None = None,
    url: str = DEFAULT_MODEL_URL,
    dest: Path | None = None,
    chunk_size: int = 1 << 20,
) -> str:
    """Download through a private staged file, then atomically publish the model.

    A complete pre-existing model is retained. Each attempt owns its staging
    file, so a different window's failure cannot truncate or remove this one.
    """
    dest = dest if dest is not None else default_model_path()
    if dest.is_dir():
        raise IsADirectoryError(f"whisper.cpp model destination is a directory: {dest}")
    from ..storage import ensure_directory
    ensure_directory(dest.parent)

    def already_present(path: Path) -> bool:
        if url == DEFAULT_MODEL_URL:
            if not path.is_file() or path.stat().st_size != DEFAULT_MODEL_SIZE_BYTES:
                return False
            digest = hashlib.sha256()
            checked = 0
            last_pct = -5
            with path.open("rb") as existing:
                while chunk := existing.read(chunk_size):
                    digest.update(chunk)
                    checked += len(chunk)
                    pct = checked * 100 // DEFAULT_MODEL_SIZE_BYTES
                    if log and (pct >= last_pct + 5 or pct == 100):
                        log(f"  SHA-256: {pct}%")
                        last_pct = pct
            return digest.hexdigest() == DEFAULT_MODEL_SHA256
        return path.is_file() and path.stat().st_size > 100_000_000

    if already_present(dest):
        if log:
            log(f"whisper.cpp model already present at {dest}")
        return str(dest)
    from core.verified_download import adopt_verified_part

    if url == DEFAULT_MODEL_URL and adopt_verified_part(
            sorted(dest.parent.glob(".whisper-cpp-*.part")), dest,
            size=DEFAULT_MODEL_SIZE_BYTES, sha256=DEFAULT_MODEL_SHA256):
        if log:
            log(f"Done: {dest}")
        return str(dest)
    offline.require_online("downloading the whisper.cpp model")
    if log:
        log(f"Downloading {url} → {dest}")

    fd, staged = tempfile.mkstemp(prefix=".whisper-cpp-", suffix=".part", dir=dest.parent)
    digest = hashlib.sha256() if url == DEFAULT_MODEL_URL else None
    verified = False
    try:
        with os.fdopen(fd, "wb") as fp, keep_awake():
            # Bound each blocking socket operation as before. Closing either
            # context on failure precedes cleanup, including on Windows.
            with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 — known URL
                total = int(resp.getheader("Content-Length") or 0)
                downloaded = 0
                last_pct = -1
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    if digest is not None and downloaded + len(chunk) > DEFAULT_MODEL_SIZE_BYTES:
                        raise RuntimeError("whisper.cpp model exceeds its pinned size; it was not installed.")
                    fp.write(chunk)
                    downloaded += len(chunk)
                    if digest is not None:
                        digest.update(chunk)
                    if total and log:
                        pct = int((downloaded / total) * 100)
                        if pct != last_pct and pct % 5 == 0:
                            log(f"  {pct}% ({downloaded // (1 << 20)} / "
                                f"{total // (1 << 20)} MB)")
                            last_pct = pct
            if not downloaded and not total:
                raise RuntimeError("whisper.cpp model download is empty. Check your connection and try again.")
            if total and downloaded != total:
                raise RuntimeError(
                    f"whisper.cpp model download truncated: got {downloaded} of "
                    f"{total} bytes. Check your connection and try again."
                )
            from core import _checkpoint

            _checkpoint._flush_to_disk(fp)
        # Same-directory replacement cannot fall back to a partial copy or
        # place a model inside a directory that appeared during download.
        from core.verified_download import exclusive_lock, replace_with_retry

        with exclusive_lock(dest.with_name(dest.name + ".lock"),
                            "The model is being published by another download. Try again shortly.",
                            strict=True):
            if already_present(dest):
                try:
                    os.unlink(staged)
                except OSError:
                    pass
                if log:
                    log(f"whisper.cpp model already present at {dest}")
                return str(dest)
            if digest is not None and (
                downloaded != DEFAULT_MODEL_SIZE_BYTES or digest.hexdigest() != DEFAULT_MODEL_SHA256
            ):
                raise RuntimeError("whisper.cpp model does not match its pinned size/checksum; it was not installed.")
            verified = digest is not None
            replace_with_retry(Path(staged), dest)
    except BaseException as e:
        if verified and isinstance(e, OSError):
            raise  # another program holds the file: the next try installs it
        try:
            os.unlink(staged)
        except OSError:
            pass
        raise
    if log:
        log(f"Done: {dest}")
    return str(dest)


def _decode_audio(path: str) -> Any:
    """Decode media to 16 kHz mono float32 samples with PyAV (bundled with faster-whisper)."""
    import numpy as np

    from ..speech_collect import decode_audio

    return np.asarray(decode_audio(path))


@contextmanager
def _load_check() -> Iterator[None]:
    """Raise when whisper.cpp could not load the model.

    pywhispercpp returns a model object then too, and transcribing with it ends the
    process. Only whisper.cpp's own log tells the two apart.
    """
    set_log = getattr(sys.modules.get("_pywhispercpp"), "whisper_log_set", None)
    if set_log is None:
        yield
        return
    lines: list[str] = []

    def listen(level: int, text: str) -> None:
        lines.append(text)
        with suppress(AttributeError, OSError, ValueError):  # nothing may be raised into whisper.cpp
            sys.stderr.write(text)  # as without a listener

    set_log(listen)
    try:
        yield
    finally:
        set_log(None)
    # A graphics card that cannot be used ("failed to initialize ... backend") is no failure: the CPU runs.
    problem = next((line for line in lines if "failed" in line and "failed to initialize" not in line), None)
    if problem and not any("compute buffer (decode)" in line for line in lines):
        raise RuntimeError(f"the model file is damaged or there is not enough memory ({problem.strip()})")


def _usable_path(path: Path) -> Path:
    return native_path(path, "whisper.cpp", lambda name: all(ch <= "\uffff" for ch in name))


def _open_model(model_class: Any, path: Path) -> Any:
    """Load *path*. whisper.cpp cannot open a folder with an emoji in its name
    and pywhispercpp does not notice: transcribing then ends the process."""
    usable = _usable_path(path)
    if usable == path:
        return model_class(str(path), print_progress=False)

    class ShortName(model_class):
        def _init_model(self) -> None:
            self.model_path = str(usable)  # the constructor resolved it back to the long name
            super()._init_model()

    return ShortName(str(path), print_progress=False)


# How long a line may stay on screen when its own end is unusable.
_REPAIRED_LINE_SECONDS = 1.0


def _clocks(seg: Any) -> tuple[float, float]:
    """Start and end of one native segment in seconds.

    pywhispercpp ships two segment shapes depending on version. The C-style binding exposes
    ``t0``/``t1`` in centiseconds (10 ms ticks); the Python wrapper exposes ``start``/``end``
    already in seconds. The attribute name unambiguously tells the unit.
    """
    if getattr(seg, "start", None) is not None:
        return float(seg.start), float(seg.end)
    return float(getattr(seg, "t0", 0) or 0) / 100.0, float(getattr(seg, "t1", 0) or 0) / 100.0


def _ordered(clocks: tuple[float, float], following: float | None, duration: float) -> tuple[float, float]:
    """*clocks*, with an end that lies before its start replaced; every other fault is left to the caller.

    whisper.cpp can round the end of a line to before its start. One such line used to fail the
    whole job, although its text is good.
    """
    start, end = clocks
    if not end < start:
        return clocks
    if duration > 0 and start >= duration:
        start = max(0.0, min(end, duration))  # only the other clock is inside the audio
    limits = [start + _REPAIRED_LINE_SECONDS]
    if following is not None and following > start:
        limits.append(following)
    if duration > start:
        limits.append(duration)
    return start, min(limits)


class WhisperCppBackend(Backend):
    """Wraps a ``pywhispercpp.Model`` instance."""

    name = "whisper_cpp"

    def __init__(self, model_path: Path | None = None) -> None:
        self._model_path = model_path
        self._model: Any = None
        self._ready = False
        self._error: str | None = None

    def is_ready(self) -> bool:
        return self._ready

    def get_error(self) -> str | None:
        return self._error

    def load(
        self,
        status_cb: Callable[[str], None] | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        self._ready = False
        self._error = None
        if not is_available():
            self._error = availability_reason()
            if status_cb:
                status_cb(f"whisper.cpp unavailable: {self._error}")
            return False

        model_path = self._model_path or model_path_for_load()
        if not default_model_present(model_path):
            self._error = (
                f"whisper.cpp model missing or incomplete at {model_path}. "
                "Use the Advanced dialog to download it."
            )
            if status_cb:
                status_cb(self._error)
            return False

        try:
            _usable_path(model_path)  # Keep the actionable folder error before spawning.
            if not _check_processor(model_path):
                self._error = PROCESSOR_ERROR
                if status_cb:
                    status_cb(self._error)
                return False
            from pywhispercpp.model import Model  # type: ignore[import-not-found]
        except (ImportError, OSError, RuntimeError, subprocess.SubprocessError) as e:
            self._error = load_error_text(e, f"whisper.cpp load failed: {e}")
            if status_cb:
                status_cb(self._error)
            return False

        if status_cb:
            status_cb("Loading whisper.cpp model...")
        try:
            # pywhispercpp resolves named models via download itself,
            # but we pass an absolute path so we control the cache.
            with _load_check():
                self._model = _open_model(Model, model_path)
        except Exception as e:  # noqa: BLE001
            self._model = None
            self._error = load_error_text(e, f"whisper.cpp load failed: {e}")
            if status_cb:
                status_cb(self._error)
            return False

        self._model_path = model_path
        self._ready = True
        if status_cb:
            status_cb("whisper.cpp model loaded")
        if progress_cb:
            progress_cb({
                "phase": "loaded", "status": "Model loaded",
                "percent": 100, "detail": "Ready (whisper.cpp)",
            })
        return True

    def unload(self) -> None:
        self._model = None
        self._ready = False

    def transcribe_to_segments(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        want_words: bool = False,
        vad_parameters: dict[str, Any] | None = None,
        initial_prompt: str | None = None,
        hotwords: str | None = None,
        batch_size: int = 16,
        progress_cb: Callable[[int], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        paused: Callable[[], bool] | None = None,
        duration: float = 0.0,
    ) -> tuple[list[dict[str, Any]], LanguageInfo]:
        if not self._ready or self._model is None:
            raise RuntimeError(self._error or "whisper_cpp backend not loaded")

        if not math.isfinite(duration):
            duration = 0.0

        if cancelled and cancelled():
            if log_cb:
                log_cb("Task cancelled")
            return [], LanguageInfo(language=language or "", probability=0.0)

        # Always passed: pywhispercpp starts with English ("" = detect) and keeps
        # every override on the loaded model for the following files.
        kwargs: dict[str, Any] = {"language": language or "", "initial_prompt": initial_prompt or ""}
        # Decode in-process via PyAV to a 16 kHz mono float32 NumPy array so
        # pywhispercpp never invokes system ``ffmpeg`` from PATH or rejects
        # non-16 kHz WAV files.
        #
        # pywhispercpp's `transcribe` accepts a path or numpy array. It
        # returns a list of Segment(start, end, text) — start/end are
        # in centiseconds in some versions, milliseconds in others.
        # We normalise via the .t0_to_seconds helper if present, and
        # fall back to dividing by 100 (centisecond default).
        #
        # Both decoding and inference are blocking calls that emit no events
        # while running. Wrap them in a liveness tick so the parent watchdog
        # sees a heartbeat at least every 10 s on slow CPUs.
        with liveness_tick(log_cb, "whisper.cpp transcribe"):
            audio = _decode_audio(audio_path)
            if cancelled and cancelled():
                del audio
                if log_cb:
                    log_cb("Task cancelled")
                return [], LanguageInfo(language=language or "", probability=0.0)
            accelerated = None
            if cancelled is not None and self._model_path is not None:  # file jobs only, never Live
                from .vulkan_probe import attempt

                accelerated = attempt(self._model_path, audio, language or "", initial_prompt or "", cancelled, log_cb)
            if cancelled and cancelled():
                return [], LanguageInfo(language=language or "", probability=0.0)
            segments = accelerated[0] if accelerated else self._model.transcribe(audio, **kwargs)
            del audio

        from ..segment_ops import remember_edge_spaces

        segments_data: list[dict[str, Any]] = []
        segments = list(segments)
        n = len(segments)
        for idx, seg in enumerate(segments):
            if cancelled and cancelled():
                if log_cb:
                    log_cb("Task cancelled")
                break
            while paused and paused() and not (cancelled and cancelled()):
                time.sleep(0.2)

            following = _clocks(segments[idx + 1])[0] if idx + 1 < n else None
            start_s, end_s = _ordered(_clocks(seg), following, duration)
            text = getattr(seg, "text", "") or ""

            if log_cb:
                log_cb(f"[{start_s:.2f} --> {end_s:.2f}] {text.strip()}")
            if progress_cb:
                if duration > 0:
                    pct = min(100, int((end_s / duration) * 100))
                elif n:
                    pct = min(100, int(((idx + 1) / max(n, 1)) * 100))
                else:
                    pct = 0
                progress_cb(pct)

            payload: dict[str, Any] = {
                "start": start_s,
                "end": end_s,
                "text": text.strip(),
            }
            remember_edge_spaces(payload, text)
            if want_words:
                # pywhispercpp doesn't expose word-level timestamps
                # in the public API; surface an empty list rather
                # than crashing downstream writers.
                payload["words"] = []
            segments_data.append(payload)

        # pywhispercpp exposes a detected language on the Model
        # instance after transcribe. Fall back to the forced language
        # when it isn't reported.
        detected = ""
        for attr in ("detected_language", "lang", "language"):
            v = getattr(self._model, attr, None)
            if isinstance(v, str) and v:
                detected = v
                break
        if accelerated:
            detected = accelerated[1]
        if not detected and language:
            detected = language
        return segments_data, LanguageInfo(language=detected, probability=1.0 if language and detected == language else 0.0)


_ = os  # keep "os" import alive for static checkers that warn on unused stdlib

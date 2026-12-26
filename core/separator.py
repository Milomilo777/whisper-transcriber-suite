"""Vocal separation pre-process: the built-in model, or Demucs where it is installed.

Loud music under the speech costs Whisper words and makes it invent
others. Feeding it only the voice helps there; clear speech can lose
words that way (measurements: ADR 0029).

Integration shape:

  * :func:`separate_vocals` takes an input audio path and returns a
    path to the separated vocals WAV. Demucs (htdemucs) does it when
    the package is installed; in every other install, and when Demucs
    fails, the small built-in model of :mod:`core.vocal_split` does.
    With the toggle off, or when nothing worked, it returns the input
    path unchanged.
  * Outputs go to ``user_cache_dir() / "demucs"`` so repeat
    transcriptions of the same source don't re-run separation.
  * Cache hit by file mtime + size + chosen model; cleared by the
    "Clear demucs cache" button in Advanced (future work).

Demucs is a heavy dependency (~150 MB model + torch ≥ 2.0), so no
ready-made build ships it.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from pathlib import Path
from typing import Callable

from . import offline, vocal_split
from ._gc_import_guard import gc_disabled_import
from ._liveness_tick import liveness_tick
from ._proc import python_command
from .config import user_cache_dir
from .optional_deps import _extras_file_lock
from .media_audio import check_job, job_cancelled, timeline_jumps, timeline_source
from .verified_download import file_sha256
from .storage import cache_root, ensure_directory
from .paths import audio_cache_key, audio_input_guard, bundled_binary, remove_idle_audio, retain_audio, truncated_wave

logger = logging.getLogger(__name__)


DEFAULT_MODEL = "htdemucs"
RENDER_REVISION = "speech-clock-1"

#: A vocals stem at or below this many bytes cannot be a usable render
#: (demucs wrote nothing, the disk filled up, ...).  Used both when
#: accepting a cache hit and before publishing a fresh stem.
_MIN_STEM_BYTES = 1024


class SeparatorUnavailable(RuntimeError):
    """Raised when the demucs package isn't installed."""


def is_available() -> bool:
    """demucs pulls in torch, a heavy C-extension package -- see
    core/_gc_import_guard.py for why the import runs under a shared,
    process-wide GC-disable guard.

    A missing package is the documented "not installed" case, but a
    *broken* install is not: torch can fail to load a DLL (``OSError``)
    or abort initialisation (``RuntimeError``) at import time.  Those
    must degrade to "unavailable" too, otherwise ``separate_vocals``
    raises instead of handing the caller the original audio.
    """
    try:
        with gc_disabled_import():
            import demucs  # type: ignore[import-not-found] # noqa: F401
    except Exception as e:  # noqa: BLE001
        logger.debug("demucs unavailable: %s", e)
        return False
    return True


# ---------------------------------------------------------------- cache key


def _cache_key(audio_path: str, model: str) -> str:
    return audio_cache_key(audio_path, f"{model}:{RENDER_REVISION}")


def cache_dir() -> Path:
    return cache_root(user_cache_dir()) / "demucs"


def _cached_vocals_path(audio_path: str, model: str, *, key: str | None = None) -> Path:
    if key is None:
        key = _cache_key(audio_path, model)
    return cache_dir() / f"{key or uuid.uuid4().hex}_vocals.wav"


# Default cap on the demucs vocals cache. Each stem is roughly the size
# of the source audio and the cache key includes the absolute path +
# mtime, so re-encoding / moving a file makes a NEW entry — without a cap
# the cache grows to gigabytes forever. Overridable via the
# ``demucs_cache_mb`` config key (0 disables eviction).
_DEFAULT_CACHE_BUDGET_MB = 2048

# A stem written / used this recently may be mid-read by another
# concurrent worker process (the app can run several transcription
# workers at once), so it is never evicted even when the budget is
# exceeded. Cache hits refresh mtime, making this a use-based grace.
_CACHE_IN_USE_GRACE_S = 300


def _cache_budget_mb() -> int:
    try:
        from .config import load_config
        return max(0, int(load_config().get("demucs_cache_mb", _DEFAULT_CACHE_BUDGET_MB)))
    except Exception:  # noqa: BLE001
        return _DEFAULT_CACHE_BUDGET_MB


def prune_cache(budget_mb: int | None = None, *, keep: str | None = None) -> int:
    """Evict oldest ``*_vocals.wav`` until the cache is under the byte budget.

    Returns the number of files removed. ``keep`` is a path that must
    never be evicted (the stem we just wrote). Stems written or used
    within the last ``_CACHE_IN_USE_GRACE_S`` seconds are kept too --
    another worker may be mid-read. A budget <= 0 disables eviction.
    Never raises — a sweep failure must not break separation.
    """
    budget = _cache_budget_mb() if budget_mb is None else max(0, budget_mb)
    if budget <= 0:
        return 0
    try:
        # Resolving the directory can itself fail (user_cache_dir() on a
        # read-only / unresolvable home — the exact trigger fixed at the
        # entry points), so it must sit inside the same guard as the glob
        # it feeds: the docstring promises this sweep never raises.
        d = cache_dir()
        files = [p for p in d.glob("*_vocals.wav") if p.is_file()]
    except Exception:  # noqa: BLE001
        return 0
    def _mtime_or_zero(p: Path) -> float:
        # A concurrent worker may delete a stem mid-sort; a single
        # vanishing file must not abort the whole sweep.
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
    try:
        files.sort(key=_mtime_or_zero, reverse=True)  # newest first
    except OSError:
        return 0
    budget_bytes = budget * 1024 * 1024
    keep_norm = os.path.normcase(os.path.abspath(keep)) if keep else None
    now = time.time()
    total = 0
    removed = 0
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        size = st.st_size
        is_keeper = bool(keep_norm) and os.path.normcase(os.path.abspath(str(p))) == keep_norm
        in_use = (now - st.st_mtime) < _CACHE_IN_USE_GRACE_S
        if total + size <= budget_bytes or is_keeper or in_use:
            total += size
            continue
        # Do not unlink a new publisher's checksum after evicting an old WAV.
        with _extras_file_lock(str(d), None, -1, None, strict=True) as locked:
            if not locked:
                break
            try:
                if p.stat().st_mtime_ns != st.st_mtime_ns or not remove_idle_audio(p):
                    continue
            except OSError:
                continue
            removed += 1
            try:
                p.with_suffix(".sha256").unlink(missing_ok=True)
            except OSError:
                pass
    return removed


def clear_cache() -> None:
    """Remove the entire demucs cache directory. Never raises."""
    try:
        # ignore_errors covers rmtree's own failures, not cache_dir()
        # raising before the call — an unresolvable user_cache_dir()
        # must not escape this contract either.
        shutil.rmtree(cache_dir(), ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- entry point


#: What the person reads; the reason follows.
_FAILED = "The voice could not be separated from the music"


def _notify(log: Callable[[str], None] | None, message: str) -> None:
    """Deliver ``message`` without letting a dead callback escape.

    ``separate_vocals`` promises never to raise so the caller still gets
    a transcript; a UI callback that dies (widget torn down, queue full)
    at either chokepoint -- the demucs-unavailable log before the
    fallback wrapper, or the wrapper's own fallback log -- would break
    that promise, so those two calls are guarded.  Every other log call
    sits inside the wrapper and is absorbed by this same guard.
    """
    if not log:
        return
    try:
        log(message)
    except Exception:  # noqa: BLE001
        logger.exception("separator log callback failed")


def separate_vocals(
    audio_path: str,
    *,
    model: str = DEFAULT_MODEL,
    enabled: bool = True,
    log: Callable[[str], None] | None = None,
) -> str:
    """Return path to a vocals-only WAV for the input.

    Behaviour matrix:
      * ``enabled=False``                       → return ``audio_path``
      * cache hit                               → return cached path
      * cache miss → separate                   → return separated path
      * separation failed                       → return ``audio_path``
        + log a one-line warning

    Never raises on runtime issues; falls back to the
    untouched input so the user still gets a transcript.
    """
    if not enabled:
        return audio_path
    try:
        if is_available():
            try:
                result = _separate_vocals_inner(audio_path, model=model, log=log)
                if result != audio_path:
                    retain_audio(result)
                    return result
            except Exception as error:  # noqa: BLE001
                if not job_cancelled.get()():
                    logger.warning("Demucs failed (%s)", type(error).__name__)
                    _notify(log, f"Note: Demucs failed ({error}). Using the built-in model.")
        if job_cancelled.get()():
            return audio_path
        result = _separate_vocals_inner(audio_path, model=vocal_split.MODEL_NAME, log=log)
        if result != audio_path:
            retain_audio(result)
        return result
    except Exception as error:  # noqa: BLE001
        if not job_cancelled.get()():
            # Native diagnostics and subprocess exceptions can include the entire command.
            logger.warning("Vocal separation failed (%s)", type(error).__name__)
            _notify(log, f"WARN: {_FAILED} ({error}). Used the original recording.")
        return audio_path


def _verified(cached: Path, *, builtin: bool) -> bool:
    """A valid WAV header alone cannot identify a complete, unchanged render."""
    try:
        with cached.with_suffix(".sha256").open("rb") as stream:
            expected = stream.read(65)
        return (_cache_hit(cached, builtin=builtin) and len(expected) == 64
                and file_sha256(cached, check_cancel=check_job).encode("ascii") == expected)
    except OSError:
        return False


def _cache_hit(cached: Path, *, builtin: bool = False) -> bool:
    try:
        if cached.stat().st_size <= _MIN_STEM_BYTES or truncated_wave(cached):
            return False
        with wave.open(str(cached), "rb") as wav:
            channels, width, rate, frames = wav.getparams()[:4]
            if not frames or (builtin and (channels, width, rate) != (1, 2, 16000)):
                return False
            wav.setpos(frames - 1)
            return len(wav.readframes(1)) == channels * width
    except (OSError, EOFError, wave.Error, ValueError):
        return False


def _remove_stage(stage: Path) -> None:
    shutil.rmtree(stage, ignore_errors=True)
    # A Windows file handle can outlive its parent. If the marker was
    # removed but the WAV was busy, the next sweep must still find it.
    if stage.is_dir() and not stage.is_symlink():
        try:
            (stage / ".separation").touch()
        except OSError:
            pass


def _reap_stages(folder: Path) -> None:
    """Only our marked job directories, after the OS has released the writer's lease."""
    for stage in folder.glob("split_*"):
        if stage.is_symlink() or not (stage / ".separation").is_file():
            continue
        with _extras_file_lock(str(stage), None, -1, None, strict=True) as held:
            if not held:
                continue
        _remove_stage(stage)


def _separate_vocals_inner(
    audio_path: str,
    *,
    model: str,
    log: Callable[[str], None] | None,
) -> str:
    """Separate + cache. Raises on runtime failure; the caller falls back."""
    check_input = audio_input_guard(audio_path)
    builtin = model == vocal_split.MODEL_NAME
    # Only Demucs needs the aligned scratch copy. The built-in worker decodes the original.
    option = f"{model}-timeline" if not builtin and timeline_jumps(audio_path) else model
    folder = cache_dir()
    _reap_stages(folder)
    key = _cache_key(audio_path, option)
    cached = _cached_vocals_path(audio_path, option, key=key)
    if _verified(cached, builtin=builtin):
        if not key or key != _cache_key(audio_path, option):
            return audio_path
        check_input()
        # Count the hit as use: refresh mtime so LRU eviction and
        # the in-use grace period treat this stem as active.
        try:
            os.utime(cached, None)
        except OSError:
            pass
        if log:
            log("Using voices separated earlier")
        return str(cached)

    ensure_directory(folder)
    out_dir = Path(tempfile.mkdtemp(prefix="split_", dir=str(folder)))
    try:
        with _extras_file_lock(str(out_dir), None, 1, None, strict=True) as lease:
            if not lease:
                raise RuntimeError("could not reserve space to separate voices")
            (out_dir / ".separation").touch()
            if builtin:
                vocal_split.split(audio_path, out_dir / "vocals.wav", log=log)
            else:
                _run_demucs_cli(timeline_source(audio_path), out_dir, model=model, log=log)
            found = _find_vocals_in(out_dir)
            if found is None:
                raise RuntimeError("no audio file was created")
            if not _cache_hit(found, builtin=builtin):
                raise RuntimeError("the new audio file was damaged")
            checksum = found.with_suffix(".sha256")
            checksum.write_bytes(file_sha256(found, check_cancel=check_job).encode("ascii"))
            # Serialize only publication. Two cold renders may race, but neither may
            # replace a valid winner while another job is reading that inode.
            with _extras_file_lock(str(folder), vocal_split._JobEvent(), 30, None, strict=True) as locked:
                check_job()
                if not locked:
                    raise RuntimeError("the saved audio is in use")
                check_input()
                if key and key != _cache_key(audio_path, option):
                    raise RuntimeError("the recording changed")
                if key and _verified(cached, builtin=builtin):
                    return str(cached)
                check_job()
                cached = _publish(found, cached, builtin=builtin)
    finally:
        _remove_stage(out_dir)
    _notify(log, "Separated voices from music")
    prune_cache(keep=str(cached))
    return str(cached)


def _publish(found: Path, cached: Path, *, builtin: bool) -> Path:
    """Both paths live on the cache volume. Keep any partial copies inside the lease."""
    try:
        # POSIX replace ignores a paused reader's advisory lock.
        if cached.exists() and not remove_idle_audio(cached):
            cached = cached.with_name(f"{uuid.uuid4().hex}_orphan_vocals.wav")
        os.replace(str(found), str(cached))
    except OSError:
        if _verified(cached, builtin=builtin):
            return cached
        staging = found.with_suffix(".part")
        try:
            shutil.copyfile(str(found), str(staging))
            if not _cache_hit(staging, builtin=builtin):
                raise RuntimeError("the audio copy was damaged")
            check_job()
            os.replace(str(staging), str(cached))
        except OSError:
            if _verified(cached, builtin=builtin):
                return cached
            # A locked destination must not strand the result inside the temporary tree.
            survivor = cached.with_name(f"{uuid.uuid4().hex}_orphan_vocals.wav")
            try:
                check_job()
                shutil.copyfile(str(found), str(survivor))
                check_job()
                if not _cache_hit(survivor, builtin=builtin):
                    raise RuntimeError("the audio copy was damaged")
                return survivor
            except Exception:
                survivor.unlink(missing_ok=True)
                raise
    os.replace(str(found.with_suffix(".sha256")), str(cached.with_suffix(".sha256")))
    return cached


def _find_vocals_in(directory: Path) -> Path | None:
    for p in directory.rglob("vocals.wav"):
        return p
    return None


def _run_demucs_cli(
    audio_path: str,
    out_dir: Path,
    *,
    model: str,
    log: Callable[[str], None] | None = None,
) -> None:
    """Invoke demucs via its CLI entry point.

    The Python API also works but the CLI is simpler to call and
    is stable across demucs releases.
    """
    cmd = [
        # sys.executable, not bare "python": the frozen/embed build has no
        # "python" on PATH, so the bare name raised FileNotFoundError and
        # silently killed vocal separation.
        *python_command(), "-m", "demucs",
        "--two-stems", "vocals",
        "-n", model,
        "-o", str(out_dir),
        audio_path,
    ]
    if log:
        log("Running Demucs")
    kwargs: dict[str, object] = {
        "check": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": 600,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    # Work offline: Demucs fetches its weights itself on first use, so its
    # proxy settings point at a closed local port; weights on disk still load.
    from .storage import selected_root

    root = selected_root()
    env = offline.child_env(os.environ)
    if root is not None:
        env.setdefault("TORCH_HOME", str(root / "torch"))
    # Demucs reads every file through a bare "ffmpeg" and "ffprobe": give it the
    # app's own, which are not on PATH, before any other copy there.
    ffmpeg = bundled_binary("ffmpeg")
    if os.path.isabs(ffmpeg):
        env["PATH"] = os.pathsep.join(p for p in (os.path.dirname(ffmpeg), env.get("PATH")) if p)
    kwargs["env"] = env
    if offline.is_offline():
        if log:
            log("Offline mode is on: Demucs uses only weights already on this computer.")
    # The demucs CLI emits its own progress bar to stderr but we
    # capture stderr (PIPE) so the worker stdout sees nothing until
    # demucs exits. Wrap the blocking subprocess.run in a liveness
    # tick so the parent watchdog stays quiet on multi-minute
    # separations on slow CPUs.
    with liveness_tick(log, "Demucs separation"):
        subprocess.run(cmd, **kwargs)  # type: ignore[arg-type]

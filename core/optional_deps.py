"""On-demand optional dependencies.

Heavy optional features — stable-ts word-alignment refinement and the
openai-whisper backend — pull in PyTorch (~700 MB), so they are NOT
bundled in the slim distribution. They are pip-installed on first use
into a user-writable directory that is added to ``sys.path``, mirroring
the on-demand Whisper-model download. This keeps the base install small
(~800 MB instead of ~1.5 GB) while every feature stays available.

The extras dir lives under the user's cache (writable without admin), so
this works for both the Program-Files install and the Portable build.
"""
from __future__ import annotations

import contextlib
import importlib
import importlib.machinery
import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Generator, Literal

from . import _proc, distribution, offline, storage
from .keep_awake import keep_awake
from .config import user_cache_dir

logger = logging.getLogger(__name__)

# Hard cap on a single on-demand pip install. A stalled PyPI / proxy
# black-hole would otherwise leave the reader loop (and the modal that
# waits on it) blocked forever with no way to abort.
DEFAULT_INSTALL_TIMEOUT_S = 1800.0

# Serialises on-demand installs: two transcribes that both need the
# same feature can fire near-simultaneously, and two `pip install
# --target` runs into the same dir race and can leave a half-written
# package tree. The lock makes the second caller wait, then short-
# circuit on the now-present package.
_install_lock = threading.Lock()

# App exit. ``request_stop_installs`` makes every running ``install()`` (whichever window
# started it) stop pip like a Cancel, and ``wait_until_idle`` lets the caller wait until no
# install is left in ``install()``: the merge phase (``os.replace`` + ``.bak`` moves) cannot
# be interrupted and a process ended inside it could leave a ``.<name>.bak-<pid>`` and a
# missing package.
_stop_requested = threading.Event()
_activity = threading.Condition()
_active_installs = 0
_merging_installs = 0
_tls = threading.local()


def request_stop_installs() -> None:
    """Make every install, now and later in this process, stop like a Cancel."""
    _stop_requested.set()


def wait_until_idle(timeout: float) -> bool:
    """Wait up to *timeout* seconds until no ``install()`` is running; True when idle."""
    with _activity:
        return _activity.wait_for(lambda: _active_installs == 0, timeout=max(0.0, timeout))


def installs_merging() -> bool:
    """True while an install is merging its staged tree into the extras folder."""
    with _activity:
        return _merging_installs > 0


def _mark_merging() -> None:
    """The calling install has left pip and is now merging / cleaning up (not stoppable)."""
    global _merging_installs
    with _activity:
        if not getattr(_tls, "merging", False):
            _tls.merging = True
            _merging_installs += 1


def _cancel_requested(cancel_event: "threading.Event | None") -> bool:
    return _stop_requested.is_set() or (cancel_event is not None and cancel_event.is_set())

_TRANSFORMERS = "transformers>=5.18,<=5.20.2"

# feature key -> (import name to probe, [pip packages to install])
FEATURES: dict[str, tuple[str, list[str]]] = {
    "alignment": ("stable_whisper", ["stable-ts"]),      # pulls torch
    "whisper_backend": ("whisper", ["openai-whisper"]),  # pulls torch
    # REAL Google Cloud Speech-to-Text v2 backend. Pulls the google-cloud
    # client stack (grpc/protobuf/google-auth) — large enough to keep out
    # of the slim embed tree, so it installs on first use. The probe
    # import is the speech client package; google-cloud-storage is bundled
    # in the same install so the cheaper GCS batch mode works without a
    # second on-demand install.
    "google_cloud_stt": (
        "google.cloud.speech_v2",
        ["google-cloud-speech", "google-cloud-storage"],
    ),
    # Local NVIDIA Parakeet / FastConformer ASR backend via Hugging Face
    # transformers. Pulls torch + librosa (the ParakeetFeatureExtractor needs
    # librosa for its mel front-end). Hundreds of MB to GBs; like the other
    # torch-based features it is NOT bundled and installs on first use. The
    # probe import is the top-level transformers package.
    #
    # transformers is capped (not just floored) because its tokenizers
    # requirement must stay inside the tokenizers version pinned in
    # requirements.txt — that copy is bundled at BUILD time and always
    # shadows whatever this on-demand install puts in the pylibs dir (see
    # the requirements.txt comment above the tokenizers pin for why). An
    # unpinned "latest transformers" here would silently drift past that
    # bundled tokenizers' ceiling and break every fresh install. Verified
    # working pair as of 2026-10-20: transformers 5.20.2 + tokenizers
    # >=0.23.1,<0.24 + huggingface-hub >=1.31 (the Persian Nemotron model
    # needs transformers >= 5.18). Re-verify and bump all three together
    # before raising this. An older on-demand transformers (e.g. 5.15 with
    # the earlier tokenizers pin) is replaced: see outdated().
    "nvidia_asr": ("transformers", [_TRANSFORMERS, "torch", "librosa"]),
    # Clone Your Voice / Text to Voice (zero-shot voice cloning TTS).
    # OmniVoice (k2-fsa) pulls torch + its own weights (~2GB, downloaded
    # separately by the package itself on first model load, not by pip).
    # Apache-2.0 on both code and weights — chosen over other candidates
    # specifically for that clean license.
    "voice_clone": ("omnivoice", ["omnivoice", "torch", "soundfile", _TRANSFORMERS]),
    # NVIDIA cuBLAS for CUDA 12 -- the only CUDA runtime library CTranslate2
    # 4.6.3+ needs on top of the graphics driver (which does not ship it).
    # ~550 MB, so it is offered by the Hardware wizard's "Install GPU
    # support" button only when an NVIDIA GPU is present and this library is
    # the one thing missing (core.hardware.cuda_status). core.hardware finds
    # it under <extras>/nvidia/cublas/{bin,lib} and preloads it for
    # CTranslate2. 12.8+ is the first cuBLAS with native RTX 50-series
    # (Blackwell, sm_120) kernels (GitHub issue #7).
    "cuda_runtime": ("nvidia.cublas", ["nvidia-cublas-cu12>=12.8"]),
}


# Rough installed size of each feature's packages, in MB (torch alone is
# ~1 GB unpacked). Checked against free disk space before pip starts, so a
# full disk is reported up front instead of after a long download.
_FEATURE_SIZE_MB: dict[str, int] = {
    "alignment": 1500,
    "whisper_backend": 1500,
    "google_cloud_stt": 150,
    "nvidia_asr": 2000,
    "voice_clone": 2000,
    "cuda_runtime": 800,
}
# Kept free on top of what an install needs.
_FREE_SPACE_MARGIN_MB = 200


def _free_mb(path: str) -> float | None:
    try:
        return shutil.disk_usage(path).free / (1024 * 1024)
    except (OSError, ValueError):
        return None  # unreadable: the install itself still fails loudly


def _has_room(
    feature: str, folder: str, need_mb: float, log_cb: Callable[[str], None] | None,
) -> bool:
    """False (with a message) when ``folder``'s disk has less than
    ``need_mb`` plus a margin free."""
    free = _free_mb(folder)
    need = need_mb + _FREE_SPACE_MARGIN_MB
    if free is None or free >= need:
        return True
    if log_cb is not None:
        log_cb(
            f"Not enough free disk space to install {feature}: about "
            f"{need / 1024:.1f} GB is needed in {folder}, {free / 1024:.1f} GB "
            "is free. Free up space on that drive, then try again."
        )
    return False


def _tree_mb(path: str) -> float:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total / (1024 * 1024)


@contextlib.contextmanager
def _extras_file_lock(
    folder: str,
    cancel_event: "threading.Event | None",
    timeout: float,
    log_cb: Callable[[str], None] | None,
    strict: bool = False,
) -> Generator[str, None, None]:
    """Hold ``<folder>/.install.lock`` across processes.

    Yields ``"free"`` (locked at once, or no lock usable), ``"waited"``
    (another process held it first) or ``""`` when the wait was cancelled
    or timed out.

    ``_install_lock`` only serialises threads. The GUI (Hardware wizard)
    and the worker processes (Parakeet, voice cloning) all install into the
    same extras folder, and two merges of a shared package such as torch/
    could interleave. The OS drops the lock when its process dies, so a
    crashed install never leaves it held. In strict mode, an unusable lock
    returns ``""`` so package recovery and publication cannot race.
    """
    from .config import _lock_is_contended

    fh = None
    locked = False
    try:
        fh = open(os.path.join(folder, ".install.lock"), "a+b")
    except OSError as e:
        logger.warning("Could not open the extras install lock: %s", e)
    deadline = (time.monotonic() + timeout) if timeout else None
    told = False  # set once the lock was found held by another process
    while fh is not None:
        try:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            break
        except OSError as e:
            if not _lock_is_contended(e):
                logger.warning("Could not take the extras install lock: %s", e)
                break
        if not told and log_cb is not None:
            log_cb("Another Whisper window or worker is installing a package; waiting for it...")
        told = True
        cancelled = _cancel_requested(cancel_event)
        if cancelled or (deadline is not None and time.monotonic() > deadline):
            fh.close()
            if log_cb is not None:
                log_cb(
                    "Install cancelled while waiting for the other install."
                    if cancelled else
                    "Install stopped: the other install did not finish in time."
                )
            yield ""
            return
        time.sleep(0.25)
    if strict and not locked:
        if fh is not None:
            fh.close()
        if log_cb is not None:
            log_cb("Could not lock the package folder. Close the app and try again.")
        yield ""
        return
    try:
        yield "waited" if told else "free"
    finally:
        if fh is not None:
            if locked:
                try:
                    if sys.platform == "win32":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()


def _rm(path: str) -> None:
    """Best-effort remove a file or directory tree. Never raises."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.lexists(path):
            os.unlink(path)
    except OSError:
        pass


def _namespace_style(path: str, *, top_level: bool) -> Literal["implicit", "declared"] | None:
    """Identify folders that may hold contributions from multiple wheels."""
    if not os.path.isdir(path) or os.path.islink(path):
        return None
    init = os.path.join(path, "__init__.py")
    if not os.path.exists(init):
        return "implicit"
    try:
        if os.path.getsize(init) > 2048:
            return None
        with open(init, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    if not text.strip():
        # An empty __init__.py makes a folder shared only when it holds nothing
        # but sub-folders (nvidia/); one with modules is a real package.
        try:
            names = os.listdir(path)
        except OSError:
            return None
        if top_level and not any(
            name != "__init__.py" and os.path.isfile(os.path.join(path, name))
            for name in names
        ):
            return "implicit"
    if "extend_path" in text or "declare_namespace" in text:
        return "declared"
    return None


_DIST_INFO_RE = re.compile(r"^(?P<name>.+?)-(?P<version>[^-]+)\.dist-info$", re.I)


def _project_key(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _superseded_dist_infos(installed: list[str], folder: str) -> list[str]:
    """``<project>-<other version>.dist-info`` folders in ``folder`` that the just-merged
    ``installed`` entries replace. pip ``--target`` never removes them (another name), and
    ``importlib.metadata`` may then report the old version (``outdated`` would keep asking
    for an upgrade that already happened)."""
    new: dict[str, str] = {}
    for entry in installed:
        m = _DIST_INFO_RE.match(entry)
        if m:
            new[_project_key(m.group("name"))] = entry.lower()
    if not new:
        return []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    stale = []
    for entry in names:
        m = _DIST_INFO_RE.match(entry)
        if m and new.get(_project_key(m.group("name"))) not in (None, entry.lower()):
            stale.append(os.path.join(folder, entry))
    return stale


def _has_python_modules(folder: str, depth: int = 0) -> bool:
    """Look for importable content below a possible implicit namespace."""
    with os.scandir(folder) as entries:
        for entry in entries:
            name = entry.name
            if (name.split(".", 1)[0].isidentifier() and name.endswith((".py", ".pyc", ".pyd", ".so"))
                    and (name != "__init__.py" or depth) and entry.is_file(follow_symlinks=False)):
                return True
            if (depth < _SWEEP_MAX_DEPTH and name.isidentifier() and name != "__pycache__"
                    and entry.is_dir(follow_symlinks=False) and not _is_reparse_point(entry.path)
                    and _has_python_modules(entry.path, depth + 1)):
                return True
    return False


def _can_merge_namespace(src: str, dst: str, name: str, depth: int, *, nvidia: bool) -> bool:
    if (depth >= _SWEEP_MAX_DEPTH or not name.isidentifier()
            or _is_reparse_point(src) or _is_reparse_point(dst)):
        return False
    source = _namespace_style(src, top_level=(depth == 0))
    target = _namespace_style(dst, top_level=(depth == 0))
    if source is None or target is None:
        return False
    # NVIDIA wheels share native folders such as nvidia/cu13/bin and lib.
    return (nvidia or "declared" in (source, target)
            or _has_python_modules(src) or _has_python_modules(dst))


def _merge_units(staging: str, final: str, *, depth: int = 0,
                 nvidia: bool = False) -> list[tuple[str, str]]:
    """``(source, destination)`` pairs that move a staged tree into ``final``.

    A staged top-level entry replaces its destination as a whole (two versions
    of one package must not mix). A shared namespace folder
    present on both sides is merged child by child instead: replacing it whole
    deleted what an earlier install put there (installing ``cuda_runtime``
    after torch removed ``nvidia/cudnn``). Only recurse through import-shaped
    names and only as far as the recovery journal can describe.
    """
    units: list[tuple[str, str]] = []
    for name in sorted(os.listdir(staging)):
        src = os.path.join(staging, name)
        dst = os.path.join(final, name)
        native_namespace = nvidia or (depth == 0 and name == "nvidia")
        if _can_merge_namespace(src, dst, name, depth, nvidia=native_namespace):
            units.extend(_merge_units(src, dst, depth=depth + 1, nvidia=native_namespace))
        else:
            units.append((src, dst))
    return units


def extras_dir() -> str:
    """User-writable dir where on-demand packages are installed."""
    return str(storage.cache_root(user_cache_dir()) / "pylibs")


def _pip_environment() -> dict[str, str] | None:
    """Keep the unpacked wheels off the system disk as well as the installed files."""
    env = dict(os.environ)
    if sys.flags.ignore_environment and not getattr(sys, "frozen", False):
        # pip starts Python processes of its own, without this app's -E.
        for name in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(name, None)
    scratch = storage.temp_dir()
    if scratch is not None:
        env.update(TMPDIR=scratch, TMP=scratch, TEMP=scratch, PIP_NO_CACHE_DIR="1")
    return env if env != dict(os.environ) else None


# What a cut install leaves behind: ``.<name>.bak-<pid>`` (the live package moved aside),
# ``.<name>.merge-<pid>`` (the half-copied new one) and pip's ``pylibs-stage-*`` folder.
_LEFTOVER_RE = re.compile(r"^\.(?P<name>.+)\.(?P<kind>bak|merge|rollback-new)-(?P<pid>\d+)$")
_STAGE_PREFIX = "pylibs-stage-"
_ROLLBACK_RECORD = ".install-rollback.json"
#: Folders below the extras folder an install merges into (``google/cloud/speech``).
_SWEEP_MAX_DEPTH = 3


def _is_reparse_point(path: str) -> bool:
    """True for a symlink or a Windows junction / mount point: it leads out of the folder.

    ``os.path.islink`` is False for a junction (``mklink /J``), which a user may have used to
    move ``pylibs\nvidia`` to another drive; the sweep must never act through one.
    """
    try:
        if os.path.islink(path):
            return True
        junction = getattr(os.path, "isjunction", None)  # Python 3.12+
        if junction is not None and junction(path):
            return True
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)  # Windows only
        return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    """False only when no such process exists. Unknown (no psutil) counts as alive."""
    try:
        import psutil  # type: ignore[import-not-found] # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return True
    try:
        return bool(psutil.pid_exists(pid))
    except Exception:  # noqa: BLE001
        return True


def _merge_path(dest: str, kind: str, pid: int) -> str:
    return os.path.join(os.path.dirname(dest), f".{os.path.basename(dest)}.{kind}-{pid}")


def _entry_exists(path: str) -> bool:
    """An unreadable entry is not proof that its name is free."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def _rollback_dest(folder: str, name: str) -> str:
    parts = name.split("/")
    # A hidden resource may be a leaf in a package. Reserve root and
    # intermediate hidden names, as well as the sweep's scratch names.
    if len(parts) > _SWEEP_MAX_DEPTH + 1 or any(
        not part or any(c in part for c in "\\:\0")
        or part.rstrip(" .") != part for part in parts
    ) or any(part.startswith(".") for part in parts[:-1]) or (
        parts[-1].startswith(".") and (len(parts) == 1 or _LEFTOVER_RE.fullmatch(parts[-1].lower()))
    ):
        raise ValueError("Invalid package path in install recovery record")
    dest = folder
    for part in parts:
        dest = os.path.join(dest, part)
        if _entry_exists(dest) and _is_reparse_point(dest):
            raise ValueError(f"Package recovery would cross a link at {dest}")
    return dest


def _rollback_record_path(folder: str) -> str:
    record = os.path.join(folder, _ROLLBACK_RECORD)
    if sys.platform != "win32":
        return record
    # The journal and its scratch filename can be longer than paths that
    # already fit in the package folder when legacy MAX_PATH limits apply.
    record = os.path.abspath(record)
    if record.startswith("\\\\?\\"):
        return record
    if record.startswith("\\\\"):
        return "\\\\?\\UNC\\" + record[2:]
    return "\\\\?\\" + record


def _write_rollback_record(folder: str, entries: dict[str, bool], pid: int) -> None:
    """Publish the complete recovery plan before moving any live files."""
    record = _rollback_record_path(folder)
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=os.path.dirname(record),
                                         prefix=".install-rollback-", delete=False)
    try:
        with stream:
            json.dump({"pid": pid, "entries": entries}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, record)
    finally:
        _rm(stream.name)


def _recovery_message(message: str, log_cb: Callable[[str], None] | None) -> None:
    logger.warning("%s", message)
    if log_cb is not None:
        log_cb(message)


def _recover_install(
    folder: str, log_cb: Callable[[str], None] | None,
    *, published: set[str] | None = None,
) -> tuple[bool, int]:
    """Retry rollback under the install lock. Only this install can discard its new entries."""
    record = _rollback_record_path(folder)
    try:
        if not _entry_exists(record):
            return True, 0
        if _is_reparse_point(record):
            raise ValueError("The recovery record is a link")
        with open(record, encoding="utf-8") as stream:
            journal = json.load(stream)
        pid, entries = journal["pid"], journal["entries"]
        if type(pid) is not int or pid <= 0 or not isinstance(entries, dict) or any(
            type(had_original) is not bool for had_original in entries.values()
        ):
            raise ValueError("Invalid install recovery record")
    except (OSError, ValueError, TypeError, KeyError) as e:
        logger.warning("Could not read package recovery record %s: %s", record, e)
        _recovery_message(
            f"Could not recover extra packages. Close all app windows, move the folder "
            f"{folder} to a safe location outside the cache, then reopen the app and "
            "reinstall the extra packages. Keep the folder for recovery.", log_cb,
        )
        return False, 0

    # A dead install that displaced no package left only new ones of its own:
    # there is no backup to keep, so they go and the install can be repeated.
    try:
        abandoned = pid != os.getpid() and not any(
            _entry_exists(dest) and _entry_exists(_merge_path(dest, "bak", pid))
            for dest in (_rollback_dest(folder, name) for name in entries))
    except (OSError, ValueError):
        abandoned = False  # the loop below reports the bad entry
    restored = 0
    complete = True
    for name, had_original in entries.items():
        try:
            dest = _rollback_dest(folder, name)
            backup = _merge_path(dest, "bak", pid)
            backed_up = _entry_exists(backup)
            if backed_up and (not had_original or _is_reparse_point(backup)):
                raise ValueError(f"Unexpected package backup: {backup}")
            published_here = published is not None and dest in published
            if (published_here or abandoned) and (backed_up or not had_original):
                # A loaded extension can make rmtree stop after deleting some
                # modules. Move the whole published entry out of the import path first.
                if _entry_exists(dest):
                    scratch = _merge_path(dest, "rollback-new", pid)
                    if _entry_exists(scratch):
                        raise FileExistsError(scratch)
                    try:
                        os.replace(dest, scratch)
                    except OSError:
                        logger.debug("Could not move the new package at %s", dest, exc_info=True)
                    else:
                        _rm(scratch)
            dest_exists = _entry_exists(dest)
            if dest_exists and (backed_up or not had_original):
                complete = False
                _recovery_message(
                    f"Package recovery is paused. Close the app, then move {dest} to a safe "
                    "location outside the package folder and reopen the app. Keep all backups.", log_cb,
                )
            elif backed_up:
                os.rename(backup, dest)
                restored += 1
            elif had_original and not dest_exists:
                raise ValueError(f"Both the original and its backup are missing: {dest}")
        except (OSError, ValueError) as e:
            complete = False
            _recovery_message(f"Could not restore a package. Keep the backups, close and reopen "
                              f"the app, then try again. ({e})", log_cb)
    if complete:
        try:
            os.unlink(record)
        except OSError as e:
            _recovery_message(f"Could not finish package recovery. Close and reopen the app, "
                              f"then try again. ({e})", log_cb)
            complete = False
    return complete, restored


def _sweep_folder(folder: str, depth: int) -> tuple[int, int]:
    """Handle the leftovers directly in *folder*, then those of its shared sub-folders."""
    restored = removed = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0, 0
    for name in names:
        path = os.path.join(folder, name)
        match = _LEFTOVER_RE.match(name)
        if match:
            if _is_reparse_point(path) or _pid_alive(int(match.group("pid"))):
                continue  # a link is never ours to move; or that install is still running
            dest = os.path.join(folder, match.group("name"))
            if match.group("kind") == "bak":
                try:
                    if _entry_exists(dest):
                        # Older releases left no record of whether the live copy
                        # is usable. Preserve the original until repair is possible.
                        logger.warning("Keeping an earlier package backup at %s. If the package "
                                       "fails, close the app, move %s out of the package "
                                       "folder and reopen the app to restore it.", path, dest)
                        continue
                    os.rename(path, dest)
                except OSError as e:
                    logger.warning("Could not restore %s to %s: %s", path, dest, e)
                else:
                    restored += 1
                    logger.info("Restored %s after an interrupted install", dest)
                continue
            _rm(path)
            if not os.path.lexists(path):
                removed += 1
                logger.info("Removed %s left by an interrupted install", path)
            continue
        if (
            depth < _SWEEP_MAX_DEPTH
            and os.path.isdir(path)
            and not _is_reparse_point(path)
            and _namespace_style(path, top_level=(depth == 0)) is not None
        ):
            r, d = _sweep_folder(path, depth + 1)
            restored += r
            removed += d
    return restored, removed


def sweep_install_leftovers() -> tuple[int, int]:
    """Clean up after an install that was cut short; returns ``(restored, removed)``.

    A pending rollback takes precedence over legacy scratch cleanup. A legacy backup whose
    destination is missing is moved back. Legacy backups with a live destination are kept.
    Scratch copies and stale ``pylibs-stage-*`` folders are removed. Only inside the
    extras folder and its sibling staging folders, only for processes that no longer exist,
    and only while no install anywhere holds the cross-process install lock. Never raises.
    """
    folder = extras_dir()
    if not os.path.isdir(folder):
        return 0, 0
    try:
        with _extras_file_lock(folder, None, 0.01, None, strict=True) as got:
            if not got:
                return 0, 0  # an install is running, or the lock cannot be held: do nothing
            recovered, restored = _recover_install(folder, None)
            if not recovered:
                return restored, 0
            legacy_restored, removed = _sweep_folder(folder, 0)
            restored += legacy_restored
            parent = os.path.dirname(folder)
            try:
                siblings = os.listdir(parent)
            except OSError:
                siblings = []
            for name in siblings:
                path = os.path.join(parent, name)
                if (
                    name.startswith(_STAGE_PREFIX)
                    and os.path.isdir(path)
                    and not _is_reparse_point(path)
                ):
                    _rm(path)
                    if not os.path.lexists(path):
                        removed += 1
                        logger.info("Removed stale staging folder %s", path)
            if restored or removed:
                logger.warning(
                    "An interrupted package install was cleaned up (%d restored, %d removed). "
                    "If a feature that needs extra packages misbehaves, install it again from "
                    "its tab to repair it.", restored, removed,
                )
            return restored, removed
    except Exception:  # noqa: BLE001 - a clean-up must never stop the app
        logger.exception("Could not clean up after an interrupted install")
        return 0, 0


def start_leftover_sweep() -> None:
    """Run :func:`sweep_install_leftovers` on a daemon thread (it can delete gigabytes)."""
    def _run() -> None:
        try:
            sweep_install_leftovers()
        except Exception:  # noqa: BLE001
            logger.exception("Interrupted-install clean-up failed")

    threading.Thread(target=_run, name="optdeps-sweep", daemon=True).start()


def activate() -> None:
    """Put the extras dir on sys.path so on-demand packages import.

    Idempotent; call once at startup and after a successful install.

    The extras dir is APPENDED, not prepended: any library that DOES ship
    bundled in the slim tree (python-docx, reportlab — google-cloud-speech
    used to be one of these before 2026-08-15, see the comment above the
    now-removed pin in requirements.txt) must win over a stale on-demand
    copy in the user pylibs cache. A previous prepend let a pylibs grpcio
    built for a different Python shadow a healthy bundled one and crash the
    import. Bundled wins when something is bundled; on-demand fills in
    whatever the slim tree doesn't ship (torch, google-cloud-speech, etc.).
    """
    if distribution.is_store_build():
        return
    d = extras_dir()
    if os.path.isdir(d) and d not in sys.path:
        sys.path.append(d)


def can_install() -> bool:
    """False in a PyInstaller build (the macOS .app, the Linux AppImage): there sys.executable is
    the app itself, not a Python with pip, so ``<app> -m pip`` cannot run.
    The Windows builds ship a real embedded Python and are not frozen."""
    return not distribution.is_store_build() and not getattr(sys, "frozen", False)


def _frozen_install_message(platform: str) -> str:
    folder = {"darwin": "platform/macos/", "linux": "platform/linux/"}.get(platform, "")
    return ("This app build cannot download extra Python packages. The feature "
            f"works in a source install (see {folder}README.md).")


FROZEN_INSTALL_MESSAGE = _frozen_install_message(sys.platform)


def packages_for(feature: str) -> list[str]:
    return list(FEATURES.get(feature, ("", []))[1])


def module_present(module: str) -> bool:
    """An empty package folder has search locations but no implementation."""
    spec = importlib.util.find_spec(module)
    return spec is not None and not (
        getattr(spec, "submodule_search_locations", None) is not None and spec.origin is None
    )


def is_available(feature: str) -> bool:
    """Check the import or the native cuBLAS wheel without loading it."""
    activate()
    module = FEATURES.get(feature, ("", []))[0]
    if not module:
        return False
    try:
        if feature == "cuda_runtime":
            # The native loader looks here even if another wheel already
            # owns the imported nvidia package. Loading the DLL is its job.
            library = "bin/cublas64_12.dll" if sys.platform == "win32" else "lib/libcublas.so.12"
            if not distribution.is_store_build():
                if (Path(extras_dir()) / "nvidia" / "cublas" / library).is_file():
                    return True
            # find_spec("nvidia.cublas") imports nvidia, pinning a partial
            # namespace before pip can install a regular package there.
            parent = importlib.util.find_spec("nvidia")
            paths = parent.submodule_search_locations if parent else None
            spec = importlib.machinery.PathFinder.find_spec("cublas", paths) if paths else None
            return bool(spec and (spec.origin or any(
                (Path(folder) / library).is_file() for folder in spec.submodule_search_locations or ()
            )))
        return module_present(module)
    except Exception:  # noqa: BLE001 — find_spec can raise on broken installs
        return False


def _version_key(version: str) -> tuple[int, ...]:
    """A comparable key: ``"5.20.2"`` -> ``(5, 20, 2, 0)``, ``"5.18"`` == ``"5.18.0"``.

    The release numbers lose trailing zeros and get a last element: 0 for a final or
    post release, -1 for a pre-release (``a``, ``b``, ``rc``, ``dev``), so ``5.18.0rc1``
    sorts below ``5.18``. A local tag (``+cpu``) is ignored.
    """
    text = version.strip().lower().split("+", 1)[0]
    release = re.match(r"\d+(?:\.\d+)*", text)
    if not release:
        return (0,)
    parts = [int(p) for p in release.group(0).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    rest = text[release.end():]
    return (*parts, -1 if re.match(r"[.\-_]?(a|b|c|rc|alpha|beta|pre|preview|dev)", rest) else 0)


# Each clause owns its leading whitespace and optional comma, so no two "\s*" runs can split the same spaces:
# the earlier form backtracked exponentially on a long clause list that does not match (CodeQL py/redos;
# 22 clauses took 2.3 s, each extra one doubled it).
_SPEC_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)((?:\s*[<>=!]=?\s*[\w.]+(?:\s*,)?)*\s*)$")
_CLAUSE_RE = re.compile(r"(>=|<=|==|!=|>|<)\s*([\w.]+)")


def version_satisfies(version: str, clauses: str) -> bool:
    """True when ``version`` meets every clause of ``clauses`` (``">=5.18,<=5.20.2"``).

    Numeric parts only; enough for the pins in :data:`FEATURES`. An empty clause list is met.
    """
    have = _version_key(version)
    for op, want_text in _CLAUSE_RE.findall(clauses):
        want = _version_key(want_text)
        if not {
            ">=": have >= want, "<=": have <= want, "==": have == want,
            "!=": have != want, ">": have > want, "<": have < want,
        }[op]:
            return False
    return True


def outdated(feature: str) -> list[str]:
    """Pinned packages of ``feature`` that are installed in a version outside their pin.

    Returns ``["transformers 5.15.0 (needs >=5.18,<=5.20.2)", ...]``; empty when every pinned
    package is absent or fits. ``is_available`` only checks that the import resolves, so an
    install from an older app version (another pin) would otherwise never be replaced.
    Never raises.
    """
    activate()
    found: list[str] = []
    for spec in packages_for(feature):
        match = _SPEC_RE.match(spec)
        if not match or not match.group(2).strip():
            continue
        name, clauses = match.group(1), match.group(2)
        try:
            have = importlib.metadata.version(name)
        except Exception:  # noqa: BLE001 — not installed (or unreadable metadata): nothing to compare
            continue
        if not version_satisfies(have, clauses):
            found.append(f"{name} {have} (needs {clauses.strip()})")
    return found


def upgrade_plan(feature: str) -> tuple[list[str], list[str]]:
    """``(specs to reinstall, stale packages this app cannot replace)`` for ``feature``.

    Only copies inside :func:`extras_dir` (installed on demand by this app) can be replaced;
    one in the Python environment itself (a source checkout) shadows the extras dir, so
    installing there would download for nothing on every load. Never raises.
    """
    activate()
    ours = os.path.normcase(os.path.abspath(extras_dir()))
    replace: list[str] = []
    foreign: list[str] = []
    for spec in packages_for(feature):
        match = _SPEC_RE.match(spec)
        if not match or not match.group(2).strip():
            continue
        name, clauses = match.group(1), match.group(2)
        try:
            dist = importlib.metadata.distribution(name)
            have = dist.version
            where = os.path.normcase(os.path.abspath(str(dist.locate_file(""))))
        except Exception:  # noqa: BLE001 — not installed: nothing to replace
            continue
        if version_satisfies(have, clauses):
            continue
        if where == ours or where.startswith(ours + os.sep):
            replace.append(spec)
        else:
            foreign.append(f"{name} {have} (needs {clauses.strip()})")
    return replace, foreign


def install(
    feature: str,
    log_cb: Callable[[str], None] | None = None,
    cancel_event: "threading.Event | None" = None,
    timeout: float = DEFAULT_INSTALL_TIMEOUT_S,
    force: bool = False,
    packages: list[str] | None = None,
) -> bool:
    """pip-install the feature's packages into the user extras dir (see ``_install_impl``).

    ``packages`` installs only those specs (e.g. the one outdated package from
    :func:`upgrade_plan`) instead of the whole feature, so an upgrade of transformers does
    not download torch again. Also tells the app exit (``wait_until_idle``) that an install
    is running.
    """
    global _active_installs, _merging_installs
    with _activity:
        _active_installs += 1
    try:
        with keep_awake():
            return _install_impl(feature, log_cb, cancel_event, timeout, force, packages)
    finally:
        with _activity:
            _active_installs -= 1
            if getattr(_tls, "merging", False):
                _tls.merging = False
                _merging_installs -= 1
            _activity.notify_all()


def _install_impl(
    feature: str,
    log_cb: Callable[[str], None] | None = None,
    cancel_event: "threading.Event | None" = None,
    timeout: float = DEFAULT_INSTALL_TIMEOUT_S,
    force: bool = False,
    packages: list[str] | None = None,
) -> bool:
    """pip-install the feature's packages (or just ``packages``) into the user extras dir.

    Streams pip output to ``log_cb``. Returns True only when the install
    completes AND the feature actually imports.

    Robustness (audit findings [10]/[11]):

    * pip installs into a TEMP staging dir on the same volume and is merged
      into the extras dir only on a clean exit, so a failed / cancelled /
      timed-out install never leaves a half-written package tree that
      ``is_available()`` (a cheap ``find_spec``) would report as present —
      which previously short-circuited the next install and then crashed
      the worker on the real import.
    * ``cancel_event`` and ``timeout`` bound the run: a stalled pip is
      terminated (and its staging tree removed) instead of blocking the
      waiting modal forever.
    """
    pkgs = list(packages) if packages else packages_for(feature)
    if not pkgs:
        return False
    if not can_install():
        if log_cb is not None:
            log_cb(FROZEN_INSTALL_MESSAGE)
        return False

    def refused_offline() -> bool:
        if not offline.is_offline():
            return False
        if log_cb is not None:
            log_cb(offline.refused(f"installing {feature}"))
        return True

    if refused_offline():
        return False
    with _install_lock, contextlib.ExitStack() as held:
        # Check the installed versions after taking both locks. Another
        # installer may have brought the feature up to date while we waited.
        if _stop_requested.is_set():
            return False  # the app is exiting: do not start another pip
        final_target = extras_dir()
        storage.ensure_directory(Path(final_target))
        got = held.enter_context(
            _extras_file_lock(final_target, cancel_event, timeout, log_cb, strict=True)
        )
        if not got:
            return False
        recovered, restored = _recover_install(final_target, log_cb)
        if not recovered:
            return False
        if restored or got == "waited":
            importlib.invalidate_caches()
        if not force and not packages and is_available(feature):
            replace, foreign = upgrade_plan(feature)
            if foreign:
                _recovery_message(
                    "Update these packages in the current Python environment: " + ", ".join(foreign),
                    log_cb,
                )
                return False
            if not replace:
                return True
            packages = pkgs = replace
        # pip unpacks into staging, then the merge copies it next to the
        # extras: about twice the installed size. The table is per whole
        # feature, so a partial install (``packages``, e.g. one outdated
        # package from upgrade_plan) skips this estimate: guessing torch's
        # gigabytes for a transformers-only upgrade would refuse on disks
        # that fit, and the check before the merge still sees the real
        # staged tree.
        if not packages and not _has_room(
                feature, final_target, 2 * _FEATURE_SIZE_MB.get(feature, 500), log_cb):
            return False
        parent = os.path.dirname(final_target) or None
        staging = tempfile.mkdtemp(prefix="pylibs-stage-", dir=parent)
        cmd = [
            *_proc.python_command(), "-m", "pip", "install",
            # No stdin: a private-index login prompt fails cleanly instead of EOFError.
            "--no-input",
            "--target", staging, "--upgrade",
            *(["--force-reinstall", "--no-cache-dir"] if force else []),
            *pkgs,
        ]
        try:
            # Spawn with new_session_kwargs() (start_new_session=True on
            # POSIX so pip leads its own process group; CREATE_NO_WINDOW on
            # Windows) so the WHOLE pip tree — pip shells out to a build
            # backend / downloaders — can be reaped on cancel/timeout
            # instead of orphaning grandchildren that hold the staging dir
            # open and defeat the rmtree below.
            # Reading the saved offline setting may block on disk.
            if _cancel_requested(cancel_event) or refused_offline() or _cancel_requested(cancel_event):
                shutil.rmtree(staging, ignore_errors=True)
                return False
            proc = subprocess.Popen(
                cmd,
                env=_pip_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **_proc.new_session_kwargs(),
            )
        except Exception as e:  # noqa: BLE001
            shutil.rmtree(staging, ignore_errors=True)
            if log_cb:
                log_cb(f"Could not start pip: {e}")
            return False

        # Stream pip output on a daemon thread so the main thread can poll
        # for cancellation / timeout (a blocking readline can't be
        # interrupted, so we don't read inline).
        def _pump() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip()
                if line and log_cb:
                    log_cb(line)

        reader = threading.Thread(target=_pump, name=f"pip-{feature}", daemon=True)
        reader.start()

        deadline = (time.monotonic() + timeout) if timeout else None
        aborted = False
        while True:
            try:
                proc.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                pass
            if _cancel_requested(cancel_event):
                if log_cb:
                    log_cb("Install cancelled.")
                aborted = True
                break
            if deadline is not None and time.monotonic() > deadline:
                if log_cb:
                    log_cb(f"Install timed out after {int(timeout)}s.")
                aborted = True
                break

        if aborted:
            _mark_merging()  # the cleanup below must not be cut by an app exit
            # Reap the entire pip tree (build backend / downloader
            # grandchildren), not just the immediate pip process —
            # otherwise an orphan keeps the --target staging files open
            # and the rmtree below silently fails on Windows, leaking a
            # partial pylibs-stage-* dir.
            _proc.kill_process_tree(proc, force=False)
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                _proc.kill_process_tree(proc, force=True)
                try:
                    proc.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
            reader.join(timeout=2)
            shutil.rmtree(staging, ignore_errors=True)
            return False

        reader.join(timeout=5)
        _mark_merging()  # from here on: merge / cleanup, which an app exit waits for
        if proc.returncode != 0:
            # Non-zero exit — discard the staging tree only; never touch
            # extras_dir (a sibling feature may already live there).
            shutil.rmtree(staging, ignore_errors=True)
            return False

        # Merge the freshly-installed tree into the extras dir top-level
        # entry by entry. A bare ``copytree(staging, final_target,
        # dirs_exist_ok=True)`` is NOT atomic: if it fails partway (disk
        # full, a locked .pyd already imported in the GUI, antivirus
        # lock) it leaves the top-level package dir + __init__.py written
        # but submodules missing. is_available()'s find_spec then sees
        # the half-tree, returns True, the next install() short-circuits,
        # and the real import crashes — exactly what staging was meant to
        # prevent. Instead: copy each top-level entry into a temp name on
        # the same volume and os.replace() it into place atomically; on
        # ANY failure, remove from final_target every top-level entry
        # that staging contributes, so no partial package is left behind.
        if not _has_room(feature, final_target, _tree_mb(staging), log_cb):
            # The merge copies the staged tree once more.
            shutil.rmtree(staging, ignore_errors=True)
            return False
        pid = os.getpid()
        temp: str | None = None
        journal_written = False
        published: set[str] = set()
        planned: list[tuple[str, str, str, bool]] = []
        try:
            entries: dict[str, bool] = {}
            for src, dst in _merge_units(staging, final_target):
                rel = os.path.relpath(dst, final_target).replace(os.sep, "/")
                _rollback_dest(final_target, rel)
                backup = _merge_path(dst, "bak", pid)
                if _entry_exists(backup):
                    raise OSError(f"A package backup already exists at {backup}. Close the app, "
                                  "move the backup to a safe location outside the package folder, "
                                  "and reopen the app before trying again.")
                had_original = _entry_exists(dst)
                entries[rel] = had_original
                planned.append((src, dst, backup, had_original))
            _write_rollback_record(final_target, entries, pid)
            journal_written = True
            for src, dst, backup, had_original in planned:
                temp = _merge_path(dst, "merge", pid)
                _rm(temp)
                if os.path.isdir(src):
                    shutil.copytree(src, temp)
                else:
                    shutil.copy2(src, temp)
                if had_original:
                    os.replace(dst, backup)
                os.replace(temp, dst)
                temp = None
                published.add(dst)
            importlib.invalidate_caches()
            if not is_available(feature):
                raise OSError("The installed package could not be found.")
            # Removing the record commits all published units before deleting old copies.
            os.unlink(_rollback_record_path(final_target))
        except Exception as merge_err:  # noqa: BLE001
            if temp is not None:
                _rm(temp)
            if journal_written:
                _recover_install(final_target, log_cb, published=published)
                importlib.invalidate_caches()
            _recovery_message(f"Could not finalise install: {merge_err}", log_cb)
            if log_cb:
                if isinstance(merge_err, PermissionError) or getattr(
                        merge_err, "winerror", None) in (5, 32, 33):
                    log_cb(
                        "A file of this package is in use, often by the app "
                        "itself. Close and reopen the app, then install again."
                    )
            return False
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        for _src, _dst, backup, had_original in planned:
            if had_original:
                _rm(backup)
        for old in _superseded_dist_infos([os.path.basename(d) for _s, d, _b, _h in planned], final_target):
            _rm(old)
        return True

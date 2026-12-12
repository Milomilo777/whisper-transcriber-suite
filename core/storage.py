"""Local placement for large, replaceable downloads and media scratch.

The profile itself (settings, history, recovery, logs) never moves. A worker
can need optional packages before it loads the full application configuration.
Read only the local choice, never the online layer or another profile's value.
"""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import stat
import sys
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

_last_roots: dict[str, Path | None] = {}
_local_slots: set[Path] = set()


@contextmanager
def profile_reader() -> Iterator[None]:
    """Register before a launcher reads its first model path, even before History opens.

    Like the history slots these are reusable files. The OS releases the lock
    after a crash. A move checks for peers *after* publishing the new paths:
    any reader starting later will already see the verified copy.
    """
    from . import config
    from .history import HistoryDB

    folder = Path(config.config_path()).parent
    handle = None
    slot = folder / ".storage-reader-0"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for index in range(128):
            slot = folder / f".storage-reader-{index}"
            handle = HistoryDB._lock_slot(slot)
            if handle is not None:
                _local_slots.add(slot)
                break
    except OSError:
        # Preserve startup on a read-only profile. A move requires writable
        # settings, working locks and a complete peer scan.
        pass
    try:
        yield
    finally:
        if handle is not None:
            _local_slots.discard(slot)
            handle.close()


def _another_reader(folder: Path) -> bool:
    from .history import HistoryDB

    for slot in folder.iterdir():
        if slot.name.startswith(".storage-reader-") and slot not in _local_slots:
            handle = HistoryDB._lock_slot(slot)
            if handle is None:
                return True
            handle.close()
    return False


def selected_root() -> Path | None:
    from . import config

    path = config.config_path()
    status, data = config._read_config_file(path, retry_seconds=0.1)
    if status == "unreadable":
        # A sharing violation during a settings save must not send the next
        # large download to the system disk. Never mix different profiles.
        if path not in _last_roots:
            raise OSError(errno.EACCES, "Cannot read the storage location", path)
        return _last_roots[path]
    raw = (data or {}).get("storage_folder")
    root = Path(raw) if isinstance(raw, str) and "\0" not in raw and Path(raw).is_absolute() else None
    _last_roots[path] = root
    return root


def cache_root(default: Path) -> Path:
    return selected_root() or default


def temp_dir() -> str | None:
    root = selected_root()
    if root is None:
        return None
    _plain(root)
    folder = root / "temp"
    folder.mkdir(mode=0o700, exist_ok=True)
    _plain(folder)
    return str(folder)


def new_folder(parent: Path) -> Path:
    """Plan a private child. Never import packages already in a chosen directory."""
    return parent / f"WhisperTranscriberSuite-{uuid.uuid4().hex[:8]}"


def reserve(root: Path) -> None:
    # Exclusive creation even after a successful preview. Do not recreate a
    # missing removable volume's mount point on the system disk.
    root.mkdir(mode=0o700)


class StorageBusy(OSError):
    """Another window, active job or change of settings prevented a move."""


@dataclass(frozen=True)
class MoveResult:
    changes: dict[str, Any]
    kept: bool


_CACHE_DIRS = ("pylibs", "llm", "tts", "denoise", "demucs",
               "tools/llama.cpp", "tools/deno", "tools/yt-dlp")
_LOCATION_KEYS = ("storage_folder", "hub_folder", "model_path", "ai_model_path",
                  "language_model_previous")


def _plain(path: Path) -> os.stat_result:
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))):
        raise OSError(errno.EINVAL, "Linked or special file", str(path))
    return info


def _stamp(path: Path) -> tuple[int, ...]:
    st = _plain(path)
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _files(path: Path) -> Iterator[Path]:
    if stat.S_ISDIR(_plain(path).st_mode):
        for child in path.iterdir():
            if child.name != ".install.lock":
                yield from _files(child)
    else:
        yield path


def _sources(cache: Path, hub: Path, opted_in: bool) -> dict[Path, Path]:
    """Only known app trees. A model hub can also contain unrelated user files."""
    trees: dict[Path, Path] = {}
    names = _CACHE_DIRS + (("huggingface", "torch") if opted_in else ())
    for name in names:
        path = cache / name
        try:
            if path.parent != cache:
                _plain(path.parent)
            mode = _plain(path).st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(mode):
            trees[path] = Path(name)
    # The current whisper.cpp picker writes into the hub. Older versions
    # used a sibling of the hub. Never merge two installations together.
    cpp = hub / "whisper_cpp"
    if not cpp.exists():
        cpp = cache / "whisper_cpp"
    if cpp.exists() and stat.S_ISDIR(_plain(cpp).st_mode):
        trees[cpp] = Path("models/whisper_cpp")
    try:
        _plain(hub)
    except FileNotFoundError:
        return trees
    for path in hub.iterdir():
        if (path.name.startswith("models--") or path.name == "mlx-whisper") and stat.S_ISDIR(
            _plain(path).st_mode
        ):
            trees[path] = Path("models") / path.name
    return trees


def _copy_file(source: Path, target: Path) -> bytes:
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with source.open("rb") as src, target.open("xb") as dst:
        while chunk := src.read(1024 * 1024):
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    shutil.copystat(source, target, follow_symlinks=False)
    return digest.digest()


def _digest(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.digest()


def _sync_dir(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _updates(settings: dict[str, Any], trees: dict[Path, Path], root: Path) -> dict[str, Any]:
    changes: dict[str, Any] = {"storage_folder": str(root), "hub_folder": str(root / "models")}

    def moved(value: object) -> str | None:
        if isinstance(value, str) and value:
            for src, rel in trees.items():
                if Path(value).is_relative_to(src):
                    return str(root / rel / Path(value).relative_to(src))
        return None

    for name in ("model_path", "ai_model_path"):
        if new := moved(settings.get(name)):
            changes[name] = new
    previous = settings.get("language_model_previous")
    if isinstance(previous, dict) and (new := moved(previous.get("model_path"))):
        changes["language_model_previous"] = {**previous, "model_path": new}
    return changes


def move_files(settings: dict[str, Any], root: Path, ready: Callable[[], bool]) -> MoveResult:
    """Copy privately, re-read and verify, publish atomically, then retire originals.

    An interruption before publication leaves a separate, inactive directory.
    After publication every file is already present. A failed cleanup can only
    leave duplicates. No later launch infers deletion authority from a path.
    """
    from . import config, hub as hubs, optional_deps
    from .verified_download import DownloadError, exclusive_lock

    profile = Path(config.config_path())
    profile.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        try:
            locks.enter_context(exclusive_lock(profile.with_suffix(".storage.lock"), "busy", strict=True))
        except DownloadError as error:
            raise StorageBusy() from error
        status, disk = config._read_config_file(str(profile), retry_seconds=0.1)
        before = disk or {}
        if status not in ("ok", "missing") or any(
            (before.get(k) or "") != (settings.get(k) or "") for k in ("storage_folder", "hub_folder")
            if k == "storage_folder" or before.get(k)
        ):
            raise StorageBusy()
        previous = Path(before["storage_folder"]) if before.get("storage_folder") else None
        if previous is not None and not previous.is_absolute():
            raise StorageBusy()
        cache = previous or config.user_cache_dir()
        hub = Path(settings.get("hub_folder") or hubs.default_hub_folder())
        if previous or cache.exists():
            _plain(cache)
        if (hub != cache / "models" and settings.get("hub_folder") and not hub.exists()
                and not hub.parent.is_dir()):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(hub))
        if not root.is_absolute() or any(root.resolve().is_relative_to(p.resolve()) for p in (cache, hub)):
            raise OSError(errno.EINVAL, "Choose a folder outside the current storage", str(root))
        extras = cache / "pylibs"
        if extras.exists():
            _plain(extras)
            if not locks.enter_context(optional_deps._extras_file_lock(str(extras), None, 0.1, None, strict=True)):
                raise StorageBusy()
        trees = _sources(cache, hub, previous is not None)

        def inventory() -> dict[Path, tuple[Path, tuple[int, ...]]]:
            return {p: (root / rel / p.relative_to(src), _stamp(p))
                    for src, rel in trees.items() for p in _files(src)}

        files = inventory()
        if sum(info[2] for _, info in files.values()) > shutil.disk_usage(root.parent).free:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(root.parent))
        reserve(root)
        (root / "models").mkdir()
        verified: dict[Path, tuple[int, ...]] = {}
        dirs = {root.parent, root, root / "models"}
        for source, (target, stamp) in files.items():
            if _stamp(source) != stamp:
                raise StorageBusy()
            digest = _copy_file(source, target)
            dest_stamp = _stamp(target)
            if _digest(target) != digest or _stamp(target) != dest_stamp:
                raise OSError(errno.EIO, "File verification failed", str(target))
            verified[target] = dest_stamp
            parent = target.parent
            while parent not in dirs:
                dirs.add(parent)
                parent = parent.parent
        for folder in sorted(dirs, key=lambda p: -len(p.parts)):
            _sync_dir(folder)
        if (not ready() or _sources(cache, hub, previous is not None) != trees or inventory() != files
                or any(_stamp(p) != stamp for p, stamp in verified.items())):
            raise StorageBusy()
        changes = _updates(settings, trees, root)
        # The selected model might not have downloaded yet. Re-derive its
        # path from the new hub and leave genuine external overrides alone.
        if not config._persistable_model_path(settings):
            changes.setdefault("model_path", "")

        def switch(current: dict[str, Any]) -> None:
            if any(current.get(k) != before.get(k) for k in _LOCATION_KEYS):
                raise StorageBusy()
            current.update(changes)
            if "model_path" in changes:
                current["model_path"] = config._persistable_model_path({**settings, **changes})

        config.update_config(switch)
        _last_roots[str(profile)] = root
        try:
            _sync_dir(profile.parent)
            status, saved = config._read_config_file(str(profile), retry_seconds=0.1)
            if (status != "ok" or saved is None or saved.get("storage_folder") != str(root)
                    or saved.get("hub_folder") != changes["hub_folder"] or _another_reader(profile.parent)):
                return MoveResult(changes, True)
        except OSError:
            return MoveResult(changes, True)

        # Loaded modules can lazily import siblings by their original path.
        # Keep the whole package tree in that case, never half a package.
        loaded = any(isinstance(f, str) and Path(f).is_relative_to(extras)
                     for mod in tuple(sys.modules.values()) if isinstance(mod, ModuleType)
                     if (f := vars(mod).get("__file__")) is not None)
        kept = False
        for source, (target, stamp) in files.items():
            if ((hub != cache / "models" and source.is_relative_to(hub)) or
                    (loaded and source.is_relative_to(extras))):
                kept = True
                continue
            try:
                if (_stamp(target) != verified[target] or _stamp(source) != stamp
                        or source.resolve() != source or target.resolve() != target):
                    kept = True
                    continue
                source.unlink()
            except OSError:
                kept = True
        return MoveResult(changes, kept)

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
    from . import config, distribution

    if distribution.is_store_build():
        return None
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


def ensure_directory(folder: Path, *, storage_folder: object = None) -> None:
    """Create children of a selected folder, never the reserved folder or its mount.

    Paths used for status checks must still resolve while the drive is away.
    Apply this at the write sites, also honoring a job's saved location.
    """
    root = (Path(storage_folder) if isinstance(storage_folder, str) and storage_folder
            else selected_root())
    if root is None or not folder.is_relative_to(root):
        folder.mkdir(parents=True, exist_ok=True)
        return
    _plain(root)
    current = root
    for part in folder.relative_to(root).parts:
        if part == "..":
            raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), str(folder))
        current /= part
        current.mkdir(exist_ok=True)
        _plain(current)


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


class MoveCancelled(OSError):
    """The user cancelled before publication."""


@dataclass(frozen=True)
class MoveResult:
    changes: dict[str, Any]
    kept: bool


_CACHE_DIRS = ("pylibs", "llm", "tts", "denoise", "demucs", "separation",
               "models/picture-subtitles", "kirinki", "tinyasr", "tinytranslate", "tools/llama.cpp", "tools/deno", "tools/yt-dlp")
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


def _copy_file(source: Path, target: Path, check: Callable[[], None]) -> bytes:
    digest = hashlib.sha256()
    with source.open("rb") as src, target.open("xb") as dst:
        while chunk := src.read(1024 * 1024):
            check()
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    shutil.copystat(source, target, follow_symlinks=False)
    return digest.digest()


def _digest(path: Path, check: Callable[[], None] | None = None) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            if check is not None:
                check()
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


@contextmanager
def _storage_lock(profile: Path) -> Iterator[None]:
    """Keep the old store inactive until retirement of originals has finished."""
    from .verified_download import DownloadError, exclusive_lock

    try:
        with exclusive_lock(profile.with_suffix(".storage.lock"), "busy", strict=True):
            yield
    except DownloadError as error:
        raise StorageBusy() from error


def use_default(settings: dict[str, Any]) -> dict[str, Any]:
    """Disconnect an unavailable store without probing it or moving any files."""
    from . import config, hub as hubs

    saved = settings.get("storage_folder")
    if not isinstance(saved, str) or not Path(saved).is_absolute():
        raise StorageBusy()
    root = Path(saved)
    changes: dict[str, Any] = {"storage_folder": ""}

    def inside(value: object) -> bool:
        return isinstance(value, str) and Path(value).is_relative_to(root)

    def switch(current: dict[str, Any]) -> None:
        if current.get("storage_folder") != saved:
            raise StorageBusy()
        # An unmounted drive can cause both model paths to be replaced
        # in memory. Decide what belongs to this store from disk alone.
        for key in ("ai_model_path", "language_model_previous"):
            if (current.get(key) or "") != (settings.get(key) or ""):
                raise StorageBusy()
        if not current.get("hub_folder") or inside(current["hub_folder"]):
            changes["hub_folder"] = str(hubs.default_hub_folder())
        for key in ("model_path", "ai_model_path"):
            if inside(current.get(key) or settings.get(key)):
                changes[key] = ""
        previous = current.get("language_model_previous")
        if isinstance(previous, dict) and inside(previous.get("model_path")):
            changes["language_model_previous"] = {**previous, "model_path": ""}
        current.update(changes)

    profile = config.config_path()
    with _storage_lock(Path(profile)):
        published = config.update_config(switch)
        _last_roots[profile] = None
    # Retain any unrelated overrides another window saved, and retire
    # stale paths in this window even when no disk edit was necessary.
    for key in ("hub_folder", "model_path"):
        if key not in changes and inside(settings.get(key)):
            changes[key] = published.get(key) or ""
    return changes


def move_files(settings: dict[str, Any], root: Path, ready: Callable[[], bool],
               *, cancelled: Callable[[], bool] | None = None) -> MoveResult:
    """Copy privately, re-read and verify, publish atomically, then retire originals.

    An interruption before publication leaves a separate, inactive directory.
    After publication every file is already present. A failed cleanup can only
    leave duplicates. No later launch infers deletion authority from a path.
    """
    from . import config, hub as hubs, optional_deps

    def check() -> None:
        if cancelled is not None and cancelled():
            raise MoveCancelled()

    check()
    profile = Path(config.config_path())
    profile.parent.mkdir(parents=True, exist_ok=True)
    with _storage_lock(profile), ExitStack() as locks:
        status, disk = config._read_config_file(str(profile), retry_seconds=0.1)
        before = disk or {}
        if status not in ("ok", "missing") or any(
            (before.get(k) or "") != (settings.get(k) or "") for k in _LOCATION_KEYS
            if k != "model_path" and (k != "hub_folder" or before.get(k))
        ):
            raise StorageBusy()
        # An empty saved override is normally a derived path in a running
        # window. Compare the persistable forms before using this snapshot.
        if config._persistable_model_path(settings) != config._persistable_model_path(
            {**settings, "model_path": before.get("model_path")}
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
            if optional_deps._entry_exists(optional_deps._rollback_record_path(str(extras))):
                raise StorageBusy()
        trees = _sources(cache, hub, previous is not None)
        # A custom hub can be located inside another managed tree. Its
        # files would have two destinations but only one inventory entry.
        for source in trees:
            if any(parent in trees for parent in source.parents):
                raise OSError(errno.EINVAL, "Model and component folders overlap", str(source))

        def inventory() -> dict[Path, tuple[Path, tuple[int, ...]]]:
            result = {}
            for src, rel in trees.items():
                for p in _files(src):
                    check()
                    result[p] = (root / rel / p.relative_to(src), _stamp(p))
            return result

        files = inventory()
        if sum(info[2] for _, info in files.values()) > shutil.disk_usage(root.parent).free:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(root.parent))
        check()
        reserve(root)
        (root / "models").mkdir()
        destination = {p: _plain(p) for p in (root, root / "models")}
        verified: dict[Path, tuple[int, ...]] = {}
        hashes: dict[Path, bytes] = {}
        dirs = {root.parent, root, root / "models"}
        for source, (target, stamp) in files.items():
            check()
            if _stamp(source) != stamp:
                raise StorageBusy()
            # Create only descendants. A recursive mkdir after a disconnect
            # could recreate the mount point on the system volume.
            parent = root
            for part in target.parent.relative_to(root).parts:
                parent /= part
                if parent not in dirs:
                    parent.mkdir()
                    dirs.add(parent)
            digest = _copy_file(source, target, check)
            dest_stamp = _stamp(target)
            if _digest(target, check) != digest or _stamp(target) != dest_stamp:
                raise OSError(errno.EIO, "File verification failed", str(target))
            verified[target] = dest_stamp
            hashes[target] = digest
        for folder in sorted(dirs, key=lambda p: -len(p.parts)):
            check()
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
            check()
            if any(current.get(k) != before.get(k) for k in _LOCATION_KEYS):
                raise StorageBusy()
            if any(not os.path.samestat(_plain(p), info) for p, info in destination.items()):
                raise StorageBusy()
            current.update(changes)
            if "model_path" in changes:
                current["model_path"] = config._persistable_model_path({**settings, **changes})

        published = config.update_config(switch)
        _last_roots[str(profile)] = root
        try:
            _sync_dir(profile.parent)
            status, saved = config._read_config_file(str(profile), retry_seconds=0.1)
            if (status != "ok" or saved is None or _another_reader(profile.parent)
                    or any(saved.get(k) != published.get(k) for k in _LOCATION_KEYS)):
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
                # A replacement on exFAT can have the same length, times
                # and file ID. Check both byte streams before retiring data.
                if (_digest(source) != hashes[target] or _digest(target) != hashes[target]
                        or _stamp(source) != stamp or _stamp(target) != verified[target]):
                    kept = True
                    continue
                source.unlink()
            except (OSError, RuntimeError):
                # Path.resolve can report a newly introduced loop as
                # RuntimeError. The new location has already been saved.
                kept = True
        return MoveResult(changes, kept)

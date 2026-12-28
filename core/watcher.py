"""Watched folder integration.

When the user configures a folder under ``app_config["watched_folder"]``
and toggles ``watched_folder_enabled`` on, any media file dropped
into that folder is enqueued for transcription automatically.

Wraps ``watchdog`` lazily so the import doesn't fail when the
wheel isn't installed (the UI checkbox stays disabled with a
clear "unavailable" label in that case).
"""
from __future__ import annotations

import logging
import os
import re
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from typing import Any, Callable

from .burn_subs import is_active_burn_temp, is_burn_placeholder, is_own_output
from .media_types import MEDIA_EXTENSIONS
from .paths import path_key, same_existing_file

logger = logging.getLogger(__name__)

# How often a watcher looks whether its folder went away or came back.
_FOLDER_CHECK_SECONDS = 3.0


def _folder_identity(folder: str) -> tuple[int, int] | None:
    try:
        st = os.stat(folder)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino) if stat.S_ISDIR(st.st_mode) else None


def _volume_key(identity: tuple[int, int]) -> tuple[object, int] | None:
    """What tells this folder on this volume from the same path on another one; None if nothing does."""
    device, inode = identity
    if sys.platform == "win32":
        return identity if device else None  # the serial number of the volume
    if sys.platform.startswith("linux"):
        # Two sticks can get the same device number one after the other.
        try:
            with os.scandir("/dev/disk/by-uuid") as volumes:
                for volume in volumes:
                    try:
                        if volume.stat().st_rdev == device:
                            return volume.name, inode
                    except OSError:
                        continue
        except OSError:
            pass
    return None


def _retry_delay(failures: int) -> float:
    return min(300.0, _FOLDER_CHECK_SECONDS * 2 ** min(failures, 10))


# One list with the viewer and the Browse... dialog (core.media_types):
# a file the dialog offers must not be silently ignored when it is dropped
# into the watched folder.
_MEDIA_EXTENSIONS = frozenset(MEDIA_EXTENSIONS)

# MPEG transport streams start every 188-byte packet with this sync byte.
_TS_SYNC_BYTE = b"\x47"

# yt-dlp downloads the video and audio of a merged format as "name.f137.mp4"
# and "name.f251.webm" (format ids like 137, 251-drc, hls-1080p, dash-720p)
# and post-processes into "name.temp.mp4"; the finished file arrives later
# under its own name.
_YTDLP_PART_RE = re.compile(
    r"\.(?:f(?:\d{2,}(?:-[\w-]+)?|(?:hls|dash|http)-[\w-]+)|temp)\.[^.]+$", re.IGNORECASE
)


def is_download_intermediate(path: str) -> bool:
    """Recognise possible working names within a known download.

    Folder discovery has no such context. A recording can have exactly this
    name. Actual .part, .part-FragN and .ytdl files fail the media extension
    check, and the watcher waits for new media to stop growing.
    """
    return bool(_YTDLP_PART_RE.search(os.path.basename(path)))


def has_download_sibling(path: str, stable: dict[str, tuple[int, int, int]] | None = None) -> bool:
    """Check for another stream, merge output or partial of the same title."""
    folder, name = os.path.split(path)
    match = _YTDLP_PART_RE.search(name)
    if not match:
        return False
    observed = {}
    name = os.path.normcase(name)
    stem = name[:match.start()]
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                other = os.path.normcase(entry.name)
                if other == name or not other.startswith(stem + "."):
                    continue
                tail = other[len(stem):]
                target = re.sub(r"\.(?:part(?:-Frag\d+)?|ytdl)$", "", tail, flags=re.I)
                if (_YTDLP_PART_RE.fullmatch(target) or
                        (target != tail and target.count(".") <= 1)) and entry.is_file():
                    if target != tail or stable is None:
                        return True
                    info = entry.stat()
                    observed[other] = (info.st_size, info.st_mtime_ns, info.st_ino)
    except OSError:
        return True  # Retry when the folder can be read again.
    if stable is not None and observed != stable:
        stable.clear()
        stable.update(observed)
        return bool(observed)
    return False


def is_media_file(path: str) -> bool:
    """True when ``path``'s extension is one of the watched media types.

    Shared with the app's drag-and-drop folder handling so "what counts
    as a media file" stays defined in exactly one place. A ``.ts`` file is
    also a TypeScript source file: one that can be read and does not start
    with the MPEG-TS sync byte is not media (an empty or unreadable one,
    e.g. still being copied, gets the benefit of the doubt).
    """
    ext = os.path.splitext(path)[1].lower()
    if ext not in _MEDIA_EXTENSIONS:
        return False
    if is_active_burn_temp(path):
        # The hidden ".burn-*" file a running subtitle burn encodes into.
        return False
    if os.path.basename(path).startswith("._"):
        # macOS AppleDouble metadata ("._clip.mp4") written next to every
        # file copied to a FAT/exFAT/network drive: never media.
        return False
    if ext == ".ts":
        try:
            with open(path, "rb") as f:
                first = f.read(1)
        except OSError:
            return True
        return first in (b"", _TS_SYNC_BYTE)
    return True


def is_transcribable(path: str) -> bool:
    """True when ``path`` is a file the Transcribe button may queue.

    A media extension (``is_media_file``) is enough. The list cannot name every
    format ffmpeg reads (``.amr`` phone recordings, ``.caf``, ``.mxf``...), so any
    other existing file is accepted when ffprobe finds an audio stream in it. A
    README picked by mistake is refused here instead of becoming a job that fails.
    When ffprobe cannot answer (missing, locked file, timeout) the file is accepted:
    the worker then reports the real failure, with its reason.
    """
    if is_media_file(path):
        return True
    key = _file_key(path)
    if key is None:
        return False
    with _probe_lock:
        known = _probe_cache.get(key)
    if known is not None:
        return known
    answer = _ffprobe_has_audio(path) is not False
    with _probe_lock:
        if len(_probe_cache) >= _PROBE_CACHE_MAX and key not in _probe_cache:
            _probe_cache.pop(next(iter(_probe_cache)))
        _probe_cache[key] = answer
    return answer


def cached_transcribable(path: str) -> bool | None:
    """Cached readiness for this file version, or None when ffprobe is needed."""
    if is_media_file(path):
        return True
    key = _file_key(path)
    if key is None:
        return False
    with _probe_lock:
        return _probe_cache.get(key)


# Readiness per file version, including the decision to accept after a failed probe.
_FileKey = tuple[str, int, int, int, int, int]
_probe_cache: dict[_FileKey, bool] = {}
_probe_lock = threading.Lock()
_PROBE_CACHE_MAX = 64


def _ffprobe_has_audio(path: str) -> bool | None:
    """Whether ffprobe finds an audio stream; None when ffprobe could not run or timed out."""
    from ._proc import new_session_kwargs
    from .paths import bundled_binary

    try:
        r = subprocess.run(
            [bundled_binary("ffprobe"), "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            timeout=5.0, **new_session_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.info("ffprobe could not check %s (%s); accepting it", path, e)
        return None
    return r.returncode == 0 and b"audio" in (r.stdout or b"")


UNKNOWN_DURATION = object()  # cached_media_duration: not probed yet
# ffprobe's length answers per file version; None = no length.
_duration_cache: dict[_FileKey, float | None] = {}
# Probes run on worker threads; two finishing together must not evict and insert at once.
_duration_lock = threading.Lock()


def _file_key(path: str) -> _FileKey | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    # Change time (creation time on Windows) helps on volumes without file IDs.
    return (path, st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino, st.st_ctime_ns)


def cached_media_duration(path: str) -> object:
    """The length ``media_duration`` found for this version of ``path`` (seconds, or None
    when it has none), or ``UNKNOWN_DURATION`` when nobody asked yet. Never runs ffprobe,
    so the UI thread may call it on every edit of the File or video link box."""
    key = _file_key(path)
    if key is None:
        return None
    with _duration_lock:
        return _duration_cache.get(key, UNKNOWN_DURATION)


def media_duration(path: str) -> float | None:
    """Length of an audio or video file in seconds from ffprobe, None when ffprobe has no
    answer (missing, timed out, no length in the container). Cached per file version, a
    failure too: the length then stays unshown for that file this session, which is cheaper
    than a probe loop. Blocks up to 5 s: call it off the UI thread."""
    key = _file_key(path)
    if key is None:
        return None
    with _duration_lock:
        if key in _duration_cache:
            return _duration_cache[key]
    from ._proc import new_session_kwargs
    from .paths import bundled_binary

    seconds: float | None = None
    try:
        r = subprocess.run(
            [bundled_binary("ffprobe"), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", "-i", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            timeout=5.0, **new_session_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as e:
        # Cached too: the ready line probes again whenever nothing is cached, so an
        # uncached failure (no ffprobe at all) would probe in an endless loop.
        logger.info("ffprobe could not read the length of %s (%s)", path, e)
        r = None
    if r is not None and r.returncode == 0:
        try:
            value = float((r.stdout or b"").strip() or b"nan")
        except ValueError:
            value = float("nan")
        if value == value and 0 < value < float("inf"):  # "N/A" -> nan
            seconds = value
    with _duration_lock:
        if len(_duration_cache) >= _PROBE_CACHE_MAX:
            # the oldest entry only: clearing all could drop a length a redraw is about to read
            _duration_cache.pop(next(iter(_duration_cache)))
        _duration_cache[key] = seconds
    return seconds


def watch_skip_reason(path: str) -> str:
    """Why the watched folder ignores *path*, or "" when it is a new file.

    The app's own subtitle-burn files are not new input: the placeholder a
    chained download reserved and the video a burn of this run wrote (it
    would otherwise be transcribed again when the watched folder is also the
    download folder). Only paths this run recorded are skipped, never a name
    or a size: a ``lecture-subbed.mp4`` the user copies in is a new file.
    """
    if is_active_burn_temp(path):
        return "a subtitle burn's temporary file"
    if is_burn_placeholder(path):
        return "the placeholder of a subtitled video being made"
    if is_own_output(path):
        return "a subtitled video this app just made"
    return ""


def _version(st: os.stat_result) -> tuple[int, int]:
    # Windows DirEntry.stat has no inode. Creation time survives a touch.
    identity = getattr(st, "st_birthtime_ns", st.st_ctime_ns) if os.name == "nt" else st.st_ino
    return st.st_size, identity


def _listing(folder: str, versions: dict[str, tuple[int, int]],
             previous: dict[str, tuple[int, int]] | None = None) -> set[tuple[str, int, int]] | None:
    """``(name, size, mtime_ns)`` of the files in ``folder``; None when it cannot be listed."""
    found: set[tuple[str, int, int]] = set()
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_file():
                        st = entry.stat()
                        found.add((entry.name, st.st_size, st.st_mtime_ns))
                        versions[entry.name] = _version(st)
                except OSError:
                    if previous and entry.name in previous:
                        versions[entry.name] = previous[entry.name]
    except (OSError, ValueError):
        return None
    return found


_QUARTER_HOUR_NS = 900 * 10**9


def _same_time(one: int, other: int) -> bool:
    """FAT keeps local time: after a clock change every file reads whole quarter hours off."""
    return (one - other) % _QUARTER_HOUR_NS == 0 and abs(one - other) < 96 * _QUARTER_HOUR_NS


class _Contents:
    """Latest media snapshot in one folder of one volume."""

    def __init__(self) -> None:
        self.key: tuple[object, int] | None = None
        self._times: dict[tuple[str, int], set[int]] = {}

    def add(self, found: set[tuple[str, int, int]]) -> None:
        self._times = {(name, size): {mtime} for name, size, mtime in found
                       if os.path.splitext(name)[1].lower() in _MEDIA_EXTENSIONS}

    def unknown(self, found: set[tuple[str, int, int]]) -> set[str]:
        return {name for name, size, mtime in found
                if not any(_same_time(mtime, t) for t in self._times.get((name, size), ()))}

    def mostly_holds(self, found: set[tuple[str, int, int]]) -> bool:
        """At least half of the media in ``found`` was here: a network share or a stick
        that came back under another number."""
        media = {f for f in found if os.path.splitext(f[0])[1].lower() in _MEDIA_EXTENSIONS}
        return bool(media) and 2 * len(self.unknown(media)) <= len(media)


class _Once:
    """The observer and the listing both notice a new file; the slower one is not passed on."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rounds: list[dict[str, tuple[str, tuple[int, int] | None]]] = [{}, {}, {}]

    def next_round(self) -> None:
        with self._lock:
            # Keep a pending change covered even if scans run faster than
            # a delayed Windows rename notification.
            keep = max(2, int(2 / _FOLDER_CHECK_SECONDS) + 1)
            self._rounds = [{}, *self._rounds[:keep]]

    def forget(self, name: str) -> None:
        with self._lock:
            for told in self._rounds:
                told.pop(unicodedata.normalize("NFC", os.path.normcase(name)), None)

    def first(self, name: str, source: str, version: tuple[int, int] | None = None) -> bool:
        name = unicodedata.normalize("NFC", os.path.normcase(name))
        with self._lock:
            for told in self._rounds:
                previous = told.get(name)
                if previous and previous[0] != source and (version is None or previous[1] == version):
                    return False
            self._rounds[0][name] = (source, version)
            return True


def _is_inside(folder: str, path: bytes | str) -> bool:
    """Match moves into the watched directory itself, including via an alias."""
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if not path:
        return False
    # Compare directories so a moved symlink to a media file is treated like
    # a created one. Resolve aliases before normalizing macOS Unicode names.
    try:
        parent = os.path.realpath(os.path.dirname(os.path.abspath(path)))
        watched = os.path.realpath(folder)
    except (OSError, ValueError):
        return False
    try:
        return same_existing_file(parent, watched)
    except (OSError, ValueError):
        # Preserve matching for pending paths that the filesystem cannot identify.
        return unicodedata.normalize("NFC", path_key(parent)) == unicodedata.normalize("NFC", path_key(watched))


def is_available() -> bool:
    try:
        import watchdog  # type: ignore[import-untyped] # noqa: F401
    except ImportError:
        return False
    return True


def availability_reason() -> str:
    if is_available():
        return ""
    return "watchdog Python package not installed"


class FolderWatcher:
    """One-folder daemon watcher.

    Pass an ``on_new_file(path)`` callback that the App's main
    thread will receive via the existing event queue. The callback
    is invoked from a watchdog worker thread, so callers must
    push to a Tk-safe queue rather than touch widgets directly.
    """

    def __init__(
        self,
        folder: str,
        on_new_file: Callable[[str], None],
        *,
        on_error: Callable[[str, BaseException], None] | None = None,
        on_lost: Callable[[], None] | None = None,
        on_replaced: Callable[[int], None] | None = None,
    ) -> None:
        """``on_error(path, exc)`` is invoked when ``on_new_file``
        raises. Audit A8: without this hook a failing enqueue
        silently dropped the file. Default is None (log only) so
        existing callers keep working unchanged.

        ``on_lost()`` is called from the watcher's own thread when the
        folder goes away; it is watched again once it returns. A folder
        that gives no change notifications is only looked at every few
        seconds.

        ``on_replaced(n)`` is called from that thread too, when another folder
        (a different stick, a new folder of the same name) or one that was missing
        at the start turns up at the path with ``n`` media files in it, which are
        not reported."""
        self.folder = folder
        self.on_new_file = on_new_file
        self.on_error = on_error
        self.on_lost = on_lost
        self.on_replaced = on_replaced
        self.on_vacant: Callable[[str], None] | None = None
        self._stopped = threading.Event()
        self._observer: Any = None
        self._thread: threading.Thread | None = None
        # RLock — start() calls self.stop() inside its critical section
        # to tear down a prior observer. With a plain Lock that re-acquire
        # deadlocks; RLock lets the same thread re-enter.
        self._lock = threading.RLock()

    def start(self) -> None:
        if not is_available():
            raise RuntimeError(availability_reason())
        from watchdog.events import FileSystemEventHandler  # type: ignore[import-untyped]
        from watchdog.observers import Observer  # type: ignore[import-untyped]

        cb = self.on_new_file
        err_cb = self.on_error
        folder = self.folder
        once = _Once()

        class _Handler(FileSystemEventHandler):
            def _dispatch(self, path: bytes | str) -> None:
                if isinstance(path, bytes):
                    path = path.decode("utf-8", "replace")
                if not path or not is_media_file(path):
                    return
                skipped = watch_skip_reason(path)
                if skipped:
                    logger.info("Watched folder: skipped %s (%s)", path, skipped)
                    return
                try:
                    cb(path)
                except Exception as e:  # noqa: BLE001
                    logger.exception("Watcher callback raised on %s", path)
                    # Audit A8: surface to the App so the user sees
                    # "watcher dropped X.mp3" instead of silent loss.
                    if err_cb is not None:
                        try:
                            err_cb(path, e)
                        except Exception:  # noqa: BLE001
                            logger.exception(
                                "Watcher on_error hook itself raised "
                                "(path=%s)", path,
                            )

            def _event(self, path: bytes | str) -> None:
                try:
                    version = _version(os.stat(path))
                except (OSError, ValueError):
                    version = None
                if once.first(os.path.basename(os.fsdecode(path)), "event", version):
                    self._dispatch(path)

            def on_created(self, event):  # noqa: N805
                if event.is_directory:
                    return
                self._event(event.src_path)

            def on_moved(self, event):  # noqa: N805
                # A file dragged into the folder — or a downloader's
                # ".part" -> final-name rename — arrives as a MOVED event,
                # not a create (Windows FILE_ACTION_RENAMED_NEW_NAME;
                # Linux IN_MOVED_TO). Handling only on_created meant the
                # headline "drop a media file here" flow silently did
                # nothing for a same-volume move (Explorer's default drag).
                if event.is_directory:
                    return
                dest = getattr(event, "dest_path", "")
                if _is_inside(folder, dest):
                    self._event(dest)

        def _attach() -> Any:
            observer = Observer()
            try:
                observer.schedule(handler, folder, recursive=False)
                observer.daemon = True
                observer.start()
            except Exception:
                self._shut_down(observer)
                raise
            return observer

        handler = _Handler()
        with self._lock:
            self.stop()
            stopped = self._stopped = threading.Event()
            identity = _folder_identity(folder)
            # A folder that is not there yet is attached by the thread below.
            if identity is not None:
                try:
                    self._observer = _attach()
                except Exception as e:  # noqa: BLE001 - each system has its own; the listing still works
                    logger.warning("No change notifications for the watched folder: %s", e)
                logger.info("FolderWatcher started for %s", folder)
        self._thread = threading.Thread(
            target=self._follow_folder,
            args=(_attach, handler._dispatch, identity, stopped, once),
            name="folder-watcher-check", daemon=True,
        )
        self._thread.start()

    def _follow_folder(
        self, attach: Callable[[], Any], report: Callable[[str], None], identity: tuple[int, int] | None,
        stopped: threading.Event, once: _Once,
    ) -> None:
        """Look at the folder every few seconds, beside the observer.

        The observer says nothing when the folder goes away, and many network and shared
        folders give no change notification at all. So a new name that no event reported is
        reported from here, and a folder that comes back is compared with what was in it.
        """
        missing_at_start = identity is None
        seen: list[_Contents] = []
        here: _Contents | None = None  # None until this visit's first listing
        before: dict[str, tuple[int, int]] = {}
        samples: dict[str, str] = {}
        changed: dict[str, float] = {}
        last_scan = time.monotonic()
        waiting: set[str] = set()  # new in it; the event gets one round to come first
        failures = 0  # of the observer in a row
        attached = next_try = time.monotonic()
        wait = 0.0
        renumbered = 0  # looks in a row that found another number, the folder never away
        while not stopped.wait(wait):
            wait = _FOLDER_CHECK_SECONDS
            once.next_round()
            now = _folder_identity(self.folder)
            if now is not None and identity is not None:
                renumbered = renumbered + 1 if now != identity else 0 if renumbered < 5 else renumbered
            if renumbered >= 5 and now is not None:
                # Nobody replaces a folder at five looks in a row. The share numbers it anew and
                # answers the second look below from its memory.
                now = identity
            elif now is not None and identity is not None and now != identity:
                # Check numbering within this poll. Consecutive polls may
                # each have found a different, stable replacement.
                check = _folder_identity(self.folder)
                if check != now:
                    now = identity if check is not None else None
            with self._lock:
                if stopped.is_set():
                    return
                obs = self._observer
                dead = obs is not None and not all(e.is_alive() for e in getattr(obs, "emitters", ()))
                if dead or now != identity:
                    self._observer = None
                else:
                    obs = None
            if obs is not None:
                self._shut_down(obs)
            if now != identity:
                here, waiting, failures, next_try = None, set(), 0, 0.0
                identity = now
                if now is None:
                    logger.warning("Watched folder went away: %s", self.folder)
                    if self.on_lost is not None and not stopped.is_set():
                        try:
                            self.on_lost()
                        except Exception:  # noqa: BLE001
                            logger.exception("Watcher on_lost hook raised")
            elif dead:
                # Once is a short network fault; a folder without notifications fails each time.
                failures = 1 if time.monotonic() - attached > 60 else failures + 1
                next_try = time.monotonic() + (0 if failures == 1 else _retry_delay(failures))
                logger.log(logging.WARNING if failures == 1 else logging.DEBUG,
                           "The change notifications of the watched folder stopped: %s", self.folder)
            if now is None:
                continue
            if self._observer is None and time.monotonic() >= next_try:
                try:
                    new = attach()
                except Exception as e:  # noqa: BLE001
                    failures += 1
                    next_try = time.monotonic() + _retry_delay(failures)
                    logger.debug("No change notifications for the watched folder: %s", e)
                else:
                    attached = time.monotonic()
                    with self._lock:
                        if not stopped.is_set():
                            self._observer, new = new, None
                    if new is not None:
                        self._shut_down(new)
                        return
            versions: dict[str, tuple[int, int]] = {}
            found = _listing(self.folder, versions, before if here else None)
            if found is None:
                continue
            names = {name for name, _size, _mtime in found}
            # Sample only new or changing candidates. The first timestamp
            # change of an old file establishes a baseline (it may be a touch).
            from .media_audio import content_sample

            rewritten = set()
            if here is None:
                samples.clear()
            for gone in samples.keys() - versions.keys():
                del samples[gone]
            for name, _size, stamp in found:
                if os.path.splitext(name)[1].lower() not in _MEDIA_EXTENSIONS:
                    continue
                if here is None or (before.get(name) == versions[name]
                                    and stamp in here._times.get((name, _size), ())):
                    continue
                previous = samples.get(name)
                if stopped.is_set():
                    return
                sample = ""
                path = os.path.join(self.folder, name)
                try:
                    info = os.lstat(path)
                    # Skip reparse points, offline files and cloud recall.
                    if (stat.S_ISREG(info.st_mode) and info.st_mtime_ns == stamp
                            and not getattr(info, "st_file_attributes", 0) & 0x441400):
                        sample = content_sample(path)
                except OSError:
                    pass
                if previous is not None and before.get(name) == versions[name] and (not sample or previous != sample):
                    rewritten.add(name)
                samples[name] = sample
            if here is None:
                changed.clear()
                key = _volume_key(now)
                here = (next((c for c in seen if key is not None and c.key == key), None)
                        or next((c for c in reversed(seen) if c.mostly_holds(found)), None))
                if here is None:
                    # The first look, or another stick or share at this path: nobody asked
                    # for what is on it already.
                    here = _Contents()
                    seen.append(here)
                    del seen[:-16]  # Bound disconnected volume snapshots.
                    due: set[str] = set()
                    if len(seen) > 1 or missing_at_start:
                        left_out = sum(is_media_file(os.path.join(self.folder, name)) for name in names)
                        logger.info("A folder turned up at the watched path; %d media file(s) in it were not queued",
                                    left_out)
                        if left_out and self.on_replaced is not None and not stopped.is_set():
                            try:
                                self.on_replaced(left_out)
                            except Exception:  # noqa: BLE001
                                logger.exception("Watcher on_replaced hook raised")
                else:
                    due = here.unknown(found)
                here.key = key
                waiting = set()
            else:
                # A rewrite also retires the queue's (size, identity) key.
                for gone in (before.keys() - versions.keys()) | rewritten:
                    once.forget(gone)
                    if self.on_vacant is not None:
                        self.on_vacant(os.path.join(self.folder, gone))
                unreadable = versions.keys() - names
                due = waiting & names
                # A confirmed vacancy ends the old recording, even on FAT.
                waiting = (names - before.keys()) | (waiting & unreadable)
                if unreadable:
                    found.update((name, size, stamp) for (name, size), times in here._times.items()
                                 if name in unreadable for stamp in times)
                # A paused copy may already have passed the app's stability
                # checks. Coalesce rapid scans and let the app check again.
                for name in names & before.keys():
                    if versions[name] != before[name] or name in rewritten:
                        changed.pop(name, None)
                        if name not in due and once.first(name, "listing", versions[name]):
                            changed[name] = last_scan
            last_scan = time.monotonic()
            for name, since in list(changed.items()):
                if name not in names or last_scan - since >= 2:
                    del changed[name]
                    if name in names and not stopped.is_set():
                        report(os.path.join(self.folder, name))
            here.add(found)
            before = versions
            for name in sorted(due):
                if stopped.is_set():
                    return
                if once.first(name, "listing", versions[name]):
                    report(os.path.join(self.folder, name))

    def stop(self) -> None:
        with self._lock:
            self._stopped.set()
            obs = self._observer
            self._observer = None
        if obs is None:
            return
        self._shut_down(obs)
        logger.info("FolderWatcher stopped")

    @staticmethod
    def _shut_down(obs: Any) -> None:
        try:
            obs.stop()
            obs.join(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass

    def is_running(self) -> bool:
        with self._lock:
            thread = self._thread
            return thread is not None and thread.is_alive() and not self._stopped.is_set()

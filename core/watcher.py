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
import threading
import unicodedata
from typing import Any, Callable

from .burn_subs import is_burn_temp, is_own_output, is_reserved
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
    """True for a yt-dlp part file that is not the finished download."""
    return bool(_YTDLP_PART_RE.search(os.path.basename(path)))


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
    if is_burn_temp(path):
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
_probe_cache: dict[tuple[str, int, int], bool] = {}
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
# ffprobe's length answers per file version (path, size, mtime_ns); None = no length.
_duration_cache: dict[tuple[str, int, int], float | None] = {}
# Probes run on worker threads; two finishing together must not evict and insert at once.
_duration_lock = threading.Lock()


def _file_key(path: str) -> tuple[str, int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (path, st.st_size, st.st_mtime_ns)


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
    if is_burn_temp(path):
        return "a subtitle burn's temporary file"
    if is_reserved(path):
        return "the placeholder of a subtitled video being made"
    if is_own_output(path):
        return "a subtitled video this app just made"
    return ""


def _listing(folder: str) -> set[tuple[str, int, int]] | None:
    """``(name, size, mtime_ns)`` of the files in ``folder``; None when it cannot be listed."""
    found: set[tuple[str, int, int]] = set()
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_file():
                        st = entry.stat()
                        found.add((entry.name, st.st_size, st.st_mtime_ns))
                except OSError:
                    continue
    except (OSError, ValueError):
        return None
    return found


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
    ) -> None:
        """``on_error(path, exc)`` is invoked when ``on_new_file``
        raises. Audit A8: without this hook a failing enqueue
        silently dropped the file. Default is None (log only) so
        existing callers keep working unchanged.

        ``on_lost()`` is called from the watcher's own thread when the
        folder goes away; it is watched again once it returns."""
        self.folder = folder
        self.on_new_file = on_new_file
        self.on_error = on_error
        self.on_lost = on_lost
        self._stopped = threading.Event()
        self._observer: Any = None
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
                if is_download_intermediate(path):
                    logger.info("Watched folder: skipped %s (a yt-dlp part file)", path)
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

            def on_created(self, event):  # noqa: N805
                if event.is_directory:
                    return
                self._dispatch(event.src_path)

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
                    self._dispatch(dest)

        def _attach() -> Any:
            observer = Observer()
            observer.schedule(handler, folder, recursive=False)
            observer.daemon = True
            observer.start()
            return observer

        handler = _Handler()
        with self._lock:
            self.stop()
            stopped = self._stopped = threading.Event()
            identity = _folder_identity(folder)
            # A folder that is not there yet is attached by the thread below.
            if identity is not None:
                self._observer = _attach()
                logger.info("FolderWatcher started for %s", folder)
        threading.Thread(
            target=self._follow_folder,
            args=(_attach, handler._dispatch, identity, stopped),
            name="folder-watcher-check", daemon=True,
        ).start()

    def _follow_folder(
        self, attach: Callable[[], Any], report: Callable[[str], None], identity: tuple[int, int] | None,
        stopped: threading.Event,
    ) -> None:
        """Re-attach after the folder was away. The observer reports nothing:
        its reading thread ends (Windows) or keeps watching the removed folder.
        Files that are new since the folder was last seen are reported then."""
        # Every file version ever seen here; None until the folder was listed once.
        known: set[tuple[str, int, int]] | None = None
        returned = False
        wait = 0.0
        while not stopped.wait(wait):
            wait = _FOLDER_CHECK_SECONDS
            now = _folder_identity(self.folder)
            with self._lock:
                if stopped.is_set():
                    return
                obs = self._observer
                lost = obs is not None and (
                    now != identity
                    or not all(e.is_alive() for e in getattr(obs, "emitters", ()))
                )
                if lost:
                    self._observer = None
            if lost:
                self._shut_down(obs)
                logger.warning("Watched folder went away: %s", self.folder)
                if self.on_lost is not None and not stopped.is_set():
                    try:
                        self.on_lost()
                    except Exception:  # noqa: BLE001
                        logger.exception("Watcher on_lost hook raised")
                continue
            if obs is not None:
                found = _listing(self.folder)
                if found is None:
                    continue
                if returned and known is not None:
                    for name, _size, _mtime in sorted(found - known):
                        if stopped.is_set():
                            return
                        report(os.path.join(self.folder, name))
                returned = False
                known = found if known is None else known | found
                continue
            if now is None:
                continue
            try:
                new = attach()
            except Exception as e:  # noqa: BLE001
                logger.debug("Watched folder not ready yet: %s", e)
                continue
            with self._lock:
                if not stopped.is_set():
                    self._observer, identity, new = new, now, None
            if new is None:
                returned = True
                wait = 0.0  # list it now
                logger.info("FolderWatcher started again for %s", self.folder)
            else:
                self._shut_down(new)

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
            obs = self._observer
        return obs is not None and getattr(obs, "is_alive", lambda: False)()

"""yt-dlp download service.

Builds yt-dlp argv lists, runs them in a daemon thread, and posts events on
``app.download_events``. The Tk side drains the events on its main loop.

The two pure helpers, :func:`build_subtitle_command` and
:func:`build_download_command`, are exposed at module level for unit testing.
They take a task object and a "tools" descriptor and return a complete argv.
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import weakref
import urllib.error
import urllib.request
from collections.abc import Container, Iterator
from concurrent.futures import Future

from core import distribution, download_guard, offline
from core.keep_awake import keep_awake
from core._proc import kill_download_tree, new_session_kwargs
from core.download_guard import DownloadRefused
from core.js_runtime import (
    mentions_missing_js_runtime,
    missing_js_runtime_hint,
    yt_dlp_js_args,
)

logger = logging.getLogger(__name__)


def _name_key(stem: str) -> str:
    """A file name reduced to letters, marks and digits, case folded, so the
    name yt-dlp announced matches the file on disk despite a replaced
    character (U+FFFD for an apostrophe) or different quote marks."""
    folded = unicodedata.normalize("NFC", unicodedata.normalize("NFD", stem).casefold())
    key = "".join(ch for ch in folded if unicodedata.category(ch)[0] in "LNM")
    # Keep replacement tolerance for ordinary titles, but distinguish
    # symbol-only titles so an empty key cannot claim an unrelated file.
    return key or "".join(ch for ch in folded
                          if unicodedata.category(ch)[0] in "SP" and ch != "\ufffd")


def _warn_no_link(app: "App", text: str = "") -> None:
    """The link box is empty: name the box as the form does. ``text`` replaces "paste a link"
    where the box takes none."""
    from tkinter import messagebox

    messagebox.showwarning(pgettext("download form", "Video link"),
                           text or _("Paste a video link above to load its formats"), parent=app)


def _chosen_folder(app: "App") -> str:
    """The folder of the form as an absolute path; "" after telling the person what is wrong."""
    from tkinter import messagebox

    typed = app.download_folder_var.get().strip()
    if not typed:
        messagebox.showwarning(_("Missing folder"), _("Select a download folder first."), parent=app)
        return ""
    try:
        folder = typed_folder(typed)
    except OSError as error:
        _warn_folder(app, typed, error)
        return ""
    if folder != typed:
        app.download_folder_var.set(folder)  # "~" and variables: show where the files go
    return folder


def _warn_folder(app: "App", folder: str, error: OSError) -> None:
    from tkinter import messagebox

    messagebox.showwarning(
        _("Folder unavailable"),
        _("Cannot create or write the download folder:\n{folder}\n\n{error}", folder=folder, error=error),
        parent=app,
    )


def _may_go_online(app: object, what: str) -> bool:
    """Work offline: the App asks to turn it off; without that hook, refuse."""
    ensure = getattr(app, "ensure_online", None)
    if callable(ensure):
        return bool(ensure(what))
    if offline.is_offline():
        offline.refused(what[:1].lower() + what[1:])
        return False
    return True


def _app_attr(app: object, name: str, default: Any = None) -> Any:
    """Read an optional attribute without triggering tkinter.Misc.__getattr__ on a Tk-less App."""
    state = getattr(app, "__dict__", None)
    if isinstance(state, dict):
        if name in state:
            return state[name]
        if "tk" not in state and any(
            cls.__module__ == "tkinter" and cls.__name__ == "Misc" for cls in type(app).__mro__
        ):
            return default
    return getattr(app, name, default)


def _make_subbed_video_requested(app: object) -> bool:
    """True when the Download tab's "Make subtitled video" box is ticked."""
    # The instance dict: getattr of a missing name on a Tk-less App recurses.
    var = getattr(app, "__dict__", {}).get("make_subbed_video_var")
    try:
        return bool(var.get()) if var is not None else False
    except Exception:  # noqa: BLE001 - a torn-down Tk variable
        return False


def _reap_process(proc: "subprocess.Popen | None") -> None:
    """Close a download process's stdout pipe and reap it. Never raises.

    Safety net for _run_task: on the normal path the phase already
    wait()ed and nulled task.process, but if an exception is raised while
    iterating stdout the Popen would otherwise be dropped un-wait()ed —
    leaving a defunct child and an open OS pipe handle until GC. Here we
    close the pipe and, if the child (yt-dlp + its ffmpeg) is still alive,
    kill the whole tree before waiting.
    """
    if proc is None:
        return
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        if proc.poll() is None:
            kill_download_tree(proc, children_first=True)
        proc.wait(timeout=2)
    except Exception:  # noqa: BLE001
        pass
from collections.abc import Callable, Generator, Iterable
from pathlib import Path
from queue import Empty, Full, Queue
from typing import TYPE_CHECKING, Any

from app import desktop_alert
from app.i18n import _, ngettext, pgettext, plain, with_mark
from app.offline_text import english_error
from app.domain.cookies import (
    COOKIE_BROWSERS,
    COOKIE_EXTRACTION_ERROR_RE,
    cookies_blocked_text,
    cookies_failed_before,
    cookies_from_browser_args,
    cookies_unreadable_for_good,
    is_cookie_extraction_error,
    looks_like_login_wall,
    private_cookies_copy,
    remember_cookie_failure,
    strip_cookie_args,
    usable_cookie_value,
)
from app.domain.log_line import about_file, for_details, for_person
from app.domain.languages import automatic_caption_code, subtitle_lang_args, subtitle_lang_patterns
from core import burn_subs, yt_dlp_update
from core.config import save_config, parse_download_rate_limit, validate_download_rate_limit
from core.integrations import smtv as smtv_mod
from core.paths import keeps_file_identity, saved_device, saved_stamp, typed_folder
from core.verified_download import replace_with_retry
from core.watcher import is_download_intermediate

if TYPE_CHECKING:
    from app.app import App
    from app.domain.tasks import VideoDownloadTask
    from core.playlist import Entry


class _RunEvent(tuple):
    """``(kind, task, payload)`` plus the ``_run_generation`` of the run that
    posted it. A plain tuple to every reader (unpacking, equality); the poll
    reads ``generation`` to drop a terminal event that a newer run of the
    same task has superseded (``DownloadService._dispatch_event``).
    """

    generation: int | None
    output_paths: list[str] | None = None

    def __new__(cls, kind: str, task: Any, payload: Any, generation: int | None) -> "_RunEvent":
        self = super().__new__(cls, (kind, task, payload))
        self.generation = generation
        return self


def _finalize_owned_process(task: Any, generation: int) -> None:
    """Reap/clear ``task.process`` only if it still belongs to this run.

    A pause+resume reuses the same task object, bumps ``_run_generation``
    and installs a fresh Popen in ``task.process`` for the resumed run. So
    the generation check and the ``task.process`` read must be a
    read-then-validate pair over the SAME captured value: checking the
    generation first and *then* reading ``task.process`` leaves a window
    between the two steps in which a resume can bump the generation and
    assign its new Popen, after which the stale run would tree-kill the
    FRESH process and null the slot out from under the resume (which then
    dies silently while its row still reads "running"). Capture the slot
    first, re-verify the generation against the captured run, and require
    the slot to still hold that exact Popen. The final check after the
    (blocking) reap is what stops the null from landing on a process a
    resume installed while we were waiting.
    """
    proc = getattr(task, "process", None)
    if getattr(task, "_run_generation", generation) != generation:
        return
    if getattr(task, "process", None) is not proc:
        return
    _reap_process(proc)
    if getattr(task, "process", None) is proc:
        task.process = None


def _is_smtv_task(task: "VideoDownloadTask") -> bool:
    info = task.format_info or {}
    for key in ("audio", "video"):
        sub = info.get(key)
        if isinstance(sub, dict) and sub.get("kind") == "smtv":
            return True
    return False


def _smtv_basename_from_url(url: str) -> str | None:
    """Extract the filename the CDN encoded in ?file=… ."""
    import urllib.parse as _up
    parsed = _up.urlparse(url)
    files = _up.parse_qs(parsed.query).get("file") or []
    if not files:
        return None
    return os.path.basename(files[0])


# Audio taken out of an SMTV video (smtv.AUDIO_FROM_VIDEO), per Download-tab output:
# (extension, ffmpeg codec + muxer args). The source sound is AAC, so m4a/aac copy it.
_SMTV_AUDIO_OUTPUTS: dict[str, tuple[str, list[str]]] = {
    "mp3": (".mp3", ["-c:a", "libmp3lame", "-q:a", "2", "-f", "mp3"]),
    "m4a": (".m4a", ["-c:a", "copy", "-f", "ipod"]),
    "aac": (".aac", ["-c:a", "copy", "-f", "adts"]),
    "opus": (".opus", ["-c:a", "libopus", "-b:a", "96k", "-f", "opus"]),
    "flac": (".flac", ["-c:a", "flac", "-f", "flac"]),
    "wav": (".wav", ["-c:a", "pcm_s16le", "-f", "wav"]),
}
# The quality tag the CDN appends to a video name ("...-p1-2m.mp4", "-700k", "-1080p").
_SMTV_QUALITY_SUFFIX_RE = re.compile(r"-(?:\d+(?:\.\d+)?[km]|\d{3,4}p|max)$", re.IGNORECASE)


def _smtv_audio_output(output: object) -> tuple[str, list[str]]:
    """Extension and ffmpeg args for the chosen audio output; mp3 for anything unknown."""
    ext, args = _SMTV_AUDIO_OUTPUTS.get(str(output or "").lower(), _SMTV_AUDIO_OUTPUTS["mp3"])
    return ext, list(args)


def _smtv_ffmpeg() -> str:
    """The ffmpeg that takes the sound out of an SMTV video (bundled, else PATH)."""
    from core.paths import bundled_binary

    return bundled_binary("ffmpeg")


def _smtv_ffmpeg_available() -> bool:
    exe = _smtv_ffmpeg()
    return os.path.isfile(exe) or shutil.which(exe) is not None


def _smtv_audio_stem(video_basename: str) -> str:
    """The audio file's name stem: the video's, without its quality tag."""
    stem = os.path.splitext(video_basename)[0]
    return _SMTV_QUALITY_SUFFIX_RE.sub("", stem) or stem


@contextlib.contextmanager
def _download_temp(payload: str, suffix: str, folder: str | None = None) -> Iterator[str]:
    """Keep a replacement even if it arrives during failed publication or rendering."""
    from core.convert import _retire_unchanged

    fd, path = tempfile.mkstemp(suffix=suffix, dir=folder)
    owned = None
    try:
        with os.fdopen(fd, "wb") as stream:
            try:
                stream.write(payload.encode("utf-8"))
                stream.flush()
            finally:
                owned = os.fstat(stream.fileno())
        if not _unchanged_file(path, owned):
            raise OSError("Download temporary file changed")
        yield path
    finally:
        with contextlib.suppress(OSError):
            if owned is not None and _unchanged_file(path, owned):
                _retire_unchanged(path, owned)


def _content_length_or_none(resp: Any) -> int | None:
    raw = resp.headers.get("Content-Length") if resp.headers else None
    if not raw:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# --- timecode helpers (v1.0.3 — optional --download-sections slice) ------------

_MAX_TIMECODE_SECONDS = 86_400.0  # 24h sanity cap


def _parse_timecode(raw: str | None) -> float | None:
    """Parse a user-typed timecode into seconds.

    Accepted shapes (whitespace-tolerant):

      * ``H:MM:SS[.ms]`` — e.g. ``"1:23:45"``, ``"0:00:51"``
      * ``MM:SS[.ms]``   — e.g. ``"5:30"``, ``"1:25.5"``
      * ``SS[.ms]``      — e.g. ``"90"``, ``"7.25"``

    Returns ``None`` for ``None``, empty string, pure whitespace,
    negative values, values above the 24-hour sanity cap, or any
    string the parser can't make sense of. Live editing tolerates these;
    submission must validate nonblank input separately.
    """
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    parts = s.split(":")
    if len(parts) > 3:
        return None
    # A strict shape check, not just float(): float() also accepts
    # digit-group separators ("1_000" -> 1000.0) and an explicit "+"
    # sign, which are garbled input here, not a timecode.
    if not all(re.fullmatch(r"\d+(?:\.\d+)?", p.strip()) for p in parts):
        return None
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    # copysign: "-0" parses to -0.0, which is not < 0 yet is a negative input.
    if any(n < 0 or math.copysign(1.0, n) < 0 for n in nums):
        return None
    # Reject sub-positions >= 60 in MM:SS / H:MM:SS shapes — that
    # would normally be a typo. SS-only is allowed to exceed 60
    # because the user might legitimately type "90" for 90 seconds.
    if len(nums) >= 2:
        if any(n >= 60 for n in nums[1:]):
            return None
    if len(parts) == 3:
        h, m, sec = nums
        total = h * 3600 + m * 60 + sec
    elif len(parts) == 2:
        m, sec = nums
        total = m * 60 + sec
    else:
        total = nums[0]
    if not math.isfinite(total):
        # float("nan") parses fine yet compares false to every bound, so
        # without this it slipped past both range checks: int(nan) then
        # raised ValueError out of the enqueue badge / --download-sections
        # builder when a user typed "nan" in a Start/End field. (An "inf"
        # input already fails the cap check; rejected here too.)
        return None
    if total < 0 or total > _MAX_TIMECODE_SECONDS:
        return None
    return total


def caption_shortcut_allowed(app: object) -> bool:
    """A whole caption track cannot produce a clip or a subtitled video."""
    if _make_subbed_video_requested(app):
        return False
    for name in ("download_start_time_var", "download_end_time_var"):
        var = getattr(app, "__dict__", {}).get(name)
        raw = var.get() if var is not None else ""
        # Leave malformed bounds to the ordinary Download form's validation.
        if raw and raw.strip() and _parse_timecode(raw) != 0:
            return False
    return True


def _parse_time_range(start_raw: str | None, end_raw: str | None) -> tuple[float | None, float | None]:
    """Validate committed bounds without changing the user's entry text.

    Zero means unset, as both Transcribe-tab fields default to 0:00:00: a start
    of zero is the file's start, an end of zero runs to the file's end.
    """
    start = _parse_timecode(start_raw)
    end = _parse_timecode(end_raw)
    if start_raw and start_raw.strip() and start is None:
        raise ValueError(_("Invalid start time."))
    if end_raw and end_raw.strip() and end is None:
        raise ValueError(_("Invalid end time."))
    start = start or None
    end = end or None
    if start is not None and end is not None and end <= start:
        raise ValueError(_("End time must be after start time."))
    return start, end


def _fmt_timecode(seconds: float) -> str:
    """Format seconds back into yt-dlp's preferred ``H:MM:SS.SS``."""
    if seconds < 0:
        seconds = 0.0
    # Round to centiseconds FIRST so a value like 90.999 carries into the
    # integer part (-> 91) instead of leaving total=90 with frac="1.00",
    # which appended a bogus digit ("0:01:301"). After rounding, frac is
    # always < 1.00 so the suffix can never overflow the seconds field.
    seconds = round(seconds, 2)
    total = int(seconds)
    frac = round(seconds - total, 2)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    base = f"{hours}:{minutes:02d}:{secs:02d}"
    # Preserve sub-second precision only when the user supplied any —
    # avoids polluting argv with .00 for whole-second inputs.
    if frac > 0:
        # 2-decimal fractional, drop trailing zeros + dot.
        suffix = f"{frac:.2f}".lstrip("0").rstrip("0").rstrip(".")
        if suffix:
            base = f"{base}{suffix}"
    return base


def _download_sections_arg(
    start: float | None, end: float | None
) -> str | None:
    """Build the ``--download-sections`` value, or ``None`` if both bounds unset."""
    if start is None and end is None:
        return None
    # A nonsensical end <= start (fat-fingered, or end slider dragged below
    # start) would make yt-dlp's "*start-end" download nothing/error — drop
    # the end so it degrades to "from start to the end of the video".
    if start is not None and end is not None and end <= start:
        end = None
    start_str = _fmt_timecode(start) if start is not None else ""
    end_str = _fmt_timecode(end) if end is not None else ""
    return f"*{start_str}-{end_str}"


def _section_name_suffix(sections_arg: str | None) -> str:
    """File-name tag for a time-range download, e.g. ``" (clip 0.00.51-0.01.25)"``.

    Without it a range download got the same name as the full video: a
    re-run in the same folder saw "has already been downloaded" and
    reported the OLD full file as the slice. Colons are not allowed in
    Windows file names, so they become dots.
    """
    if not sections_arg:
        return ""
    start, _sep, end = sections_arg.lstrip("*").partition("-")
    start = start.replace(":", ".") or "0"
    end = end.replace(":", ".") or "end"
    return f" (clip {start}-{end})"


# A page title can be hundreds of characters (a Facebook post's whole text), and a file name over
# NTFS's 255 UTF-16 units fails with [Errno 22]. The title part of every output template is cut
# with yt-dlp's own "%(title).<N>B" (N UTF-8 bytes: at least as many as the UTF-16 units, and
# yt-dlp's filename sanitising only swaps one character for one). N leaves room for what is added
# after the title: " (9999)", ".f<format id>", the extension, ".part-Frag12345", ".zh-Hans-CN.vtt".
_MAX_NAME_UNITS = 255
_MAX_PATH_UNITS = 259  # MAX_PATH (260) without the terminating NUL, when Windows long paths are off
_NAME_SUFFIX_RESERVE = 64
_MIN_TITLE_BYTES = 40


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def title_byte_budget(folder: str, extra: str = "", *, windows: bool | None = None) -> int:
    """How many UTF-8 bytes of the title a file name in *folder* may use.

    *extra* is fixed text that follows the title in the name (the clip tag of a time-range
    download). On Windows the whole path must stay under MAX_PATH too, so a deep folder leaves
    less room; the result never drops below a short, still readable title."""
    if windows is None:
        windows = sys.platform == "win32"
    size = _utf16_len if windows else (lambda s: len(s.encode("utf-8", "surrogatepass")))
    room = _MAX_NAME_UNITS - _NAME_SUFFIX_RESERVE - size(extra)
    if windows:
        stem_room = _MAX_PATH_UNITS - (_utf16_len((folder or "").rstrip("\\/")) + 1)
        room = min(room, stem_room - _NAME_SUFFIX_RESERVE - size(extra))
    return max(_MIN_TITLE_BYTES, room)


def title_template(folder: str, extra: str = "") -> str:
    """The title field of an output template: ``%(title).<N>B``."""
    return f"%(title).{title_byte_budget(folder, extra)}B"


def trim_title(title: str, budget: int) -> str:
    """*title* as ``%(title).<budget>B`` leaves it (cut at a character boundary)."""
    return title.encode("utf-8", "surrogatepass")[:budget].decode("utf-8", "ignore")


def _is_nonempty_file(path: str) -> bool:
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


_LOGIN_PHRASES = (
    "login", "log in", "sign in", "sign-in", "cookies",
    "private video", "members-only", "age-restrict",
    "age restrict", "this video is private", "confirm your age",
)


def _mentions_login(low: str) -> bool:
    """Specific phrases only: bare "age"/"account" matched unrelated errors ("storage", "page")."""
    return any(k in low for k in _LOGIN_PHRASES)


_PATH_TOO_LONG_CUES = (
    "errno 22", "invalid argument", "name too long", "errno 36", "path too long", "winerror 206",
)
_NOT_WRITABLE_CUES = ("permission denied", "errno 13", "access is denied")
# yt-dlp's own words for a connection that failed, beyond those of the model downloader.
_NO_CONNECTION_CUES = (
    "transporterror", "failed to establish a new connection", "failed to resolve", "urlopen error", "incompleteread",
    "remote end closed connection",
)
_DISK_FULL_CUES = ("no space left on device", "not enough space on the disk", "the disk is full")


def classify_download_error(text: str) -> str:
    """The closed class of a failed video download for the usage statistics; the text itself is never sent."""
    from app.dialogs.model_download import classify_model_download_error

    low = text.lower()
    if mentions_missing_js_runtime(text):
        return "js_runtime_missing"
    if any(cue in low for cue in _PATH_TOO_LONG_CUES):
        return "path_too_long"
    if any(cue in low for cue in _NOT_WRITABLE_CUES):
        return "not_writable"
    if any(cue in low for cue in _DISK_FULL_CUES):
        return "disk_full"
    if is_cookie_extraction_error(text):
        return "cookies_unreadable"
    if looks_like_login_wall(text) or _mentions_login(low):
        return "login_required"
    if yt_dlp_update.looks_outdated(text):
        return "extractor_outdated"
    error_class = classify_model_download_error(text)
    if error_class == "unknown" and any(cue in low for cue in _NO_CONNECTION_CUES):
        return "network"
    return error_class


def _report_download_failure(app: Any, task: Any, error_class: str) -> None:
    """One anonymous usage row for a video that failed to download (captions-only jobs are not videos)."""
    if getattr(task, "caption_only", False) or getattr(task, "_download_refused", False):
        return
    from core import stats

    stats.post_download_failure(getattr(app, "app_config", {}), "video_download_error", error_class)


def file_system_hint(low: str) -> str:
    """Plain words for a yt-dlp error that is the file system's, not the site's ("" when it is not).

    *low* is the lower-cased error line. A name or path that is too long reaches yt-dlp as
    ``[Errno 22] Invalid argument`` on Windows and ``[Errno 36] File name too long`` elsewhere."""
    if any(k in low for k in _PATH_TOO_LONG_CUES):
        return _("The file name or folder path is too long. Choose a shorter download folder and try again.")
    if any(k in low for k in _NOT_WRITABLE_CUES):
        return _("The app is not allowed to write there. Choose another download folder and try again.")
    return ""


def name_key_of_title(title: str, folder: str, extra: str = "") -> str:
    """:func:`_name_key` of the name a download of *title* gets in *folder*, plus *extra*."""
    return _name_key(trim_title(title, title_byte_budget(folder, extra)) + extra)


def _time_range_badge(
    start: float | None, end: float | None
) -> str | None:
    """Short ``MM:SS -> MM:SS`` badge for the Queue row title.

    Mirrors :meth:`VideoDownloadTask.time_range_label` but is exposed
    here so the enqueue path can decorate the title before any task
    instance exists.
    """
    if start is None and end is None:
        return None

    def _fmt(seconds: float | None, *, fallback: str) -> str:
        if seconds is None or not math.isfinite(seconds):
            return fallback
        total = int(seconds)
        hours, rem = divmod(total, 3600)
        minutes, secs = divmod(rem, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{secs:02d}"
        return f"{minutes}:{secs:02d}"

    return f"{_fmt(start, fallback='start')} -> {_fmt(end, fallback='end')}"


# Module-level pure builders (tested in tests/test_download_command.py) ---------


# The cookie helpers live in app.domain.cookies (shared with the format
# lookup, the Download tab and Advanced settings); these names stay for the
# existing callers and tests.
_COOKIE_BROWSERS = COOKIE_BROWSERS
_COOKIE_EXTRACTION_ERROR_RE = COOKIE_EXTRACTION_ERROR_RE
_cookies_from_browser_args = cookies_from_browser_args
_is_cookie_extraction_error = is_cookie_extraction_error


# The frozen yt-dlp.exe ignores PYTHONUTF8/PYTHONIOENCODING (_utf8_subprocess_env)
# and prints in the ANSI code page (cp1252), so characters outside it -- a
# Persian, Russian or CJK title -- became "?" or vanished from the
# "Destination" and "Writing video subtitles to" lines, and the path read back
# named no real file. yt-dlp's own --encoding sets its output encoding.
_YT_DLP_UTF8_ARGS = ("--encoding", "utf-8")
# Leaves out the portable, user and system configuration files of a command-line yt-dlp: a section,
# format or output rule there would silently change what this app asked for.
_YT_DLP_OWN_SETTINGS = ("--ignore-config",)


def build_subtitle_command(
    task: "VideoDownloadTask",
    lang: str,
    *,
    yt_dlp_path: str,
    bin_path: str,
    cookies_from_browser: str | None = None,
    js_runtime_args: list[str] | None = None,
    number: int = 0,
) -> list[str]:
    # ``number``: the video is saved as "Title (N)" (ADR 0019), so its captions carry that name.
    clip_tag = _section_name_suffix(_download_sections_arg(
        getattr(task, "section_start", None), getattr(task, "section_end", None)
    ))
    title = title_template(task.folder, clip_tag) + clip_tag
    stem = f"{title} ({number})" if number > 0 else title
    output = os.path.join(task.folder.replace("%", "%%"), stem + ".%(ext)s")
    manual_only = getattr(task, "captions_first", False)
    sub_langs = subtitle_lang_args(lang) if manual_only else subtitle_lang_patterns(lang)
    command = [yt_dlp_path, *_YT_DLP_OWN_SETTINGS]
    rate = validate_download_rate_limit(getattr(task, "download_rate_limit_kib", 0))
    if rate:
        command.extend(["--limit-rate", str(rate * 1024)])
    if bin_path:
        command += ["--ffmpeg-location", bin_path]
    command += ["--newline", *_YT_DLP_UTF8_ARGS]
    command.extend(js_runtime_args or [])
    command.extend(_cookies_from_browser_args(cookies_from_browser))
    if getattr(task, "caption_only", False) or manual_only:
        # Count actual videos in this fetch, independent of how many tracks
        # each has. Keep normal file announcements and disable simulation.
        command.extend(["--print=video:wts-caption-id:%(id)j", "--no-simulate", "--no-quiet"])
    if clip_tag:
        command.extend(["--sub-format", "vtt/srt"])
    command.extend([
        "--skip-download",
        *([] if manual_only else ["--write-auto-subs"]),
        "--write-subs",
        "--sub-langs",
        sub_langs,
        "--no-playlist",
        "-o",
        output,
        # End-of-options: a pasted "URL" starting with '-' must not be
        # parsed as a yt-dlp flag (e.g. --exec → arbitrary command).
        "--",
        task.url,
    ])
    return command


# Extensions yt-dlp writes for "Writing video subtitles to:" that
# core.convert.parse_to_segments can read (auto-subs are usually .vtt;
# --write-subs can also produce .srt for some sites).
_CONVERTIBLE_SUB_EXTS = (".vtt", ".srt")


def _caption_stage_parent(folder: str, *, windows: bool | None = None) -> str:
    """Keep the public title budget even when the private folder exceeds MAX_PATH."""
    if windows is None:
        windows = sys.platform == "win32"
    if not windows or folder.startswith("\\\\?\\") or _utf16_len(folder) < 160:
        return folder
    if folder.startswith("\\\\"):
        return "\\\\?\\UNC\\" + folder[2:]
    return "\\\\?\\" + folder


def _clip_caption(path: str, start: float | None, end: float | None) -> str | None:
    """Render only the intersecting cues, relative to the media seek point."""
    from core import convert

    fmt = os.path.splitext(path)[1].lower()
    if fmt not in _CONVERTIBLE_SUB_EXTS:
        return None
    left = round(start or 0.0, 2)
    right = round(end, 2) if end is not None else math.inf
    clipped = []
    for cue in convert.parse_to_segments(path):
        begin, finish = max(left, cue["start"]), min(right, cue["end"])
        if finish > begin:
            clipped.append({**cue, "start": begin - left, "end": finish - left})
    if not clipped:
        return None
    return convert.convert_file(path, fmt.lstrip("."), segments=clipped, overwrite=False)


def _unchanged_file(path: str, owned: os.stat_result) -> bool:
    now = os.stat(path, follow_symlinks=False)
    return (os.path.samestat(owned, now) and owned.st_size == now.st_size
            and owned.st_mtime_ns == now.st_mtime_ns)


def _caption_track(task: "VideoDownloadTask", path: str, requested: str) -> tuple[str, str]:
    """Match the actual .<code>.vtt track, including a numbered collision copy."""
    stem = re.sub(r" \(\d+\)$", "", os.path.splitext(os.path.basename(path))[0])
    code = stem.rpartition(".")[2] if "." in stem else ""
    tracks = getattr(task, "caption_langs", None) or {}
    if tracks:
        # Preserve the distinction in subtitle_lang_patterns: en-CA is a
        # region, en-ca can be a translation from Catalan. Unknowns keep speech.
        return code or requested, tracks.get(code, "")
    # Legacy tasks know only the originally requested track's kind.
    if code and code != requested:
        return code, ""
    return code or requested, getattr(task, "caption_kind", "")


def _coverage_problem(segments: list[Any], duration: float | None) -> str:
    """Check the union of cue intervals. Overlapping lines never count twice."""
    if not segments:
        return "no readable cues"
    if duration is None:
        # Some sites omit duration. Still reject large holes in the known timeline.
        duration = max(cue["end"] for cue in segments)
    if not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration <= 0:
        return "unknown timeline"
    end = covered = gap = 0.0
    for cue in sorted(segments, key=lambda c: c["start"]):
        # One stretched title card cannot stand in for the whole lecture.
        left = max(end, cue["start"])
        right = min(duration, cue["end"], cue["start"] + 30)
        if right > left and cue["text"].strip():
            gap = max(gap, left - end)
            covered += right - left
            end = right
    if not covered:
        return "no timed text"
    # Allow an intro, credits or pauses. A few isolated captions are not a transcript.
    if max(gap, duration - end) > min(duration / 3, max(30, min(180, duration / 10))):
        return "long gap in captions"
    if duration > 30 and covered < duration / 5:
        return "too little timed text"
    return ""


def _caption_hash(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verified_output(folder: str, receipt: Any) -> str:
    """A receipt permits reuse only. Never add restored files to cancellation cleanup."""
    if not isinstance(receipt, list) or len(receipt) != 3:
        return ""
    name, stamp, digest = receipt
    if not isinstance(name, str) or os.path.basename(name) != name or name in ("", ".", ".."):
        return ""
    path = os.path.join(folder, name)
    try:
        if (os.path.isfile(path) and not os.path.islink(path) and _media_stamp(path) == stamp
                and _caption_hash(path) == digest and _media_stamp(path) == stamp):
            return path
    except (OSError, ValueError):
        pass
    return ""


def _verified_track(folder: str, group: dict[str, Any], path: str) -> bool:
    track = group.get("track")
    return bool(path and _verified_output(folder, track) == path
                and isinstance(track, list) and track[2] == group.get("hash"))


def write_subtitle_extra_formats(
    sub_path: str, *, language: str = "", work_title: str = "", dedupe: bool = False,
    ownership: dict[str, os.stat_result] | None = None,
    reuse: Container[str] = (),
) -> list[str]:
    """Convert a downloaded ``.vtt``/``.srt`` subtitle into extra formats.

    Writes, alongside *sub_path*:

      * an oTranscribe ``.otr`` (via :mod:`core.integrations.otranscribe`),
      * an Express Scribe ``.txt`` (via the ``express_scribe`` writer), and
      * an SMTV transcription ``.docx`` (via ``smtv_docx_writer``, when
        python-docx is available).

    Existing companion files may contain manual edits: keep them and use a
    new filename, including when another export completes during rendering.
    Complete payloads use the converter's exclusive publication path.

    Returns the list of extra paths actually written. Never raises: each
    format is best-effort and a failure (missing optional dependency,
    unparseable subtitle, disk error) is swallowed so the caller's
    subtitle-download flow is unaffected. Returns ``[]`` for an
    unparseable / unsupported *sub_path* (e.g. not ``.vtt``/``.srt``, or no
    cues).

    *dedupe*: the file is an automatic caption track, whose rolling window
    repeats every line in the next cue; the extras get the cleaned text
    (core.convert.dedupe_rolling_captions), as the caption-only shortcut does.
    """
    if os.path.splitext(sub_path)[1].lower() not in _CONVERTIBLE_SUB_EXTS:
        return []

    from core import convert as _convert
    from core.integrations import otranscribe as _otr

    try:
        segments = _convert.parse_to_segments(sub_path)
    except _convert.ConvertError:
        return []
    if dedupe:
        segments = _convert.dedupe_rolling_captions(segments)
    if not segments:
        return []

    written: list[str] = []
    base = os.path.splitext(sub_path)[0]

    # Express Scribe .txt
    try:
        if ".txt" not in reuse:
            out = _convert.convert_file(
                sub_path, "express_scribe", segments=segments, ownership=ownership,
            )
            written.append(out)
    except (OSError, _convert.ConvertError) as e:
        logger.warning("Express Scribe export for %s failed: %s", sub_path, e)

    # The oTranscribe reader expects a JSON path.
    try:
        from core.writers import json_writer as _json_writer

        with _download_temp(_json_writer.write(segments, sub_path), ".json") as tmp_path:
            otr_text = _otr.whisper_json_to_otr(
                tmp_path, media_filename=os.path.basename(sub_path)
            )
        otr_path = f"{base}.otr"
        if ".otr" not in reuse:
            written.append(_convert._publish_new_output(otr_path, otr_text.encode("utf-8"), ownership=ownership))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as e:
        # TypeError included: a non-serialisable segment field raises it
        # from the json writer, and this function is documented to
        # never escape with an exception for any single export failing.
        logger.warning("oTranscribe export for %s failed: %s", sub_path, e)

    # SMTV transcription .docx (needs python-docx; skip cleanly if absent).
    try:
        from core.writers import smtv_docx_writer as _smtv_docx

        if ".docx" not in reuse:
            payload = _smtv_docx.write_bytes(
                segments, sub_path, language=language, work_title=work_title,
            )
            docx_path = f"{base}.smtv.docx"
            written.append(_convert._publish_new_output(docx_path, payload, ownership=ownership))
    except (RuntimeError, OSError, _convert.ConvertError) as e:
        logger.info("SMTV docx export for %s skipped: %s", sub_path, e)

    return written


def build_download_command(
    task: "VideoDownloadTask",
    *,
    yt_dlp_path: str,
    bin_path: str,
    sponsorblock_categories: list[str] | None = None,
    progress_template: str | None = None,
    cookies_from_browser: str | None = None,
    js_runtime_args: list[str] | None = None,
) -> list[str]:
    sections_arg = _download_sections_arg(
        getattr(task, "section_start", None), getattr(task, "section_end", None)
    )
    clip_tag = _section_name_suffix(sections_arg)
    output = os.path.join(
        task.folder.replace("%", "%%"), title_template(task.folder, clip_tag) + clip_tag + ".%(ext)s"
    )
    command = [yt_dlp_path, *_YT_DLP_OWN_SETTINGS]
    rate = validate_download_rate_limit(getattr(task, "download_rate_limit_kib", 0))
    if rate:
        command.extend(["--limit-rate", str(rate * 1024)])
    if bin_path:
        command += ["--ffmpeg-location", bin_path]
    # ``-c`` / ``--continue`` so a resumed download (R2 stop-and-continue
    # "pause") picks up the existing .part fragment instead of restarting
    # from zero. yt-dlp continues by default for plain downloads, but being
    # explicit also covers the modes where it would otherwise overwrite.
    # Recovery uses the local write time to distinguish fresh output from old files.
    command += ["--newline", *_YT_DLP_UTF8_ARGS, "-c", "--no-mtime", "-o", output]
    # One video per task, like the format lookup: a link copied from inside
    # a playlist (watch?v=X&list=Y) would otherwise download the whole list.
    # (A link that is itself a playlist page still lists several items; the file-ownership
    # code in ``_run_media_locked`` handles each item, ADR 0019.)
    command.append("--no-playlist")
    # Deno for YouTube's JS challenges (core.js_runtime); [] when absent.
    command.extend(js_runtime_args or [])
    command.extend(_cookies_from_browser_args(cookies_from_browser))
    if progress_template:
        command.extend(["--progress-template", progress_template])
    if sponsorblock_categories:
        command.extend(["--sponsorblock-remove", ",".join(sponsorblock_categories)])
    fmt = task.format_info
    output_format = fmt.get("output", "mp4")
    audio = fmt.get("audio") or {"kind": "best_audio"}
    video = fmt.get("video") or {"kind": "best_video"}

    if fmt.get("mode") == "Audio":
        audio_selector = "ba/best[acodec!=?none]" if audio["kind"] == "best_audio" else audio["format_id"]
        command.extend(["-f", audio_selector, "-x", "--audio-format", output_format, "-k"])
    else:
        
        if video["kind"] == "best_video":
            if output_format == "mp4":
                video_selector = "bv*[ext=mp4]/bestvideo[ext=mp4]/bv*/bestvideo"
            else:
                video_selector = "bv*/bestvideo"
        else:
            video_selector = video["format_id"]

        if audio["kind"] == "best_audio":
            if output_format == "mp4":
                audio_selector = "ba[ext=m4a]/bestaudio[ext=m4a]/ba/bestaudio"
            else:
                audio_selector = "ba/bestaudio"
        else:
            audio_selector = audio["format_id"]

        auto_video = video["kind"] == "best_video"
        auto_audio = audio["kind"] == "best_audio"
        if not auto_video and video["kind"] == "format_id":
            video_selector += "[vcodec!=none]"
        if output_format == "mp4" and sys.platform == "darwin":
            # QuickTime Player shows no picture for AV1 or VP9 on most Macs: H.264, HEVC (it opens
            # the tag hvc1 only) and AAC first, but no tiny picture where a sharp one exists.
            if auto_video:
                shown = "bv*[ext=mp4][vcodec~='^(avc|h264|hvc1)']"
                video_selector = f"{shown}[height>=720]/bv*[ext=mp4][height>=720]/{shown}/{video_selector}"
            if auto_audio:
                audio_selector = f"ba[ext=m4a][acodec^=mp4a]/{audio_selector}"
        if auto_video and auto_audio:
            format_selector = f"({video_selector})+({audio_selector})/best"
        elif auto_audio:
            # A combined quality is already complete. If stream metadata
            # was unavailable, let the fresh lookup decide for this ID only.
            # A single stream skips the merger. Reject an incompatible
            # container here instead of delivering a different file type.
            combined = f"{video_selector}[acodec!=none][ext={output_format}]"
            separate = f"({video_selector}[acodec=none])+({audio_selector})"
            if video.get("has_audio") is True:
                format_selector = combined
            elif video.get("has_audio") is False:
                format_selector = separate
            else:
                format_selector = f"{combined}/{separate}"
        else:
            if audio["kind"] == "format_id":
                audio_selector += "[vcodec=none]"
            format_selector = f"({video_selector})+({audio_selector})"
            # Otherwise a combined video silently displaces the requested
            # audio. Keep both inputs, then exclude the picture's own audio.
            command.extend(["--audio-multistreams", "--postprocessor-args",
                            "Merger+ffmpeg_o:-map -0:a?"])

        command.extend([
            "-f",
            format_selector,
            "--merge-output-format",
            output_format,
        ])


    # Optional --download-sections slice (v1.0.3). Only emitted when
    # the user supplied a start and/or end in the Download tab fields
    # and the task carries the parsed values. yt-dlp accepts the same
    # ``*start-end`` shape regardless of audio-only vs muxed mode.
    if sections_arg is not None:
        command.extend(["--download-sections", sections_arg])

    # End-of-options separator: a URL starting with '-' must not be parsed
    # as a yt-dlp flag (e.g. --exec → arbitrary command execution).
    command.append("--")
    command.append(task.url)
    return command


_PERCENT_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
# Plain per-stream download target. With adaptive (separate video+audio)
# formats these are intermediate fragments that yt-dlp DELETES the moment
# it merges them, so a fragment path must never win over a final one below.
_DEST_RE = re.compile(r"^\[download\] Destination:\s+(.+)$")
# Authoritative final on-disk file, emitted by post-processing. yt-dlp
# prints the merge target QUOTED and with NO colon
# (`Merging formats into "PATH"`); audio extraction uses `Destination: PATH`;
# a re-run that finds the file already present prints `PATH has already
# been downloaded`. These name the file that actually survives on disk.
_MERGE_RE = re.compile(r'^\[Merger\] Merging formats into "(.+)"$')
_EXTRACT_RE = re.compile(r"^\[ExtractAudio\] Destination:\s+(.+)$")
_ALREADY_RE = re.compile(r"^\[download\] (.+) has already been downloaded$")
# The post-processors that rewrite a finished file through "name.temp.ext" (download_guard.scratch_paths).
_REWRITE_RE = re.compile(r'^\[(?:Fixup\w*\] .+ of "(.+)"|ModifyChapters\] Removing chapters from (.+))$')


def _utf8_subprocess_env() -> dict[str, str]:
    """Env that forces the yt-dlp child to emit UTF-8 on stdout.

    On Windows a child Python process defaults to the console/ANSI code
    page, so a non-ASCII filename character (e.g. the U+2019 apostrophe in
    a YouTube title) came back mojibake'd under our utf-8 decode. The
    parsed saved_path then didn't match the real on-disk file, so the size
    readout showed "(?)" and auto-transcribe hit "No such file".
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _sleep_seconds(line: str) -> float:
    match = re.fullmatch(r"\[download\] Sleeping ([0-9]+(?:\.[0-9]+)?) seconds(?:[ \t]+.+)?", line)
    value = float(match[1]) if match else 0
    return value if 0 < value <= 3600 else 0


def parse_progress_line(line: str) -> dict[str, Any] | None:
    """Parse one stdout line from yt-dlp.

    Recognized shapes:
      * ``--progress-template "%(progress)j"`` JSON: returns the dict as-is plus
        a derived ``percent`` field when ``downloaded_bytes`` and
        ``total_bytes`` are both present.
      * Legacy ``[download] N.N%`` regex: returns ``{"percent": ...}``.
      * Anything else: returns ``None``.
    """
    line = (line or "").strip()
    if not line:
        return None
    if line.startswith("{") and line.endswith("}"):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        downloaded = payload.get("downloaded_bytes")
        total = payload.get("total_bytes") or payload.get("total_bytes_estimate")
        if isinstance(downloaded, (int, float)) and isinstance(total, (int, float)) and total > 0:
            payload["percent"] = min(100.0, (downloaded / total) * 100.0)
        return payload
    m = _PERCENT_RE.search(line)
    if m:
        return {"percent": float(m.group(1))}
    return None


def parse_destination_line(line: str) -> tuple[str, bool] | None:
    """Pick a saved-file path out of one yt-dlp output line.

    Returns ``(path, is_final)`` or ``None``. ``is_final`` is True for a
    post-processed / already-present file (a merge target, extracted audio,
    or "has already been downloaded"). Those name the file that survives on
    disk and must take priority over the per-stream ``[download]
    Destination:`` fragments, which yt-dlp deletes during a video+audio
    merge — transcribing a fragment path would hit a missing file.
    """
    if not line:
        return None
    s = line.strip()
    for pattern in (_MERGE_RE, _EXTRACT_RE, _ALREADY_RE):
        m = pattern.match(s)
        if m:
            return m.group(1).strip(), True
    m = _DEST_RE.match(s)
    if m:
        return m.group(1).strip(), False
    return None


def select_saved_path(lines: "Iterable[str]") -> str | None:
    """Choose the real saved file from a run of yt-dlp output lines.

    A final (post-processed) path wins and locks; the per-stream fragment
    paths only fill in until a final one arrives, and never overwrite it —
    so a download whose fragments were merged-then-deleted still resolves to
    the surviving merged file. Mirrors the accumulation in ``_media_phase``.
    """
    saved: str | None = None
    saved_is_final = False
    for line in lines:
        dest = parse_destination_line(line.rstrip())
        if dest is None:
            continue
        path, is_final = dest
        if is_final or not saved_is_final:
            saved = path
            saved_is_final = saved_is_final or is_final
    return saved


# A per-format stream of a video+audio download ("Title.f137.mp4",
# "Title.fhls-720.mp4"): yt-dlp deletes it after the merge. Group 1 is the
# merged file's name without its extension.
_FORMAT_STREAM_RE = re.compile(r"^(.+)\.f([^.]+)\.[^.]+$")
# "[info] <video id>: Downloading 1 format(s): 137+140": the format ids whose per-format streams
# ("name.f137.mp4") a merge leaves on disk until it is done.
_FORMATS_RE = re.compile(r"^\[info\] .*: Downloading \d+ format\(s\): (\S+)$")


def _remember_formats(task: Any, line: str) -> None:
    """Note the format ids yt-dlp announced, so only those streams count as unmerged pieces."""
    m = _FORMATS_RE.match(line.strip())
    if not m:
        return
    ids = getattr(task, "stream_format_ids", None)
    if not isinstance(ids, set):
        ids = set()
        try:
            task.stream_format_ids = ids
        except AttributeError:
            return
    ids.update(i for i in re.split(r"[+/,]", m.group(1)) if i)


def _remember_partial(task: Any, line: str, path: str) -> None:
    """Note a file this run writes for
    :meth:`DownloadService.remove_partial_files`: a "[download] Destination:"
    target, or for a merge or a rewrite only the temporary ``name.temp.ext``
    (its target itself is the finished file)."""
    s = line.strip()
    if _MERGE_RE.match(s) or _REWRITE_RE.match(s):
        root, ext = os.path.splitext(path)
        path = root + ".temp" + ext
        if path not in getattr(task, "partial_paths", ()):
            getattr(task, "merge_temps", set()).add(path)
            _note_scratch(task, path)
    elif not _DEST_RE.match(s):
        return
    else:
        getattr(task, "merge_temps", set()).discard(path)
    paths = getattr(task, "partial_paths", None)
    if isinstance(paths, list) and path not in paths:
        paths.append(path)


def partial_download_files(
    dest: str, announced: "Iterable[str]" = (), format_ids: "set[str] | None" = None,
    *, merge_temp: bool = False,
) -> list[str]:
    """The leftovers of an unfinished download of *dest* that exist on disk:
    ``dest.part``, ``dest.ytdl``, ``dest.part-Frag*``, a merger temp file
    (``name.temp.ext``, recorded as such), and *dest* itself only when it
    is one of two or more per-format streams of one merge (another
    *announced* path is ``same-name.f<other id>.ext``). A file downloaded as
    one piece is never listed, whatever its title looks like. When the
    *format_ids* yt-dlp announced are known, only ``.f<id>.`` with one of
    them counts: two finished playlist items called ``Part.f1.mp4`` and
    ``Part.f2.mp4`` are not streams of one merge.
    """
    import glob

    candidates = [dest + ".part", dest + ".ytdl"]
    candidates += sorted(glob.glob(glob.escape(dest) + ".part-Frag*"))
    if merge_temp:
        candidates.append(dest)
    m = _FORMAT_STREAM_RE.match(os.path.basename(dest))
    if m:
        for other in announced:
            o = _FORMAT_STREAM_RE.match(os.path.basename(other))
            if format_ids and (m.group(2) not in format_ids or (o and o.group(2) not in format_ids)):
                continue
            if other != dest and o and o.group(1) == m.group(1):
                candidates.append(dest)
                break
    return [c for c in candidates if os.path.isfile(c)]


# File ownership of a media download (ADR 0019) -------------------------------------

# Seconds a run waits for the earlier run of the same job to finish stopping (a pause
# followed by a quick resume), and the longest a plan pass may take.
_STOP_WAIT = 60.0
_PLAN_TIMEOUT = 120.0
_LOCKS_GUARD = threading.Lock()


def _media_lock(task: Any) -> "threading.Lock":
    """The lock a run of *task* holds from its plan pass to its own cleanup, so a resumed run
    never starts while the run it replaces still deletes its unfinished files."""
    lock = getattr(task, "_media_lock", None)
    if lock is None:
        with _LOCKS_GUARD:
            lock = getattr(task, "_media_lock", None)
            if lock is None:
                lock = threading.Lock()
                try:
                    task._media_lock = lock
                except AttributeError:
                    pass
    return lock


# Names (without extension) claimed by the downloads running right now, so two jobs with one
# title never pick the same file name; and the claims file that lets the same download (same link,
# format and range) resume its own partial after a restart of the app.
_CLAIMS_LOCK = threading.Lock()
_RUN_CLAIMS: dict[str, int] = {}
_RUN_HANDLES: dict[str, Any] = {}
# One id per app run: a claim written by an earlier run of the app has no live owner.
_SESSION = uuid.uuid4().hex
# A claim older than this is not honoured (the same limit as the resume checkpoints).
_CLAIM_MAX_AGE = 14 * 24 * 3600.0
# Task token -> task, to tell whether the task that holds a claim is still alive and active.
_CLAIM_OWNERS: "weakref.WeakValueDictionary[str, Any]" = weakref.WeakValueDictionary()


def _task_token(task: Any) -> str:
    """The id a task writes into its claims (made once, kept on the task)."""
    token = getattr(task, "claim_token", None)
    if not isinstance(token, str) or not token:
        token = uuid.uuid4().hex
        try:
            task.claim_token = token
        except AttributeError:
            pass
    try:
        _CLAIM_OWNERS[token] = task
    except TypeError:
        pass
    return token


def _task_active(owner: Any, app: Any) -> bool:
    """True while *owner* may still continue its partial: running, paused, or queued to run."""
    status = getattr(owner, "status", "")
    if getattr(owner, "paused", False) or status in ("running", "paused", "transcribing"):
        return True
    if status == "waiting":
        queue = getattr(app, "download_queue", None)
        return queue is not None and any(q is owner for q in queue)
    return False


def _held_by_another(rec: dict[str, Any], task: Any, app: Any) -> bool:
    """True when *rec* belongs to another task of this app run that is still active."""
    if rec["task"] == _task_token(task) or rec["session"] != _SESSION:
        return False
    owner = _CLAIM_OWNERS.get(rec["task"])
    return owner is not None and _task_active(owner, app)


def _claims_path() -> Any:
    from core.config import user_data_dir

    return user_data_dir() / "download_claims.json"


def _load_claims() -> dict[str, dict[str, Any]]:
    """name -> ``{"key", "task", "session", "created", "files"}``: the download (link, format,
    range), the task and the app run that claimed it, when, and the files it left behind when it
    stopped. Entries of any other shape are ignored."""
    for wait in (0.05, 0.1, 0.2, 0.0):  # a virus scanner may hold the file for a moment
        try:
            with open(_claims_path(), encoding="utf-8") as fh:
                data = json.load(fh)
            break
        except PermissionError:
            if not wait:
                return {}
            time.sleep(wait)
        except (OSError, ValueError):
            return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for stem, rec in data.items():
        if (isinstance(rec, dict) and isinstance(rec.get("key"), str)
                and isinstance(rec.get("task"), str) and isinstance(rec.get("session"), str)):
            created = rec.get("created")
            rec["created"] = min(float(created), time.time()) if isinstance(created, (int, float)) else 0.0
            files = rec.get("files")
            rec["files"] = [f for f in files if isinstance(f, str)] if isinstance(files, list) else []
            if isinstance(identities := rec.get("identities"), dict):
                rec["identities"] = {path: saved_stamp(stamp) for path, stamp in identities.items()}
            out[str(stem)] = rec
    return out


def _new_claim(key: str, task: Any, reserved: bool = False) -> dict[str, Any]:
    """*reserved*: made by the caption phase for a name no media run has used yet."""
    return {"key": key, "task": _task_token(task), "session": _SESSION, "created": time.time(), "files": [],
            "reserved": reserved, "job": getattr(task, "history_id", 0)}


def _claim_usable(stem: str, rec: dict[str, Any], task: Any, app: Any) -> bool:
    """True when *task* may resume the files under *stem*: no other active task holds the claim, it
    is not older than the limit, and the partial it stands for is still on disk. A claim whose
    partial is gone proves nothing about a file of that name that appeared later."""
    if _held_by_another(rec, task, app) or time.time() - rec["created"] > _CLAIM_MAX_AGE:
        return False
    if rec.get("reserved"):
        return False  # Captions reserve a number, never a recording or partial.
    return download_guard.has_partial(stem) or any(os.path.lexists(f) for f in rec["files"])


def _save_claims(claims: dict[str, dict[str, Any]]) -> None:
    path = _claims_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        now = time.time()
        live = [(s, r) for s, r in claims.items() if now - r["created"] <= _CLAIM_MAX_AGE]
        with _download_temp(json.dumps(dict(live[-200:])), ".tmp", os.path.dirname(path)) as tmp:
            # Without this record the job's own files look like somebody else's on Resume.
            replace_with_retry(Path(tmp), Path(path), attempts=10, delay=0.1)
    except OSError:
        logger.info("could not write the download claims file", exc_info=True)


def _job_key(task: Any) -> str:
    """Identity of a download: the same link, format choice and time range."""
    import hashlib

    # Stream metadata is not a choice. Keep existing claims from older lookups usable.
    fmt = getattr(task, "format_info", None)
    if isinstance(fmt, dict):
        fmt = {key: {k: v for k, v in value.items() if k not in ("has_audio", "language")}
               if key in ("audio", "video") and isinstance(value, dict) else value
               for key, value in fmt.items()}
    raw = json.dumps(
        [getattr(task, "url", ""), fmt,
         getattr(task, "section_start", None), getattr(task, "section_end", None)],
        sort_keys=True, default=str,
    )
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()


def _forget_claims(task: Any, *, release_names: bool = True) -> None:
    """Drop the claims file entries of *task* (its download finished or was cancelled). An entry
    that another task has taken over since is that task's and stays."""
    stems = list(getattr(task, "claimed_stems", None) or [])
    if not stems:
        return
    token = _task_token(task)
    with _CLAIMS_LOCK:
        claims = _load_claims()
        mine = {s for s in stems if s in claims and claims[s]["task"] == token}
        for s in mine:
            del claims[s]
        if mine:
            _save_claims(claims)
    if release_names:
        try:
            task.claimed_stems = []
        except AttributeError:
            pass


def _hold_run_names(stems: set[str], token: int) -> str | None:
    """Take all destination locks or return the busy stem. Caller holds _CLAIMS_LOCK."""
    import hashlib
    from core.history import HistoryDB
    from core.paths import names_alias_unicode_forms, path_key

    # Other windows have independent task registries. A partial may not
    # even exist yet. Use the same OS locks as History, released on exit.
    directory = _claims_path().parent / "download-locks"
    directory.mkdir(parents=True, exist_ok=True)
    acquired: dict[str, Any] = {}
    try:
        for stem in sorted(stems):
            if stem in _RUN_CLAIMS:
                if _RUN_CLAIMS[stem] != token:
                    return stem
                continue
            canonical = path_key(stem)
            if names_alias_unicode_forms():
                canonical = unicodedata.normalize("NFC", canonical)
            name = hashlib.sha256(os.fsencode(canonical)).hexdigest()
            handle = HistoryDB._lock_slot(directory / (name + ".lock"))
            if handle is None:
                return stem
            acquired[stem] = handle
        _RUN_HANDLES.update(acquired)
        _RUN_CLAIMS.update(dict.fromkeys(acquired, token))
        acquired.clear()
        return None
    finally:
        for handle in acquired.values():
            handle.close()


def _release_run_claims(task: Any) -> None:
    """End this run's holds, including those visible to other windows."""
    with _CLAIMS_LOCK:
        for stem in [s for s, t in _RUN_CLAIMS.items() if t == id(task)]:
            del _RUN_CLAIMS[stem]
            handle = _RUN_HANDLES.pop(stem, None)
            if handle is not None:
                handle.close()


def _media_snapshot(path: str) -> os.stat_result | None:
    try:
        return os.stat(path, follow_symlinks=False)
    except OSError:
        return None


def _stamp_fields(info: os.stat_result) -> list[int]:
    return [saved_device(info.st_dev), info.st_ino, info.st_size, info.st_mtime_ns]


def _media_stamp(path: str) -> list[int] | None:
    info = _media_snapshot(path)
    return _stamp_fields(info) if info is not None else None


def _saved_media_stamp(saved: Any, path: str) -> list[int] | None:
    """The file's stamp of now, when *saved* by an earlier app run describes the same file."""
    now = _media_stamp(path)
    if now is None or not isinstance(saved, list) or len(saved) != len(now):
        return None
    # FAT, exFAT and shares can number an unchanged file anew at remount.
    # A different file ID on the same device can be an actual replacement,
    # even when the size and modification time were copied exactly.
    previous = saved_stamp(saved)
    same = previous == now or (previous[0] != now[0] and previous[2:] == now[2:]
                               and not keeps_file_identity(path))
    return now if same else None


def _changed_download(task: Any, path: str) -> bool:
    completed = getattr(task, "completed_media", None) or {}
    return bool(completed) and completed.get(download_guard.norm(path)) != _media_stamp(path)


def _chosen_audio_language(fmt: dict[str, Any]) -> str | None:
    """The language of a sound track the person picked by hand: "" when the site does not name it,
    None when no track was picked (the page's own language then applies)."""
    audio, video = fmt.get("audio"), fmt.get("video")
    if isinstance(audio, dict) and audio.get("kind") == "format_id":
        return str(audio.get("language") or "")
    if (fmt.get("mode") != "Audio" and isinstance(video, dict) and video.get("kind") == "format_id"
            and video.get("has_audio")):
        return video.get("language")  # the picture brings its own sound
    return None


def _media_choice(task: "VideoDownloadTask", *, for_queue: bool = False) -> dict[str, Any]:
    """Persist the selectors, never transient CDN URLs or a whole episode."""
    fmt = task.format_info
    out = {key: fmt.get(key) for key in ("mode", "output")}
    for key in ("audio", "video"):
        selector = fmt.get(key)
        if for_queue and key in fmt and selector is None:
            out[key] = None
        elif isinstance(selector, dict) and (for_queue or key != "video" or fmt.get("mode") != "Audio"):
            out[key] = {k: selector[k] for k in ("kind", "format_id", "mode", "quality")
                        if k in selector}
    return out


def _matching_sample(evidence: Any, path: str, stamp: Any) -> tuple[str, tuple[int, ...], str] | None:
    """Only the transfer's exact file and generation may inherit its audio sample."""
    if not stamp or not isinstance(evidence, (tuple, list)) or len(evidence) != 3:
        return None
    key, identity, digest = evidence
    if (key == download_guard.norm(path) and isinstance(identity, (tuple, list))
            and tuple(identity) == tuple(stamp) and isinstance(digest, str)
            and re.fullmatch("[0-9a-f]{64}", digest)):
        return key, tuple(identity), digest
    return None


def _media_info(task: "VideoDownloadTask", path: str) -> dict[str, Any]:
    # Never upgrade a changed path to trusted by taking a new snapshot.
    completed = getattr(task, "completed_media", None) or {}
    stamp = completed.get(download_guard.norm(path)) if completed else _media_stamp(path)
    if not stamp or not stamp[1] or not stamp[2]:
        return {}
    task.completed_media = {download_guard.norm(path): stamp}
    info: dict[str, Any] = dict(
        stamp=stamp, format_info=_media_choice(task),
        section_start=task.section_start, section_end=task.section_end,
        transcribe_language=task.transcribe_language,
        translate_to_english=task.translate_to_english)
    if sample := _matching_sample(getattr(task, "completed_sample", None), path, stamp):
        info["completed_sample"] = sample
    if video := getattr(task, "video_key", None):
        info["video_key"] = video
    if missing := getattr(task, "missing_parts", 0):
        info["missing_parts"] = missing
    if (spoken := getattr(task, "audio_language", None)) is not None:
        info["audio_language"] = spoken
    return info


def _alias_key(task: "VideoDownloadTask") -> tuple[str, str] | None:
    """Generic extraction can give every lecture.mp4 on a host the same ID."""
    from urllib.parse import urlsplit

    key = getattr(task, "video_key", None)
    if not key or key[0].lower() not in {"youtube", "vimeo", "dailymotion", "tiktok", "instagram", "facebook"}:
        return None
    try:
        host = urlsplit(task.url if "://" in task.url else "//" + task.url).hostname
    except ValueError:
        return None
    # A single-label intranet host may itself be named after an extractor.
    return key if host and host.removeprefix("www.") != key[0].lower() else None


def _same_media(first: "VideoDownloadTask", second: "VideoDownloadTask") -> bool:
    a, b = getattr(first, "video_key", None), getattr(second, "video_key", None)
    return ((not a or not b or a == b)
            and (first.url == second.url or (a is not None and a == _alias_key(first) == _alias_key(second)))
            and first.section_start == second.section_start
            and first.section_end == second.section_end
            and _media_choice(first) == _media_choice(second))


def _speech_choice(task: "VideoDownloadTask") -> tuple[str, bool]:
    return task.transcribe_language or "", bool(task.translate_to_english)


def _awaits_media(task: "VideoDownloadTask", queue: "list[VideoDownloadTask]") -> bool:
    """The row whose file *task* will use still downloads or transcribes it. (A paused, failed or
    removed row is not waited for: *task* then downloads by itself.)"""
    source = getattr(task, "media_source", None)
    return (source is not None and source.status in ("waiting", "running", "transcribing")
            and any(row is source for row in queue))


def _source_media(task: "VideoDownloadTask") -> str:
    """The finished file of ``task.media_source`` while it is exactly what that row saved, else ""."""
    source = getattr(task, "media_source", None)
    path = getattr(source, "saved_path", None) or ""
    if (source is None or not path or source.status != "finished" or not source.completed_media
            or _changed_download(source, path) or not _is_nonempty_file(path)):
        return ""
    return path


def _claim_stem(path: str, stems: Container[str]) -> str:
    """Prefer a planned title like Talk.f1 over a possible stream of Talk."""
    base = re.sub(r"\.(?:part-Frag\d+|part|ytdl)$", "", path, flags=re.I)
    exact = download_guard.norm(os.path.splitext(base)[0])
    return exact if exact in stems else download_guard.path_stem(path)


def _note_on_claim(task: Any, path: str, change: "Callable[[dict[str, Any]], None]") -> None:
    """Record a fact about the running download at once, so it survives a crash or a power cut."""
    token = _task_token(task)
    with _CLAIMS_LOCK:
        claims = _load_claims()
        rec = claims.get(_claim_stem(path, claims))
        if rec is None or rec["task"] != token or rec.get("reserved"):
            return
        change(rec)
        _save_claims(claims)


def _note_scratch(task: Any, path: str) -> None:
    """The working copy a post-processor starts now is this job's own."""
    def add(rec: dict[str, Any]) -> None:
        rec["scratch"] = sorted({*_scratch_of(rec), download_guard.norm(path)})

    _note_on_claim(task, path, add)


def _missing_of(rec: dict[str, Any]) -> set[tuple[str, str]]:
    noted = rec.get("missing")
    return {(p[0], p[1]) for p in noted if isinstance(p, list) and len(p) == 2
            and all(isinstance(v, str) for v in p)} if isinstance(noted, list) else set()


def _note_missing(task: Any, path: str, part: str) -> None:
    """A piece of *path* stayed unavailable. The resumed download never asks for it again, so the
    note must outlive a pause and a restart."""
    piece = (download_guard.norm(path) if path else "", part)
    pieces = getattr(task, "missing_pieces", None)
    if isinstance(pieces, set) and piece not in pieces:
        pieces.add(piece)
        if path:
            _note_on_claim(task, path, lambda rec: rec.update(missing=sorted(_missing_of(rec) | {piece})))


def _missing_notice(task: Any, count: int) -> str:
    from app.widgets.tabs import missing_parts_text

    return for_person(
        about_file(getattr(task, "title", "") or "", missing_parts_text(count)), problem=True,
        detail=f"⚠ {count} part(s) of the stream could not be downloaded. The file was kept, "
               "but it has gaps there.")


def _scratch_of(rec: dict[str, Any]) -> list[str]:
    noted = rec.get("scratch")
    return [p for p in noted if isinstance(p, str)] if isinstance(noted, list) else []


def _scratch_files(task: Any, path: str, command: list[str]) -> list[str]:
    """The working copies the post-processors will write once *path* is downloaded."""
    targets = [item.final for item in download_guard.parse_plan(download_guard.PLAN_PREFIX + path, command)]
    targets.append(path)
    m = _FORMAT_STREAM_RE.match(path)
    if m and "--merge-output-format" in command and m.group(2) in getattr(task, "stream_format_ids", ()):
        targets.append(f"{m.group(1)}.{command[command.index('--merge-output-format') + 1]}")
    return [scratch for target in targets for scratch in download_guard.scratch_paths(target)]


def _playlist_seconds(text: str) -> float:
    """Only a complete, uniform VOD timeline can establish missing coverage."""
    if text.startswith("#EXTM3U"):
        lines = text.splitlines()
        if "#EXT-X-ENDLIST" not in lines or any(
            line.startswith("#") and not line.startswith(("#EXTM3U", "#EXTINF:", "#EXT-X-VERSION:",
                "#EXT-X-TARGETDURATION:", "#EXT-X-MEDIA-SEQUENCE:", "#EXT-X-PLAYLIST-TYPE:VOD",
                "#EXT-X-INDEPENDENT-SEGMENTS", "#EXT-X-ENDLIST", "#EXT-X-MAP:", "#EXT-X-KEY:"))
            for line in lines
        ):
            return 0
        lengths = [line[8:].partition(",")[0] for line in lines if line.startswith("#EXTINF:")]
        if lengths and len(set(lengths)) == 1 and re.fullmatch(r"\d+(?:\.\d+)?", lengths[0]):
            return float(lengths[0]) * len(lengths)
    elif "<MPD" in text and "<!" not in text:
        import xml.etree.ElementTree as ET
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return 0
        templates = root.findall(".//{*}SegmentTemplate")
        if (root.get("type", "static") == "static" and len(root.findall("{*}Period")) == 1
                and templates and all(t.get("duration") for t in templates)
                and not any(x.tag.endswith(("SegmentTimeline", "EventStream")) for x in root.iter())):
            match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?([\d]+(?:\.\d+)?)S",
                                 root.get("mediaPresentationDuration", ""))
            if match:
                return sum(float(v or 0) * scale for v, scale in zip(match.groups(), (3600, 60, 1)))
    return 0


def _stream_seconds(url: str) -> float:
    if not url.lower().startswith(("http://", "https://")) or not re.search(r"(?i)\.(m3u8|mpd)(?:[?#]|$)", url):
        return 0
    try:
        offline.require_online("downloading this link")
        deadline = time.monotonic() + 5
        with urllib.request.urlopen(url, timeout=4) as response:
            data = bytearray()
            while len(data) <= 1024 * 1024 and (chunk := response.read1(65536)):
                if time.monotonic() > deadline:
                    return 0
                data.extend(chunk)
            if len(data) <= 1024 * 1024:
                return _playlist_seconds(data.decode("utf-8-sig"))
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return 0


def _short_wav(path: str) -> bool:
    """Compare the RIFF data chunk with the download without reading samples."""
    if not path.lower().endswith(".wav"):
        return False
    try:
        with open(path, "rb") as stream:
            header = stream.read(12)
            if header[:4] != b"RIFF" or header[8:] != b"WAVE":
                return False
            for _ in range(128):
                chunk = stream.read(8)
                if len(chunk) != 8:
                    break
                size = int.from_bytes(chunk[4:], "little")
                if chunk[:4] == b"data":
                    # Live writers leave 0 or a huge size, and many recorders are a little off.
                    missing = stream.tell() + size - os.fstat(stream.fileno()).st_size
                    return 0 < size < 0x7ffff000 and missing > size // 50
                stream.seek(size + size % 2, os.SEEK_CUR)
    except OSError:
        pass
    return False


def _packet_check(path: str, seconds: float | None) -> int:
    """No media (-1), inconclusive/intact (0), coverage gap (1), or unusually short audio (2)."""
    from core.paths import bundled_binary

    audio: dict[bytes, float] = {}
    video: dict[bytes, float] = {}
    frames: dict[bytes, int] = {}
    longest: dict[bytes, float] = {}
    ends: dict[bytes, float] = {}
    holes: dict[bytes, float] = {}
    try:
        with tempfile.TemporaryFile() as packets:
            result = subprocess.run(
                [bundled_binary("ffprobe"), "-v", "error", "-protocol_whitelist", "file",
                 "-show_entries", "packet=codec_type,stream_index,pts_time,duration_time", "-of", "csv=p=0", path],
                stdin=subprocess.DEVNULL, stdout=packets, stderr=subprocess.DEVNULL, timeout=15,
                **new_session_kwargs(),
            )
            packets.seek(0)
            for line in packets:
                fields = line.split(b",")
                if len(fields) < 4 or fields[0] not in (b"audio", b"video"):
                    continue
                if seconds == 0 or fields[3].strip() == b"N/A":
                    return 0
                duration = float(fields[3])
                # A muxer may extend the preceding packet across an entire lost segment.
                key = fields[1]
                if fields[0] == b"audio":
                    duration = min(duration, .25)
                    audio[key] = audio.get(key, 0.) + duration
                    if fields[2] != b"N/A":
                        start = float(fields[2])
                        holes[key] = max(holes.get(key, 0.), start - ends.get(key, start))
                        ends[key] = start + duration
                else:
                    video[key] = video.get(key, 0.) + duration
                    frames[key] = frames.get(key, 0) + 1
                    longest[key] = max(longest.get(key, 0.), duration)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return 0
    # A regular video track can continue after the audio ends. Do not
    # let one stretched frame cover a missing segment in both tracks.
    sound = max(audio.values(), default=0.)
    coverage = audio or video
    # Sound lost between two pieces of sound is a gap even under a whole picture.
    lost = (seconds is not None and bool(audio) and sound + .6 < seconds
            and holes.get(max(audio, key=audio.__getitem__), 0.) > .6)
    if audio and not lost:
        for key, total in video.items():
            coverage[key] = total - longest[key] + total / frames[key]
    if result.returncode or not coverage:
        return 0 if seconds is None else -1
    if seconds is None:
        # No reliable playlist. Compare with regular video only, never infer damage.
        seconds = max(coverage.values())
    if max(coverage.values()) + .6 < seconds:
        return 1
    # A presentation timeline cannot prove that a quiet outro lost audio.
    # Allow a short tail and packet rounding before raising an advisory.
    return 2 if sound and sound + 2.1 < seconds else 0


def _remote_version(url: str, direct: bool) -> dict[str, str]:
    """Probe the media itself, never an extractor page or a changing playlist."""
    if not direct or not url.lower().startswith(("http://", "https://")):
        return {}
    from urllib.parse import quote

    offline.require_online("downloading this link")
    try:
        # Some media hosts reject HEAD. Close without consuming the body.
        encoded = quote(url, safe=":/?#[]@!$&'()*+,;=%")
        request = urllib.request.Request(encoded, headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status != 200 or response.headers.get("Content-Type", "").lower().startswith("text/"):
                return {}
            return {name: hashlib.sha256(value.encode()).hexdigest()
                    for name in ("ETag", "Last-Modified", "Content-Length")
                    if (value := response.headers.get(name))}
    except (OSError, ValueError, http.client.HTTPException):
        return {}


def _resume_paths(
    task: Any, created: list[str], claims: dict[str, dict[str, Any]], owned: set[str],
) -> dict[str, list[int]]:
    """A partial proves nothing about a complete movie beside it."""
    known: dict[str, list[int]] = {}
    completed = getattr(task, "completed_media", None) or {}
    if not (created or owned or completed):
        return known
    for path in _listing(str(task.folder)):
        stem = _claim_stem(path, claims)
        record = claims.get(stem)
        if record is not None:
            if stem not in owned:
                continue
            identities = record.get("identities")
            if path in _scratch_of(record):
                if (stamp := _media_stamp(path)) is not None:
                    known[path] = stamp
            elif isinstance(identities, dict):
                if path in identities and (stamp := _media_stamp(path)) is not None and identities[path] == stamp:
                    known[path] = stamp
            elif download_guard.is_partial(path) and stem != download_guard.norm(os.path.splitext(path)[0]):
                # Legacy claims can resume a partial. A complete recording
                # can have been restored under a name listed by an older run.
                if (stamp := _media_stamp(path)) is not None:
                    known[path] = stamp
        elif path in completed:
            if (stamp := _media_stamp(path)) is not None and completed[path] == stamp:
                known[path] = stamp
        elif download_guard.is_own(path, created):
            if (stamp := _media_stamp(path)) is not None:
                known[path] = stamp
    return known


def _note_claim_files(task: Any, files: list[str]) -> None:
    """Record on the claims of *task* the files its stopped run left (a complete audio source
    waiting for its conversion has no ``.part`` that would show the claim is still needed)."""
    token = _task_token(task)
    with _CLAIMS_LOCK:
        claims = _load_claims()
        mine = {s: rec for s, rec in claims.items()
                if rec["task"] == token and not rec.get("reserved")}
        # A destination announcement does not establish ownership of
        # pre-existing sibling fragments. Only verified resumes were
        # subtracted from this snapshot before launch.
        foreign = getattr(task, "_start_listing", frozenset())
        existing = {
            p: stamp for p in _listing(str(task.folder))
            if p not in foreign and download_guard.is_own(p, files) and (stamp := _media_stamp(p)) is not None
        }
        # Keep evidence on the paused row even if the disk claim is evicted.
        task.partial_stamps = existing
        if not mine:
            return
        for stem, rec in mine.items():
            identities = {p: stamp for p, stamp in existing.items() if _claim_stem(p, claims) == stem}
            rec["files"] = list(identities)
            rec["identities"] = identities
            rec["checked_inventory"] = True
            rec.pop("scratch", None)  # its exact identity is in the inventory now
        _save_claims(claims)


def _listing(folder: str) -> "frozenset[str]":
    """Never treat an unreadable folder as empty when establishing ownership."""
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return frozenset()  # deleted while the job waited: yt-dlp makes it again
    return frozenset(download_guard.norm(os.path.join(folder, n)) for n in names)


def _retire_restored_parts(task: VideoDownloadTask) -> list[str]:
    """Cancel before the first resumed run. Never infer ownership from a filename."""
    from core.convert import _retire_unchanged
    import stat

    removed: list[str] = []
    folder = download_guard.norm(task.folder)
    key = _job_key(task)
    guard = object()
    try:
        with _CLAIMS_LOCK:
            claims = _load_claims()
            for stem, rec in list(claims.items()):
                if (rec["task"] != task.claim_token or rec["key"] != key or rec.get("reserved")
                        or not task.history_id or rec.get("job") != task.history_id
                        or rec.get("checked_inventory") is not True
                        or os.path.dirname(stem) != folder or time.time() - rec["created"] > _CLAIM_MAX_AGE
                        or not isinstance(rec.get("identities"), dict)
                        or _hold_run_names({stem}, id(guard)) is not None):
                    continue
                # Another process could have finished or adopted this name
                # between the claims read and the OS lock.
                if _load_claims().get(stem) != rec:
                    continue
                for path in rec["files"]:
                    if (os.path.dirname(path) != folder or _claim_stem(path, claims) != stem
                            or not re.search(r"\.(?:part(?:-Frag\d+)?|ytdl)$", path, re.I)):
                        continue
                    now = _media_snapshot(path)
                    if (now is None or not stat.S_ISREG(now.st_mode) or not now.st_ino
                            or rec["identities"].get(path) != _stamp_fields(now)):
                        continue
                    _retire_unchanged(path, now)
                    if not os.path.lexists(path):
                        removed.append(path)
                del claims[stem]
                _save_claims(claims)
    except (OSError, ValueError):
        logger.info("Could not remove an interrupted download's partial files", exc_info=True)
    finally:
        _release_run_claims(guard)
    return removed


def _taken_message(path: str) -> str:
    return _(
        "{name} is already in the download folder, so nothing was downloaded: that file must not "
        "be replaced or mixed up with this download. Move or rename it, or choose another folder, "
        "and try again.",
        name=os.path.basename(path),
    )


def _stop_requested(task: Any, generation: int | None) -> bool:
    """Cancel, pause, or a newer run of the same task (a pause followed by a resume)."""
    if getattr(task, "cancelled", False) or getattr(task, "paused", False):
        return True
    return generation is not None and getattr(task, "_run_generation", generation) != generation


def _launch_stopped(task: Any, generation: int | None) -> bool:
    """A stop, or the app is exiting. Exit has killed the running process, and a worker that takes
    this for a failed optional step must not start the next one. A transfer that did finish is
    still recorded, so this is not part of :func:`_stop_requested`."""
    return _stop_requested(task, generation) or getattr(task, "app_closing", False)


def _skip_network_launch(task: Any, generation: int | None) -> bool:
    """Respect a stop even if it arrives while reading the offline switch."""
    if _launch_stopped(task, generation):
        return True
    try:
        offline.require_online("downloading this link")
    except offline.OfflineModeError:
        if _launch_stopped(task, generation):
            return True
        raise
    return _launch_stopped(task, generation)


def _register_media_process(task: "VideoDownloadTask", process: subprocess.Popen[str],
                            generation: int | None) -> None:
    # A stop during launch could not see this process. A superseded launch
    # must also leave the newer run's slot alone.
    if generation is None or getattr(task, "_run_generation", generation) == generation:
        task.process = process
    if _launch_stopped(task, generation):
        kill_download_tree(process)


def _announcement(line: str) -> tuple[str, str] | None:
    """``(kind, path)`` for the yt-dlp lines that name a file: ``dest`` (a download target),
    ``already`` (found on disk), ``merge`` (the merged file), ``extract`` (the audio file)."""
    s = line.strip()
    for kind, pattern in (("dest", _DEST_RE), ("already", _ALREADY_RE),
                          ("merge", _MERGE_RE), ("extract", _EXTRACT_RE)):
        m = pattern.match(s)
        if m:
            return kind, m.group(1).strip()
    return None


def _add_path(paths: list[str], path: str) -> None:
    if not any(download_guard.norm(p) == download_guard.norm(path) for p in paths):
        paths.append(path)


def _drop_path(paths: list[str], path: str) -> None:
    key = download_guard.norm(path)
    paths[:] = [p for p in paths if download_guard.norm(p) != key]


def _remove_job_file(
    app: Any, task: Any, path: str, what: str, *, owned: os.stat_result,
) -> bool:
    """Delete a file the job created. Retries briefly (ffmpeg may still hold the handle) and
    reports in the task log; False when the file is still there."""
    for attempt in range(5):
        try:
            from core.convert import _retire_unchanged
            if _media_stamp(path) != _stamp_fields(owned):
                return False
            _retire_unchanged(path, owned)
            break
        except FileNotFoundError:
            return True
        except OSError as e:
            if attempt == 4:
                app.download_events.put(("log", task, f"Could not remove the {what} {path}: {e}"))
                return False
            time.sleep(0.2)
    app.download_events.put(("log", task, for_details(f"Removed the {what}: {path}")))
    return True


# Service class wired into the App ------------------------------------------------

def _no_subtitles(task: Any, reason: str, log_text: str) -> str:
    """The log line of a download that gets no subtitle files although they were asked for."""
    return for_person(about_file(getattr(task, "title", "") or "", reason), detail=log_text, problem=True)


_QUEUE_FIELDS = (
    "subtitles_enabled", "subtitle_lang", "detected_language", "section_start", "section_end",
    "caption_only", "caption_kind", "caption_langs", "make_subbed_video", "download_rate_limit_kib",
    "transcribe_language", "audio_language", "translate_to_english", "auto_transcribe",
    "from_playlist", "captions_first",
)


def _public_link(url: str) -> bool:
    """Keep the entire shared address, excluding HTTP user information from recovery."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        return bool(parts.scheme in ("http", "https") and parts.hostname and parts.username is None)
    except ValueError:
        return False


def _queue_options(task: VideoDownloadTask) -> str:
    # The partial-file claim includes both form selectors, even an unused
    # video selection on audio jobs. Explicit null and absence are distinct.
    info = _media_choice(task, for_queue=True)
    for key in ("caption_formats", "caption_video_id"):
        if key in task.format_info:
            info[key] = task.format_info[key]
    return json.dumps(dict(
        claim_token=_task_token(task), subtitle_receipts=task.subtitle_receipts,
        fields={key: getattr(task, key) for key in _QUEUE_FIELDS},
        format_info=info, video_key=task.video_key, hold=task.playlist_hold,
        source=task.media_source.history_id if task.media_source else 0,
    ), allow_nan=False)


def _recover_download(row: dict[str, Any], holds: dict[str, object]) -> VideoDownloadTask:
    from app.domain.tasks import VideoDownloadTask

    if not row.get("valid_text", True) or not row["folder"] or not _public_link(row["url"]):
        raise ValueError("Invalid saved download")
    options = json.loads(row["queue_options"])
    info = options["format_info"]
    if not isinstance(info, dict):
        raise ValueError("Invalid download format")
    for name in ("audio", "video"):
        selector = info.get(name)
        if selector is not None and (not isinstance(selector, dict)
                                     or not all(isinstance(v, str) for v in selector.values())):
            raise ValueError("Invalid saved track")
    if any(info.get(k) is not None and not isinstance(info[k], str)
           for k in ("mode", "output", "caption_video_id")):
        raise ValueError("Invalid download format")
    if "caption_formats" in info:
        if not isinstance(info["caption_formats"], list) or not all(
            isinstance(fmt, str) for fmt in info["caption_formats"]
        ):
            raise ValueError("Invalid subtitle formats")
        info["caption_formats"] = tuple(info["caption_formats"])
    task = VideoDownloadTask(row["url"], row["folder"], row["format_label"], info, row["title"])
    for key in _QUEUE_FIELDS:
        value = options["fields"][key]
        default = getattr(task, key)
        if default is not None and type(value) is not type(default):
            raise ValueError("Invalid download option")
        if key in ("section_start", "section_end") and value is not None:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Invalid download range")
        if key in ("audio_language", "transcribe_language") and value is not None and not isinstance(value, str):
            raise ValueError("Invalid download language")
        if key == "auto_transcribe" and value is not None and not isinstance(value, bool):
            raise ValueError("Invalid transcription choice")
        if key == "caption_langs" and (
            not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values())
        ):
            raise ValueError("Invalid subtitle languages")
        setattr(task, key, value)
    # Earlier playlist audio rows omitted the explicit null used in partial-file claims.
    if task.from_playlist and info.get("mode") == "Audio":
        info.setdefault("video", None)
    video = options["video_key"]
    if video is not None:
        if not isinstance(video, list) or len(video) != 2 or not all(isinstance(v, str) for v in video):
            raise ValueError("Invalid saved video")
        task.video_key = video[0], video[1]
    if row["status"] == "paused":
        task.status, task.paused = "paused", True
        if hold := options["hold"]:
            if not isinstance(hold, str):
                raise ValueError("Invalid playlist group")
            task.playlist_hold = holds.setdefault(hold, hold)
    task.history_id = row["id"]
    token = options.get("claim_token")
    if isinstance(token, str) and re.fullmatch("[0-9a-f]{32}", token):
        task.claim_token = token
        task.restored_claim = True
    if isinstance(receipts := options.get("subtitle_receipts"), dict):
        task.subtitle_receipts = receipts
    # An invalid optional dependency cannot prevent an independent transfer.
    source = options.get("source")
    task.recovery_source_id = source if type(source) is int and 0 < source < task.history_id else 0
    task.saved_queue_state = task.status
    return task


class DownloadService:
    def __init__(self, app: "App") -> None:
        self.app = app
        self._queue_write: Future[list[int]] | None = None
        self._saving: dict[VideoDownloadTask, str] = {}
        self._waits: dict[int, tuple[VideoDownloadTask, int | None, float, int]] = {}
        self._removed: set[VideoDownloadTask] = set()
        self._retry_save = 0.0
        self._failed_saves = 0

    def _refused_store_policy(
        self, task: "VideoDownloadTask | None" = None, generation: int | None = None,
        *, captions: bool = False,
    ) -> bool:
        """Fail excluded or unreadable policy through the existing error path.

        ``task`` None = the link in the Download tab. ``captions``: caption files always come
        from the link downloader, so no address is exempt.
        """
        url, nothing_picked = "", False
        if task is None and not captions:
            url_var = getattr(self.app, "download_url_var", None)
            url = smtv_mod.clean_url(url_var.get()) if url_var is not None else ""
            nothing_picked = url_var is not None and not url
        elif task is not None and getattr(task, "format_info", None) and _is_smtv_task(task):
            url = smtv_mod.clean_url(task.url)
        try:
            distribution.require_link_download(url)
        except (distribution.StoreFeatureUnavailable, distribution.StoreBuildError) as error:
            if task is not None:
                self._post_terminal("error", task, str(error), generation)
            elif nothing_picked and isinstance(error, distribution.StoreFeatureUnavailable):
                _warn_no_link(self.app, str(error))  # Download pressed before a video was picked
            else:
                self.app.log(for_person(str(error), problem=True))
            return True
        return False

    def _cookies_setting(self, force_no_cookies: bool = False) -> str | None:
        """The log-in cookies setting a command is built with: None when a retry forbids them,
        "" when this run already found them unreadable."""
        if force_no_cookies:
            return None
        usable = usable_cookie_value(self.app, self.app.app_config.get("cookies_from_browser", ""))
        return private_cookies_copy(usable)  # yt-dlp rewrites the cookies file it is given

    def _note_cookie_failure(self, task: "VideoDownloadTask", error_text: str, what: str) -> bool:
        """Log that the browser cookies could not be read and remember it when it will stay so
        (a Chromium-family browser on Windows). True when it will stay so."""
        value = str(self.app.app_config.get("cookies_from_browser", "") or "").strip()
        for_good = cookies_unreadable_for_good(value, error_text)
        if for_good:
            remember_cookie_failure(self.app, value)
            line = f"--- Log-in cookies from {value} cannot be read (browser encryption) — retrying {what} without cookies ---"
        else:
            line = f"--- Could not read cookies from your browser (close it fully if it's open) — retrying {what} without cookies ---"
        self.app.download_events.put(("log", task, for_person(
            _("Log-in cookies could not be read."), detail=line, problem=True)))
        return for_good

    # Helpers exposed to the App
    def resolve_subtitle_lang(self, task: "VideoDownloadTask") -> str:
        if task.subtitle_lang:
            return task.subtitle_lang.strip()
        return automatic_caption_code(getattr(task, "caption_langs", None) or {}, task.detected_language)

    def build_subtitle_command(
        self, task: "VideoDownloadTask", lang: str, *, force_no_cookies: bool = False
    ) -> list[str]:
        name_number = getattr(task, "name_number", 0)
        return build_subtitle_command(
            task, lang,
            yt_dlp_path=self.app.yt_dlp_path(),
            bin_path=self.app.bin_path(),
            cookies_from_browser=self._cookies_setting(force_no_cookies),
            js_runtime_args=yt_dlp_js_args(self.app.yt_dlp_path()),
            number=name_number if isinstance(name_number, int) else 0,
        )

    def build_download_command(
        self, task: "VideoDownloadTask", *, force_no_cookies: bool = False
    ) -> list[str]:
        return build_download_command(
            task,
            yt_dlp_path=self.app.yt_dlp_path(),
            bin_path=self.app.bin_path(),
            sponsorblock_categories=list(self.app.app_config.get("sponsorblock_categories") or []),
            progress_template="%(progress)j",
            cookies_from_browser=self._cookies_setting(force_no_cookies),
            js_runtime_args=yt_dlp_js_args(self.app.yt_dlp_path()),
        )

    def maybe_update_yt_dlp(self, task: "VideoDownloadTask") -> None:
        """Mode "auto": update the user-writable yt-dlp copy before a download.

        At most once every 24 h (stamped in ``last_yt_dlp_update_check`` only
        when yt-dlp's updater ran to its end, so a timeout or a skipped run
        retries on the next download). Runs before this task's yt-dlp starts
        and never while another download runs (core.yt_dlp_update refuses
        then). The bundled yt-dlp is never written; see core.yt_dlp_update.
        """
        cfg = self.app.app_config
        if yt_dlp_update.update_mode(cfg) != yt_dlp_update.MODE_AUTO:
            return
        now = yt_dlp_update.now_utc()
        if not yt_dlp_update.auto_update_due(cfg.get("last_yt_dlp_update_check"), now):
            return
        events = self.app.download_events
        result = yt_dlp_update.update_cached_copy(
            log=lambda line: events.put(("log", task, for_details(line))),
        )
        if result.status == "unsupported":
            return
        # Unasked for, and tried again later: a failure here is no news for the person.
        events.put(("log", task, for_details("yt-dlp update: " + yt_dlp_update.result_text(result))))
        if not result.completed:
            return
        cfg["last_yt_dlp_update_check"] = now.isoformat()
        try:
            save_config(cfg)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to save the yt-dlp update time")

    def _hide_yt_dlp_offer_after(self, status: object) -> None:
        """A download that finished means yt-dlp works: take an earlier "may be
        out of date" offer down (main thread)."""
        hide = getattr(self.app, "hide_yt_dlp_offer", None)
        if status == "finished" and callable(hide):
            hide()

    def _offer_yt_dlp_update(self, reason: str) -> None:
        """Ask the UI to show the "may be out of date" bar (from any thread)."""
        offer = getattr(self.app, "offer_yt_dlp_update", None)
        post = getattr(self.app, "post_to_main", None)
        if callable(offer) and callable(post):
            post(lambda: offer(reason))

    def _warn_format_missing(self, kind: str) -> None:
        """Explain why a required audio/video format isn't selected.

        "Wait for formats to load" is only true while the lookup is still
        running (or hasn't been tried for this URL yet). Once the lookup
        has already run and failed -- an extractor rejecting the URL
        (Facebook/Instagram/X often need a logged-in session, or break
        outright when the site changes its page structure), a network
        error, a deleted/private video -- that message is a dead end: it
        tells the user to wait for something that will never finish, and
        the real reason (format_service already captured it) never
        reaches the download log the user is watching. Surface it in both
        places instead.
        """
        from tkinter import messagebox

        app = self.app
        reason = getattr(app, "format_lookup_error", "")
        video = kind == "video"
        if reason:
            # The title already says the link cannot be loaded; a lead sentence above the reason
            # said it a second time (real-click test, 2026-10-21).
            message = reason
            app.log(for_details(f"Download blocked -- format lookup failed: {english_error(reason)}"))
        elif video:
            message = _("Wait for formats to load, then select a video format.")
        else:
            message = _("Wait for formats to load, then select an audio format.")
        if reason:
            # The lookup itself failed (a deleted or private video, a site that needs a login):
            # nothing is "missing" that the user could pick.
            title = _("Cannot load this link")
        else:
            title = _("Missing video format") if video else _("Missing audio format")
            loading = _("Loading formats...")
            status = getattr(app, "format_status_var", None)
            if getattr(app, "format_lookup_after", None) is not None or (
                    status is not None and status.get() == loading):
                title, message = pgettext("download form", "Video link"), loading
        messagebox.showwarning(title, message, parent=app)

    def _caption_choice(self) -> str:
        """Subtitles or transcription? ``""`` = no question applies.

        Applies only when "Transcribe after download" is on, the loaded video is
        not an SMTV episode, and its latest format lookup found subtitles in the
        language the Subtitles combo resolves to (the same rule as the "Use
        captions instead" button). Returns ``"captions"``, ``"transcribe"`` or
        ``"cancel"``; a remembered "don't ask again" answer skips the dialog.
        No question while a format lookup is still pending (the subtitle data
        would belong to the previous link) or while a time range is set (the
        user wants that slice of the media, not only its subtitles).
        """
        from app.dialogs.caption_choice import (
            CHOICE_CANCEL, ask_caption_choice, remembered_choice,
        )
        from app.domain.languages import (
            SUBTITLE_LANGUAGES, caption_language_name, resolve_caption_kind,
            subtitle_language_label,
        )

        app = self.app
        auto_var = getattr(app, "auto_transcribe_var", None)
        if auto_var is None or not auto_var.get():
            return ""
        if getattr(app, "_smtv_episode", None) is not None:
            return ""
        if getattr(app, "format_lookup_after", None) is not None:
            return ""
        if not caption_shortcut_allowed(app):
            return ""
        sub_lang_var = getattr(app, "subtitle_lang_var", None)
        sub_lang_name = sub_lang_var.get() if sub_lang_var is not None else ""
        lang_code_csv = next((code for name, code in SUBTITLE_LANGUAGES if name == sub_lang_name), "")
        detected = getattr(app, "current_video_language", "") or ""
        kind = resolve_caption_kind(
            getattr(app, "current_video_caption_langs", None) or {},
            lang_code_csv, fallback_lang=detected,
        )
        if not kind:
            return ""
        remembered = remembered_choice(app.app_config)
        if remembered != "ask":
            return remembered
        # Shown in the question only: the stored choice and the codes stay English.
        language = (
            subtitle_language_label(sub_lang_name)
            if sub_lang_name and sub_lang_name != "Automatic" else (
                subtitle_language_label(caption_language_name(detected)) if detected
                else _("the detected language")
            )
        )
        answer, dont_ask = ask_caption_choice(app, kind=kind, language=language)
        if dont_ask and answer != CHOICE_CANCEL:
            app.app_config["download_caption_choice"] = answer
            try:
                save_config(app.app_config)
            except OSError:
                logger.exception("Failed to persist the subtitle choice")
        return answer

    @staticmethod
    def _saved_row(record: dict[str, Any], request: "VideoDownloadTask | None" = None) -> "VideoDownloadTask | None":
        """Reconstruct one saved transfer. Only an explicit prompt can use a legacy record."""
        from app.domain.tasks import VideoDownloadTask
        from core.watcher import is_media_file

        paths = record.get("output_paths")
        if (record.get("status") != "finished" or not isinstance(paths, list) or len(paths) != 1
                or not isinstance(paths[0], str) or not os.path.isabs(paths[0]) or "\x00" in paths[0]):
            return None
        path = paths[0]
        info = record.get("media_info")
        if info is None:
            # Older records describe only the output mode and container. A clip has
            # a trim badge AND a filename tag. Never match it to a full download.
            if request is None or record.get("format_label") != request.format_label:
                return None
            badge = _time_range_badge(request.section_start, request.section_end)
            title = record.get("title") or ""
            name = os.path.basename(path)
            if badge:
                suffix = _section_name_suffix(_download_sections_arg(request.section_start, request.section_end))
                if not title.endswith("  -  trim " + badge) or suffix not in name:
                    return None
            elif "  -  trim " in title or " (clip " in name:
                return None
            legacy_info: dict[str, Any] = dict(
                format_info=_media_choice(request), section_start=request.section_start,
                section_end=request.section_end, stamp=_media_stamp(path))
            info = legacy_info
        if (not isinstance(info, dict) or not isinstance(info.get("format_info"), dict)
                or "section_start" not in info or "section_end" not in info):
            return None
        row = VideoDownloadTask(
            record["url"], record["folder"], record["format_label"], info["format_info"],
            record.get("title") or os.path.basename(path), detected_language=record.get("detected_language") or "",
            section_start=info["section_start"], section_end=info["section_end"],
        )
        video = info.get("video_key")
        if isinstance(video, (list, tuple)) and len(video) == 2 and all(isinstance(v, str) and v for v in video):
            row.video_key = video[0], video[1]
        if request is not None and not _same_media(request, row):
            return None
        stamp = _saved_media_stamp(info.get("stamp"), path)
        if (not stamp or stamp != _media_stamp(path) or not stamp[1] or not stamp[2]
                or os.path.islink(path) or not os.path.isfile(path)
                or is_download_intermediate(path) or not is_media_file(path)):
            return None
        row.history_id = record["id"]
        row.completed_media = {download_guard.norm(path): stamp}
        row.completed_sample = _matching_sample(info.get("completed_sample"), path, stamp)
        row.saved_path = path
        row.status = "finished"
        row.progress = 100
        row.end_time = record.get("finished_at")
        row.auto_transcribe = bool(record.get("transcript_pending"))
        row.transcribe_language = info.get("transcribe_language")
        row.translate_to_english = bool(info.get("translate_to_english"))
        missing = info.get("missing_parts")
        row.missing_parts = missing if type(missing) is int and missing > 0 else 0
        spoken = info.get("audio_language")
        row.audio_language = spoken if isinstance(spoken, str) else None
        return row

    def _ask_saved(self, path: str, speech: bool, legacy: bool, missing: int = 0) -> str:
        """A local action is the default. Escape and closing the dialog do nothing."""
        import tkinter as tk
        from tkinter import ttk
        from app.dpi import place_over, px
        from app.theme.bidi_display import ltr_base
        from app.widgets.tabs import missing_parts_text

        dialog = tk.Toplevel(self.app)
        dialog.transient(self.app)
        dialog.title(pgettext("button", "Download"))
        result = "cancel"

        def pick(value: str) -> None:
            nonlocal result
            result = value
            dialog.destroy()

        body = ttk.Frame(dialog, padding=px(12))
        body.pack(fill="both", expand=True)
        note = _("This looks like the same download.") if legacy else _("Already downloaded.")
        ttk.Label(body, text=note, wraplength=px(460)).pack(anchor="w", pady=(0, px(6)))
        for text in (os.path.basename(path), os.path.dirname(path)):
            ttk.Label(body, text=ltr_base(text), wraplength=px(460)).pack(anchor="w")
        if missing:
            ttk.Label(body, text=with_mark("⚠", missing_parts_text(missing))).pack(anchor="w")
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(px(12), 0))
        local = ttk.Button(actions, text=pgettext("button", "Transcribe") if speech else pgettext("button", "Open"),
                           style="Accent.TButton", command=lambda: pick("use"))
        local.pack(side="right")
        ttk.Button(actions, text=_("Download again"), command=lambda: pick("again")).pack(side="right", padx=8)
        ttk.Button(actions, text=_("Cancel"), command=dialog.destroy).pack(side="left")
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        dialog.bind("<Return>", lambda event: event.widget.invoke() if isinstance(event.widget, ttk.Button) else None)
        place_over(dialog, self.app)
        dialog.grab_set()
        local.focus_set()
        self.app.wait_window(dialog)
        return result

    def _select_download(self, row: "VideoDownloadTask") -> None:
        app = self.app
        for iid, candidate in _app_attr(app, "download_row_map", {}).items():
            if candidate is row:
                app.download_tree.selection_set(iid)
                app.download_tree.see(iid)
                return

    def offer_saved(self, task: "VideoDownloadTask", on_used: "Callable[[], None] | None" = None) -> bool:
        """True consumes an interactive submission, leaving the transfer queue alone.

        ``on_used`` runs when the request was met without a transfer (not after Cancel)."""
        used = on_used or (lambda: None)
        if task.caption_only or task.make_subbed_video or task.partial_paths or task.pending_sources:
            return False
        app = self.app
        speech = bool(task.auto_transcribe)
        other: VideoDownloadTask | None = None
        for active in app.download_queue:
            if (active.status not in ("waiting", "running", "transcribing")
                    or active.caption_only or active.make_subbed_video
                    or (task.subtitles_enabled and (not active.subtitles_enabled
                                                    or task.subtitle_lang != active.subtitle_lang))
                    or not _same_media(task, active)):
                continue
            # A creator track can complete the row without producing any media.
            # Only an identical caption request can share that outcome.
            if task.captions_first or active.captions_first:
                if (task.captions_first != active.captions_first
                        or task.format_info.get("caption_formats") != active.format_info.get("caption_formats")
                        or _speech_choice(task) != _speech_choice(active)):
                    other = other or active
                    continue
            here = download_guard.norm(task.folder) == download_guard.norm(active.folder)
            transcribes = bool(active.auto_transcribe) or active.status == "transcribing"
            if not here or speech and transcribes and _speech_choice(task) != _speech_choice(active):
                # Another request for the same media: its own row, after this one. The history
                # below would offer this very row, which still works with its own options.
                other = other or active
                if here:
                    task.media_source = task.media_source or active
                continue
            if speech and not transcribes:
                active.auto_transcribe = True
                active.transcribe_language = task.transcribe_language
                active.translate_to_english = task.translate_to_english
                active.queue_options_dirty = True
                app.refresh_download_queue()
            self._select_download(active)
            used()
            return True
        if other is not None:
            return False
        history = _app_attr(app, "history")
        lookup = getattr(history, "matching_downloads", None)
        if lookup is None:
            return False
        try:
            key = _alias_key(task)
            matches = lookup(task.url, video_key=key) if key else lookup(task.url)
        except Exception:
            logger.exception("Could not look up saved downloads")
            return False
        # History verifies the media, not the requested subtitle sidecars.
        if task.subtitles_enabled:
            return False
        for record in matches:
            saved = self._saved_row(record, task)
            if saved is None or not saved.saved_path:
                continue
            path = saved.saved_path
            info = record.get("media_info")
            legacy = info is None or bool(info.get("legacy"))
            answer = self._ask_saved(path, speech, legacy, *filter(None, [saved.missing_parts]))
            if answer != "use":
                return answer != "again"
            if _changed_download(saved, path):
                app.log(for_person(_("The selected file changed. Choose it again."), problem=True))
                return True
            used()
            if not speech:
                app._open_file(path)
                return True
            row = next((item for item in app.download_queue if item.history_id == saved.history_id), saved)
            if row is saved:
                app.download_queue.append(row)
            else:
                row.completed_media = saved.completed_media
                row.completed_sample = saved.completed_sample
                row.video_key = saved.video_key
            row.auto_transcribe = True
            row.transcribe_language = task.transcribe_language
            row.audio_language = task.audio_language
            row.translate_to_english = task.translate_to_english
            row.transcript_paths = []
            row.transcript_error = ""
            row.status = "transcribing"
            row.end_time = None
            try:
                media = _media_info(row, path)
                if legacy:
                    media["legacy"] = True
                if not history.set_transcript_pending(row.history_id, True, media_info=media):
                    raise RuntimeError("Download history row was not found")
                app.enqueue_transcription_from_download(path, row.detected_language, source_download=row)
            except Exception as exc:
                row.status = row.transcript_error = "error"
                row.end_time = time.time()
                app.log(f"Could not start transcription: {exc}")
            app.refresh_download_queue()
            self._select_download(row)
            return True
        return False

    def enqueue_from_form(self, *, interactive: bool = True) -> None:
        """Read the download tab form, validate, build a task, and enqueue."""
        if self._refused_store_policy():
            return
        from tkinter import messagebox
        from app.domain.languages import SUBTITLE_LANGUAGES, resolve_caption_kind
        from app.domain.tasks import VideoDownloadTask

        app = self.app
        rate_var = app.__dict__.get("download_rate_limit_var")
        try:
            rate = (
                parse_download_rate_limit(rate_var.get()) if rate_var is not None
                else validate_download_rate_limit(
                    app.__dict__.get("app_config", {}).get("download_rate_limit_kib", 0)
                )
            )
        except ValueError as error:
            messagebox.showwarning(_("Invalid download speed"), str(error), parent=app)
            return
        url = smtv_mod.clean_url(app.download_url_var.get())
        mode = app.download_mode_var.get()
        audio_label = app.audio_format_var.get()
        video_label = app.video_format_var.get()
        output = app.output_format_var.get()
        if not url:
            _warn_no_link(app)
            return
        folder = _chosen_folder(app)
        if not folder:
            return
        was_offline = offline.is_offline()
        if not _may_go_online(app, "Downloading this link"):
            return
        if was_offline and not (
            getattr(app, "audio_format_map", None) or getattr(app, "video_format_map", None)
        ):
            # The link was not looked up while offline; turning the switch
            # off has just started that lookup, so there is no format yet.
            app.log(for_person(
                _("Wait for formats to load, then select an audio format.") if mode == "Audio" else
                _("Wait for formats to load, then select a video format."),
                detail="Work offline is off. The link is being looked up; click "
                       "Download again when its formats are listed."
            ))
            return

        make_subbed = _make_subbed_video_requested(app)
        if make_subbed and mode == "Audio":
            messagebox.showwarning(
                _("Video needed"),
                _("A subtitled video needs the picture. Choose "
                  "'Audio and video', or untick 'Make subtitled video'."),
                parent=app,
            )
            return

        # A download that will be transcribed, of a video that already has
        # subtitles in the chosen language: offer the seconds-long shortcut.
        # A subtitled video always runs Whisper, so it skips the offer.
        auto_var = getattr(app, "auto_transcribe_var", None)
        auto_requested = bool(auto_var.get() if auto_var is not None
                              else app.app_config.get("auto_transcribe_after_download"))
        choice = "" if make_subbed or not interactive else self._caption_choice()
        if choice == "cancel":
            return
        if choice == "captions":
            self.enqueue_caption_only_from_form()
            return

        # Resolve the SMTV episode up front: an SMTV page without any media
        # file leaves audio_format_map empty (a page without an mp3 gets the
        # "taken from the video" entry instead). The audio-format gate below
        # must not reject a video-mode download — so we need is_smtv before the
        # validation runs, not after it (as it used to be ordered).
        # Match the stashed episode against THIS url's page_url, not just
        # "is it some SMTV episode". The format lookup is debounced 800ms,
        # so a user who pastes SMTV url A, then replaces it with a DIFFERENT
        # SMTV url B and clicks Download before B's lookup fires, would
        # otherwise reuse episode A's CDN urls/transcript for B. A real
        # episode (fetch_episode) always carries its already-stripped
        # page_url, and url is stripped above, so reject the reuse only when
        # the episode HAS a page_url that disagrees — an episode with no
        # page_url (never produced in practice) keeps the old behaviour.
        raw_episode = getattr(app, "_smtv_episode", None)
        episode_page_url = (getattr(raw_episode, "page_url", "") or "").strip()
        smtv_episode: smtv_mod.SmtvEpisode | None = (
            raw_episode
            if isinstance(raw_episode, smtv_mod.SmtvEpisode)
               and smtv_mod.is_smtv_url(url)
               and (not episode_page_url or episode_page_url == url)
            else None
        )
        is_smtv = smtv_episode is not None
        if is_smtv and rate:
            messagebox.showwarning(
                _("Speed limit unavailable"),
                _("This site uses a direct downloader that cannot apply the speed limit. Clear the speed limit to download this link."),
                parent=app,
            )
            return

        # An audio format is only required when audio is actually downloaded:
        #   * "Audio" mode (audio-only output) always needs one;
        #   * a non-SMTV "Audio and video" download still merges a separate
        #     audio stream, so it needs one too.
        # An SMTV video download carries its audio inside the muxed video
        # file (there is no separate audio stream), so an empty audio map
        # must NOT block it.
        audio_required = mode == "Audio" or not is_smtv
        if audio_required and (not audio_label or audio_label not in app.audio_format_map):
            self._warn_format_missing("audio")
            return
        if mode == "Audio and video" and (not video_label or video_label not in app.video_format_map):
            self._warn_format_missing("video")
            return
        if not output:
            messagebox.showwarning(_("Missing output"), _("Select an output format."), parent=app)
            return

        # The saved folder can have gone stale (a USB/network drive that is
        # now unplugged, a read-only or no-longer-existing path). os.makedirs
        # and save_config can both raise OSError straight out of the Download
        # button callback; guard them so the non-technical operator gets an
        # actionable message instead of a console traceback / silent no-op.
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            _warn_folder(app, folder, e)
            return
        app.app_config["download_rate_limit_kib"] = rate
        app.app_config["download_folder"] = folder
        title = app.current_video_title or url
        subtitles_enabled = app.download_subtitles_var.get()
        sub_lang_name = app.subtitle_lang_var.get()
        sub_lang_code = next((code for name, code in SUBTITLE_LANGUAGES if name == sub_lang_name), "")
        app.app_config["download_subtitles_enabled"] = subtitles_enabled
        app.app_config["download_subtitle_lang"] = sub_lang_name
        try:
            save_config(app.app_config)
        except OSError:
            # The download itself can still proceed; only the preference
            # persistence failed. Log it (FB-01: never silent) and continue
            # rather than abort the enqueue the user explicitly asked for.
            logger.exception("Failed to persist download preferences")
        label_extra = f" + subs ({sub_lang_name})" if subtitles_enabled else ""
        format_label = f"{mode} -> {output}{label_extra}"
        format_info = {
            "mode": mode,
            # audio_label may be absent for an SMTV video-only clip; guard
            # the lookup so it never KeyErrors when audio isn't required.
            "audio": app.audio_format_map.get(audio_label),
            "video": app.video_format_map.get(video_label),
            "output": output,
        }

        # When the stashed episode was rejected (stale page_url != url, so
        # is_smtv is False) the format maps were NOT necessarily rebuilt yet —
        # the 800ms lookup for the new url may not have fired. The maps can
        # still hold the rejected episode's kind=='smtv' selector dicts (with
        # episode A's CDN url). Routing keys off _is_smtv_task, which trips on
        # ANY kind=='smtv' sub-dict, so leaving one in format_info would stream
        # the stale CDN file while writing this url's transcript. The 'episode'
        # key was already guarded above; scrub the audio/video selectors too so
        # no kind=='smtv' sub-dict survives into a non-SMTV task.
        if not is_smtv:
            for key in ("audio", "video"):
                sub = format_info.get(key)
                if isinstance(sub, dict) and sub.get("kind") == "smtv":
                    format_info[key] = None

        if (mode == "Audio" and not is_smtv
                and app.audio_format_map[audio_label].get("kind") == "best_audio"
                and len(app.audio_format_map) == 1
                and any(v.get("has_audio") for v in app.video_format_map.values())):
            app.log(for_details("No separate audio track is listed. Extracting audio from the video "
                                "uses extra bandwidth and temporary disk space."))

        if smtv_episode is not None:
            format_info["episode"] = smtv_episode
            format_label = f"SMTV {audio_label if mode == 'Audio' else video_label}"

        # Optional time-range slice (v1.0.3). Read both Start/End
        # entry vars, parse with the strict timecode parser, and pin
        # the result onto the task. Either bound may stay None (open-
        # ended on that side). When the URL is SMTV the slice is
        # ignored at run-time (smtv path streams the full CDN file)
        # — the warning is logged by core.integrations.smtv when the
        # download begins so the user sees it in the same console.
        raw_start = ""
        raw_end = ""
        start_var = getattr(app, "download_start_time_var", None)
        end_var = getattr(app, "download_end_time_var", None)
        if start_var is not None:
            try:
                raw_start = start_var.get()
            except Exception:  # noqa: BLE001
                raw_start = ""
        if end_var is not None:
            try:
                raw_end = end_var.get()
            except Exception:  # noqa: BLE001
                raw_end = ""
        section_start = _parse_timecode(raw_start)
        section_end = _parse_timecode(raw_end)
        # A mistyped bound ("0:00;60") must not silently download the whole
        # video: refuse the submission and say so, the same input the
        # Transcribe tab refuses. Blank and zero bounds stay "unset" below.
        if (raw_start.strip() and section_start is None) or (
            raw_end.strip() and section_end is None
        ):
            messagebox.showwarning(
                _("Invalid time range"),
                _("Invalid start time.") if (raw_start.strip() and section_start is None)
                else _("Invalid end time."),
                parent=app,
            )
            return
        # The fields default to "0:00:00"; treat a zero (or blank) bound as
        # "unset" so the default = the full video. A real 0:00:00 start is
        # the beginning anyway (== open-left) and a 0:00:00 end is
        # nonsensical, so collapsing both to None loses nothing.
        if not section_start:
            section_start = None
        if not section_end:
            section_end = None
        if section_start is not None and section_end is not None and section_end <= section_start:
            messagebox.showwarning(
                _("Invalid time range"), _("End time must be after start time."), parent=app,
            )
            return
        # Check bounds at/beyond the probed video length. A user can TYPE a
        # timecode past the end (the slider clamps, the entry field doesn't);
        # an end >= duration is just "to the end" so dropping it is exactly
        # equivalent, and a start >= duration is an empty slice that would
        # build a "*<dur>-" arg yt-dlp can't honour (it downloads nothing /
        # errors). Only act on a positive, known duration so a live/unknown
        # length (0) never touches a valid range. SMTV ignores the slice
        # entirely, so skip the guard there too.
        probed_duration = 0.0
        if not is_smtv:
            try:
                probed_duration = float(getattr(app, "_download_duration", 0.0) or 0.0)
            except (TypeError, ValueError):
                probed_duration = 0.0
        if probed_duration > 0:
            if section_start is not None and section_start >= probed_duration:
                messagebox.showwarning(_("Invalid time range"), _("Invalid start time."), parent=app)
                return
            if section_end is not None and section_end >= probed_duration:
                section_end = None
        any_range = section_start is not None or section_end is not None
        if any_range and rate and not is_smtv:
            app.download_events.put((
                "log", None, for_person(
                    _("Speed limit unavailable"), problem=True,
                    detail="This time range uses ffmpeg, which cannot apply the download speed limit; the transfer "
                           "may exceed the selected limit. Clear Start and End to limit the full download."),
            ))
            format_label += " (time range: speed limit unavailable)"

        # Decorate the visible title with the trim badge so the
        # Queue tab's File column shows the user what slice is
        # being downloaded — matches the spec's "trim 0:51 -> 1:25".
        decorated_title = title
        if any_range:
            badge = _time_range_badge(section_start, section_end)
            if badge:
                decorated_title = f"{title}  -  trim {badge}"

        if any_range and is_smtv:
            # The SMTV streamer doesn't honour --download-sections;
            # warn the user once via the existing log channel so
            # nobody silently gets a full clip when they asked for
            # a slice. The actual download is unchanged.
            smtv_mod.warn_time_range_unsupported(url)
            app.download_events.put(
                ("log", None, for_person(
                    _("Unavailable: {reason}", reason=_("Time range (optional)")), problem=True,
                    detail="Time-range download is not supported for Supreme Master "
                           "TV URLs in this release; downloading the full clip."))
            )

        caption_langs = (
            {} if is_smtv else getattr(app, "__dict__", {}).get("current_video_caption_langs") or {}
        )
        tasks_to_enqueue = [
            VideoDownloadTask(
                url, folder, format_label, format_info, decorated_title,
                subtitles_enabled=False if is_smtv else subtitles_enabled,
                subtitle_lang="" if is_smtv else sub_lang_code,
                detected_language=app.current_video_language,
                # "auto" makes the subtitle phase clean the rolling-caption
                # repeats out of its extra formats.
                caption_langs=caption_langs,
                caption_kind="" if is_smtv else resolve_caption_kind(
                    caption_langs,
                    sub_lang_code, fallback_lang=app.current_video_language or "",
                ),
                # SMTV ignores the slice at run-time but we still
                # store the values so .time_range_label() and any
                # later inspection see what the user asked for.
                download_rate_limit_kib=rate,
                section_start=section_start,
                section_end=section_end,
                make_subbed_video=make_subbed,
            )
        ]

        # Capture the options before the download or a model load can
        # outlast the selection. Only the Download tab trims this file.
        primary = tasks_to_enqueue[0]
        if _app_attr(app, "current_video_key_url") == url:
            primary.video_key = app.current_video_key
        primary.audio_language = None if is_smtv else _chosen_audio_language(format_info)
        primary.auto_transcribe = choice == "transcribe" or auto_requested
        if app.__dict__.get("transcribe_lang_var") is not None:
            primary.transcribe_language = app._selected_transcribe_language()
        if app.app_config.get("translate_to_english"):
            reason = app._translate_unsupported_reason()
            if reason:
                if make_subbed or primary.auto_transcribe:
                    app.log(for_person(about_file(title, reason), problem=True,
                                       detail=f"English translation skipped for this file: {reason}"))
            else:
                primary.translate_to_english = True

        def reset_range() -> None:
            # The time range belongs to one job, never to the next link. Back to the
            # tab's own "0:00:00" (= whole video), not "": blank boxes looked like
            # the range had been lost (screenshot reviews, 2026-10-21). A missing var
            # (e.g. headless test harness) is never fatal.
            for var, submitted in ((start_var, raw_start), (end_var, raw_end)):
                if var is not None:
                    try:
                        if var.get() == submitted:
                            var.set("0:00:00")
                    except Exception:  # noqa: BLE001
                        pass

        if (
            smtv_episode is not None
            and getattr(app, "smtv_download_all_parts_var", None) is not None
            and bool(app.smtv_download_all_parts_var.get())
            and smtv_episode.siblings
        ):
            # One page fetch per part (up to 30 s each): off the Tk thread,
            # the parts join the queue when they are ready.
            self._enqueue_smtv_siblings_async(
                smtv_episode,
                make_subbed_video=make_subbed,
                auto_transcribe=primary.auto_transcribe,
                transcribe_language=primary.transcribe_language,
                translate_to_english=primary.translate_to_english,
                mode=mode,
                video_label=video_label,
                folder=folder,
                format_label=format_label,
                output=output,
            )

        elif interactive and self.offer_saved(primary, reset_range):
            return

        for t in tasks_to_enqueue:
            app.download_queue.append(t)
        app.refresh_download_queue()

        reset_range()
        self.process_queue()

    def enqueue_caption_only_from_form(self) -> None:
        """"Use captions instead" shortcut button on the Download tab.

        Fetches only the existing captions for the pasted URL and converts
        them to the transcript formats chosen in Advanced settings,
        skipping the media download and the transcription queue entirely.
        Only ever offered (see App.update_caption_shortcut_state) when the
        most recent format lookup actually found a caption track in the
        resolved language, so the "no captions found" branch below should
        be rare -- it's a defensive re-check, not the primary UX path.
        """
        if self._refused_store_policy(captions=True) or not caption_shortcut_allowed(self.app):
            return
        from tkinter import messagebox

        from app.domain.languages import SUBTITLE_LANGUAGES, resolve_caption_kind
        from app.domain.tasks import VideoDownloadTask

        app = self.app
        rate_var = app.__dict__.get("download_rate_limit_var")
        try:
            rate = (
                parse_download_rate_limit(rate_var.get()) if rate_var is not None
                else validate_download_rate_limit(
                    app.__dict__.get("app_config", {}).get("download_rate_limit_kib", 0)
                )
            )
        except ValueError as error:
            messagebox.showwarning(_("Invalid download speed"), str(error), parent=app)
            return
        url = smtv_mod.clean_url(app.download_url_var.get())
        if not url:
            _warn_no_link(app)
            return
        folder = _chosen_folder(app)
        if not folder:
            return
        if not _may_go_online(app, "Fetching the subtitles of this link"):
            return
        if getattr(app, "_smtv_episode", None) is not None:
            # The shortcut button is hidden for SMTV URLs; this only
            # guards a stale click racing a URL change.
            return

        sub_lang_name = app.subtitle_lang_var.get()
        lang_code_csv = next(
            (code for name, code in SUBTITLE_LANGUAGES if name == sub_lang_name), ""
        )
        # A pending lookup means the caption metadata is not this link's (it belongs to the
        # previous link, or nothing has been read yet): no caption task until this link's
        # own lookup has found a track.
        lookup_pending = getattr(app, "format_lookup_after", None) is not None
        caption_langs = (
            {} if lookup_pending
            else getattr(app, "current_video_caption_langs", None) or {}
        )
        kind = resolve_caption_kind(
            caption_langs, lang_code_csv, fallback_lang=app.current_video_language
        )
        if not kind:
            messagebox.showwarning(
                _("No captions found"),
                _("No existing captions were found for this video in the "
                  "selected language."),
                parent=app,
            )
            return

        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            _warn_folder(app, folder, e)
            return
        app.app_config["download_rate_limit_kib"] = rate
        app.app_config["download_folder"] = folder
        # The saved caption choice can skip the question on the next launch.
        # Persist the language it was made for, just as a media download does.
        app.app_config["download_subtitle_lang"] = sub_lang_name
        subtitles_var = app.__dict__.get("download_subtitles_var")
        if subtitles_var is not None:
            app.app_config["download_subtitles_enabled"] = bool(subtitles_var.get())
        try:
            save_config(app.app_config)
        except OSError:
            logger.exception("Failed to persist caption download preferences")

        title = app.current_video_title or url
        display_lang = (
            sub_lang_name if sub_lang_name and sub_lang_name != "Automatic"
            else (app.current_video_language or "auto")
        )
        task = VideoDownloadTask(
            url, folder, f"Captions only ({display_lang})",
            {"mode": "Captions", "audio": None, "video": None, "output": "",
             "caption_video_id": app.__dict__.get("current_video_id", ""),
             "caption_formats": tuple(app.app_config.get("output_formats") or ["srt"])},
            f"{title} (captions only)",
            subtitles_enabled=True,
            subtitle_lang=lang_code_csv,
            detected_language=app.current_video_language,
            download_rate_limit_kib=rate,
            caption_only=True,
            caption_kind=kind,
            caption_langs=caption_langs,
        )
        if _app_attr(app, "current_video_key_url") == url:
            task.video_key = app.current_video_key
        app.download_queue.append(task)
        app.refresh_download_queue()
        self.process_queue()

    def _accept_write(self) -> None:
        """Apply a committed snapshot on Tk. Edits made since submission stay dirty."""
        write, self._queue_write = self._queue_write, None
        assert write is not None
        try:
            rows = write.result()
        except Exception:
            for task in self._saving:
                task.queue_options_dirty = True
            if not self._retry_save:
                logger.warning("Could not save the download queue")
                self.app.log(for_person(_("Could not save the download queue. Retrying."), problem=True))
            self._retry_save = time.monotonic() + 1
            self._failed_saves += 1
        else:
            self._retry_save = self._failed_saves = 0
            live = set(self.app.download_queue)
            for (task, state), row in zip(self._saving.items(), rows):
                if row:
                    task.history_id = row
                task.saved_queue_state = state if row else ""
                if not row and state == task.status == "waiting":
                    # A clear or terminal event won. Keep the request visible,
                    # but only an explicit Resume may create a replacement.
                    task.status, task.paused = "paused", True
                if state == "cancelled" or not row:
                    self._removed.discard(task)
                elif task not in live:
                    # Removed while the first INSERT was blocked. Retire the
                    # newly assigned ID even if the queue is already empty.
                    self._removed.add(task)
        finally:
            self._saving.clear()

    def save_queue(self, *, wait: bool = True) -> None:
        """One writer at a time. Only an explicit flush waits for its receipt."""
        if self._queue_write is not None:
            if not wait and not self._queue_write.done():
                return
            self._accept_write()
        if not wait and self._retry_save and time.monotonic() < self._retry_save:
            return
        history = _app_attr(self.app, "history")
        if history is None:
            return
        tasks = {}
        changes = []
        try:
            for task in [*self.app.download_queue, *self._removed]:
                state = "cancelled" if task in self._removed else task.status
                if state == "running":
                    if not task.queue_options_dirty or not task.history_id:
                        continue
                elif state not in ("waiting", "paused", "cancelled"):
                    continue
                elif state == task.saved_queue_state and not task.queue_options_dirty:
                    continue
                if state == "paused" and task.history_id and not task.saved_queue_state:
                    continue  # a cleared pause has no row left to update
                if state == "cancelled" and not task.saved_queue_state:
                    continue
                if not _public_link(task.url):
                    task.queue_options_dirty = False  # never written, so nothing to wait for
                    continue
                task.queue_options_dirty = True
                try:
                    options = "" if state == "cancelled" else _queue_options(task)
                except (AttributeError, TypeError, ValueError):
                    logger.warning("Could not save a download's options")
                    task.queue_options_dirty = False
                    continue
                tasks[task] = state
                row = 0 if state == "waiting" and not task.saved_queue_state else task.history_id
                changes.append((row, task.url, task.title, task.folder, task.format_label,
                                state, options))
        except Exception:
            logger.warning("Could not save the download queue")
            return
        if not changes:
            self._retry_save = 0
            return
        from core._threads import safe_thread

        self._saving = tasks
        for task in tasks:
            task.queue_options_dirty = False
        result = self._queue_write = Future[list[int]]()

        def write() -> None:
            try:
                result.set_result(history.queue_downloads(changes))
            except Exception as exc:
                result.set_exception(exc)

        try:
            safe_thread(write, name="download-queue-save")
        except Exception as exc:
            result.set_exception(exc)
        if wait:
            self._accept_write()

    def flush_pending_queue(self) -> None:
        """An immediate exit after removing the last row has no active-job prompt."""
        if self._queue_write is not None or self._retry_save or self._removed:
            self.save_queue()

    def save_before_exit(self) -> None:
        """Retry dirty writes, then check that History still holds the promised jobs."""
        self.save_queue()
        history = self.app.history
        if history is None:
            return
        try:
            saved = history.saved_download_states()
        except Exception:
            logger.warning("Could not verify saved downloads")
            saved = None
        for task in self.app.download_queue:
            if task.status not in ("waiting", "running", "paused") or not task.saved_queue_state:
                continue
            if saved is None:
                task.queue_options_dirty = True
            else:
                task.saved_queue_state = saved.get(task.history_id, "")

    def recovery_candidates(self) -> list[dict[str, Any]]:
        """Count only restorable jobs. Online and Store checks belong after consent."""
        history = self.app.history
        if history is None:
            return []
        valid, damaged = [], []
        for row in history.interrupted_downloads():
            try:
                task = _recover_download(row, {})
                if _is_smtv_task(task) and not smtv_mod.is_smtv_url(task.url):
                    raise ValueError("Invalid saved video link")
            except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
                damaged.append(row)
            else:
                valid.append(row)
        if damaged:
            try:
                if not history.mark_damaged_downloads(damaged, _("The app could not read the saved download settings.")):
                    return valid  # All were repaired or removed since the snapshot.
            except Exception:
                # A busy database must not suppress the other candidates.
                logger.warning("Could not mark damaged downloads in History")
            self.app.log(for_person(_(
                "Some downloads could not be restored. Check History for details."
            ), problem=True))
        return valid

    def restore_queue(self, rows: list[dict[str, Any]], accepted: bool) -> None:
        history = self.app.history
        if history is None:
            return
        live = {t.history_id for t in self.app.download_queue}
        rows = [row for row in rows if row["id"] not in live]
        if not accepted:
            history.answer_download_offer(rows, False)
            return
        holds: dict[str, object] = {}
        tasks: dict[int, VideoDownloadTask] = {}
        allowed = []
        refusals: set[str] = set()
        for row in rows:
            try:
                task = _recover_download(row, holds)
                smtv = _is_smtv_task(task)
                if smtv and not smtv_mod.is_smtv_url(task.url):
                    continue
                distribution.require_link_download(task.url if smtv else "")
            except (distribution.StoreFeatureUnavailable, distribution.StoreBuildError) as error:
                if str(error) not in refusals:
                    refusals.add(str(error))
                    self.app.log(for_person(str(error), problem=True))
                continue
            except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
                logger.warning("Ignoring a damaged download queue entry")
                continue
            tasks[task.history_id] = task
            allowed.append(row)
        # A mixed batch still follows the single decision for the whole restore.
        if not allowed or (any(not task.paused for task in tasks.values())
                           and not _may_go_online(self.app, "Downloading this link")):
            return
        if _app_attr(self.app, "_closing", False):
            return
        # The online question can also run the event loop. Never adopt a live
        # row twice or start a second copy of an identical request made meanwhile.
        live = {t.history_id for t in self.app.download_queue}
        pending = []
        duplicates = []
        for row in allowed:
            key = row["id"]
            if key in live:
                continue
            task = tasks[key]
            if not task.paused and any(
                active.status in ("waiting", "running", "transcribing")
                and _same_media(task, active)
                and download_guard.norm(task.folder) == download_guard.norm(active.folder)
                and all(getattr(task, field) == getattr(active, field) for field in _QUEUE_FIELDS)
                and task.format_info.get("caption_formats") == active.format_info.get("caption_formats")
                for active in self.app.download_queue
            ):
                duplicates.append(row)
                continue
            source = task.recovery_source_id
            if 0 < source < key:
                earlier = tasks.get(source)
                if earlier is None:
                    try:
                        matches = history.matching_downloads(task.url, video_key=_alias_key(task))
                        record = next((r for r in matches
                                       if r["id"] == source and r.get("media_info")), None)
                        if record:
                            earlier = self._saved_row(record, task)
                    except Exception:
                        logger.warning("Could not verify earlier download")
                if (earlier is not None and isinstance(earlier.folder, str) and _same_media(task, earlier)
                        and download_guard.norm(earlier.folder) == download_guard.norm(task.folder)):
                    task.media_source = earlier
            pending.append(row)
        if duplicates:
            history.answer_download_offer(duplicates, False)
        claimed = history.answer_download_offer(pending, True)
        for row in pending:
            key = row["id"]
            if key in claimed:
                self.app.download_queue.append(tasks[key])
        if claimed:
            self.app.refresh_download_queue()
            self.process_queue()

    def enqueue_entries(
        self, entries: list[Entry], *, mode: str, output: str, folder: str, rate: int,
        auto_transcribe: bool, language: str | None, translate: bool,
        captions_first: bool = False, caption_formats: tuple[str, ...] = ("srt",),
    ) -> bool:
        """Append a single, explicit picker snapshot. Never consult the current link or formats."""
        from app.domain.tasks import VideoDownloadTask
        from app.services.playlist_service import MAX_SELECTED

        app = self.app
        if self._refused_store_policy(captions=True) or not _may_go_online(app, "Downloading this link"):
            return False
        if not 1 <= len(entries) <= MAX_SELECTED or not folder or _app_attr(app, "_closing", False):
            return False
        video = mode == "Audio and video"
        if mode not in ("Audio", "Audio and video") or output not in (
            ("mp4", "webm", "mkv") if video else ("mp3", "m4a", "aac", "opus", "flac", "wav")
        ):
            return False
        tasks = []
        for entry in entries:
            task = VideoDownloadTask(
                entry.url, folder, f"{mode} -> {output}",
                {"mode": mode, "audio": {"kind": "best_audio"},
                 "video": {"kind": "best_video"} if video else None, "output": output},
                entry.title, download_rate_limit_kib=rate,
            )
            task.video_key = entry.site, entry.id
            task.from_playlist = True
            task.captions_first = captions_first
            if captions_first:
                task.format_info.update(caption_formats=caption_formats, caption_video_id=entry.id)
            task.auto_transcribe = auto_transcribe
            task.transcribe_language = language
            task.translate_to_english = translate
            tasks.append(task)
        app.download_queue.extend(tasks)
        app.refresh_download_queue()
        self.process_queue()
        return True

    _next_download = 0.0
    _last_failure = ""
    _failure_count = 0

    def _playlist_result(self, task: VideoDownloadTask, error: str = "") -> None:
        """The ordinary queue timer retries after the gap, including during native dialogs."""
        if not getattr(task, "from_playlist", False):
            self._failure_count = 0
            return
        self._next_download = time.monotonic() + 2
        low = error.casefold()
        reason = ""
        if any(cue in low for cue in ("http error 429", "too many requests", "rate limit", "rate-limit")):
            reason = "rate"
        elif error and not any(cue in low for cue in ("private video", "video is private", "deleted", "removed")):
            reason = classify_download_error(error)
        if reason not in ("rate", "login_required", "network"):
            self._failure_count = 0
            return
        self._failure_count = self._failure_count + 1 if self._last_failure == reason else 1
        self._last_failure = reason
        if self._failure_count < 3:
            return
        self._hold_playlist(reason)

    def _hold_playlist(self, reason: str) -> None:
        self._failure_count = 0
        hold = uuid.uuid4().hex
        held = False
        for row in self.app.download_queue:
            if row.status == "waiting" and getattr(row, "from_playlist", False):
                row.playlist_hold = hold
                row.status = "paused"
                row.paused = True
                held = True
        if held:
            why = {"offline": _("Work offline is on."), "rate": _("The site is limiting downloads."),
                   "login_required": _("The site requires sign-in."),
                   "network": _("Check your network connection.")}[reason]
            self.app.log(for_person(_(
                "{reason} Playlist downloads paused. Select a paused download and press Resume.",
                reason=why,
            ), problem=True))

    # Driver
    def process_queue(self) -> None:
        app = self.app
        # Don't start a new download once shutdown has begun (Audit P2-5).
        if getattr(app, "_closing", False):
            return
        if self._queue_write is not None or self._retry_save:
            if self._queue_write is not None and not self._queue_write.done():
                return
            if self._queue_write is None and time.monotonic() < self._retry_save:
                return
            # Collect the receipt and paint a pause if History was cleared.
            app.refresh_download_queue()
            if self._queue_write is not None or self._retry_save and self._failed_saves < 2:
                return
        # History that cannot be written (full disk, long lock) must not hold up the download.
        unsaved = self._failed_saves >= 2 or _app_attr(app, "history") is None
        if app.download_current or time.monotonic() < self._next_download:
            return
        task = next((t for t in app.download_queue
                     if t.status == "waiting" and not _awaits_media(t, app.download_queue)), None)
        if not task or getattr(task, "queue_options_dirty", False) and not unsaved:
            return
        if getattr(task, "from_playlist", False) and offline.is_offline():
            self._hold_playlist("offline")
            app.refresh_download_queue()
            return

        app.download_current = task
        self._subtitle_status_owner = id(task)  # keep the label's owner after the slot clears
        generation = getattr(task, "queued_generation", None) or getattr(task, "_run_generation", 0) + 1
        task.queued_generation = None
        task._run_generation = generation
        task.status = "running"
        task.progress = 0
        import time as _t  # local to avoid shadow on type-checking

        task.start_time = _t.time()
        # Re-run path: clear a frozen end_time so the counter starts
        # incrementing again for the second attempt.
        task.end_time = None
        task.transcript_paths = []  # the earlier run's transcript is not this run's
        app.refresh_download_queue()

        path, source = _source_media(task), getattr(task, "media_source", None)
        task.media_source = None
        if path and source is not None:
            task.completed_media = dict(source.completed_media)
            task.completed_sample = _matching_sample(
                source.completed_sample, path, task.completed_media.get(download_guard.norm(path)))
            task.video_key = source.video_key or task.video_key
            task.missing_parts = source.missing_parts
            self._start_history(task)
            self._finish(task, "finished", path)
            return

        from core._threads import safe_thread
        try:
            safe_thread(self._run_task, args=(task, generation), name="download-task")
        except Exception as exc:
            # No worker can post an error. Leave the next launch to the
            # queue tick so repeated failures do not recurse through _finish.
            app.download_current = None
            task.status = "error"
            task.end_time = _t.time()
            if getattr(app, "__dict__", {}).get("_star_longest"):
                app._star_queue_end()
            self._finish_history(task, "error", [], error=str(exc))
            app.log(for_person(about_file(getattr(task, "title", "") or "", str(exc)), detail=str(exc), problem=True))
            app.refresh_download_queue()

    def _post_terminal(
        self, kind: str, task: "VideoDownloadTask", payload: Any, generation: int | None,
        *, output_paths: list[str] | None = None,
    ) -> None:
        """Post a ``done`` / ``done_full`` / ``error`` event for one run of
        ``task``. The event carries the run's generation, so the poll can
        tell an event of a run that a pause + resume has since replaced from
        one of the run it is finalising (the event waits in the queue for up
        to one poll tick; the worker-side generation checks cannot take back
        an event already posted). ``None`` marks an event no run owns, which
        is always honoured."""
        event = _RunEvent(kind, task, payload, generation)
        event.output_paths = output_paths
        # The transfer thread still owns this result. Capture the evidence
        # before the UI can defer transcription for a model download.
        if kind == "done_full" and payload.get("status") == "finished" and payload.get("saved_path"):
            automatic = getattr(task, "auto_transcribe", None)
            if automatic is None:
                automatic = _app_attr(self.app, "app_config", {}).get("auto_transcribe_after_download")
            if automatic or getattr(task, "make_subbed_video", False):
                from core.media_audio import selected_digest

                path = payload["saved_path"]
                key = download_guard.norm(path)
                stamp = (getattr(task, "completed_media", None) or {}).get(key)
                if stamp and not _stop_requested(task, generation):
                    digest = selected_digest(Path(path), (stamp[2], stamp[3], stamp[1]))
                    if digest and not _stop_requested(task, generation):
                        task.completed_sample = key, tuple(stamp), digest
        # History must survive an exit or a lost queue event. The poll
        # still reconciles late stops, missing files and chained jobs.
        if getattr(task, "history_id", 0) and _app_attr(self.app, "history") is not None:
            if kind == "done_full" and payload.get("status") == "finished":
                saved, ambiguous = self._download_result(task, payload.get("saved_path"))
                if saved or ambiguous:
                    with task._history_lock:
                        if not _stop_requested(task, generation):
                            if saved:
                                pending = getattr(task, "auto_transcribe", None)
                                if pending is None:
                                    pending = _app_attr(self.app, "app_config", {}).get("auto_transcribe_after_download")
                                self._finish_history(
                                    task, "finished", output_paths or [saved],
                                    transcript_pending=bool(pending and not task.caption_only and not task.make_subbed_video),
                                )
                            else:
                                self._finish_history(
                                    task, "error", [],
                                    error=plain(_("The downloaded file could not be identified in the folder.")),
                                )
            elif kind == "error" and output_paths:
                with task._history_lock:
                    if not _stop_requested(task, generation):
                        self._finish_history(task, "error", output_paths, error=str(payload))
        self.app.download_events.put(event)

    def _refused_offline(self, task: "VideoDownloadTask", generation: int | None = None) -> bool:
        """Work offline is on: report it for ``task`` and start nothing.

        Asked before each yt-dlp start, so a task queued earlier, or one
        that was waiting (yt-dlp update, subtitle phase) when the switch
        was turned on, does not start a new download. A delayed refusal
        belongs to the run that checked the switch.
        """
        if generation is None:
            generation = getattr(task, "_run_generation", 0)
        if not offline.is_offline():
            return False
        self._post_terminal("error", task, offline.refused("downloading this link"), generation)
        return True

    def _run_task(self, task: "VideoDownloadTask", generation: int | None = None) -> None:
        initial = int(getattr(task, "_run_generation", 0) or 0)
        if generation is not None and initial != generation:
            return
        if self._refused_store_policy(task, initial):
            return
        app = self.app
        if self._refused_offline(task, initial):
            return
        if getattr(task, "_run_generation", 0) != initial:
            return
        # Per-run generation token. Pause tree-kills the process but the old
        # _run_task daemon keeps draining stdout, then runs its finally:
        # _reap_process(task.process). A resume re-uses the SAME task object
        # and spawns a NEW _run_task that assigns task.process = Popen(...).
        # If the old finally then reads task.process it would see (and
        # tree-kill) the freshly-respawned process — a silently dead resume.
        # Bump + capture a generation so the finally only reaps/nulls when
        # task.process still belongs to THIS run. (Mirrors the per-worker
        # token the transcription side already uses.)
        if generation is None:
            my_gen = initial + 1
            task._run_generation = my_gen
        else:
            my_gen = generation
        if task._run_generation != my_gen:
            return
        self._subtitle_status(task, "", my_gen)
        self._subtitle_note(task, "", my_gen)

        # Serialize the decision to insert with publication of the row ID.
        # A resumed worker can arrive while the first insert is still in
        # progress. A reentrant callback shares that pending insert.
        if _app_attr(app, "history") is not None:
            with task._history_lock:
                if task._run_generation != my_gen:
                    return
                if not task._history_opening:
                    task._history_opening = True
                    try:
                        self._start_history(task)
                    finally:
                        task._history_opening = False
                    # The click may have arrived before the insert returned
                    # its ID. A queued resume will reopen this row on dispatch.
                    if task.paused or task.status == "waiting" and task.queued_generation is not None:
                        self._finish_history(task, "paused", [])
                    elif task.cancelled:
                        self._finish_history(task, "cancelled", [])
            if task._run_generation != my_gen:
                return
        # Acquiring the OS request may block. Claim the run first so a
        # pause and resume during acquisition cannot revive this run.
        with keep_awake():
            if getattr(task, "paused", False) and not getattr(task, "cancelled", False):
                return
            self._run_claimed_task(task, my_gen)

    def _run_claimed_task(self, task: "VideoDownloadTask", my_gen: int) -> None:
        app = self.app

        def _superseded() -> bool:
            # A pause+resume re-uses the SAME task object and spawns a NEW
            # _run_task that bumps _run_generation. If that happened while
            # THIS run was blocked (yt-dlp update check, subtitle drain),
            # the paused flag alone can't identify this run as stale —
            # resume already cleared it — but the generation can. A stale
            # run must stay silent and launch nothing, or it would start
            # a duplicate download concurrently with the fresh run.
            return getattr(task, "_run_generation", my_gen) != my_gen

        if _superseded():
            return

        task._download_refused = False
        # Registered while this run's yt-dlp works, so an update of the
        # user-writable copy never runs during it (core.yt_dlp_update). The
        # registration waits for an update that is already running, so it
        # sits right after maybe_update_yt_dlp (which must run unregistered,
        # or it would refuse itself as "busy") and BEFORE the pause / cancel
        # guards: a pause or cancel landing during that wait is still caught.
        # Unregistered in the finally, after the process is reaped.
        run_key = object()

        def _prepare_downloader() -> None:
            # A slow sleep request can outlast a pause or cancellation.
            # Leave reporting and partial cleanup to the phase guards below.
            if not _launch_stopped(task, my_gen):
                self.maybe_update_yt_dlp(task)
            if not _stop_requested(task, my_gen):
                yt_dlp_update.begin_download(run_key)

        if getattr(task, "caption_only", False):
            try:
                _prepare_downloader()
                # Same pre-start guard the media path already has (below):
                # a pause landing during maybe_update_yt_dlp's up-to-60s
                # blocking wait has no process to kill (caption-only hasn't
                # spawned yt-dlp yet), so pause_download only sets the flag
                # and frees the slot -- without this check the run would
                # still launch its own yt-dlp afterward, writing caption
                # files for a task the user paused, and a fast resume in
                # that window would launch a SECOND concurrent yt-dlp onto
                # the same task.process slot. A cancel landing in the same
                # window needs the same treatment: report the stop exactly
                # like every other cancel path in this file does, and
                # launch nothing (the superseded check stays first -- a
                # newer run owns all reporting then).
                if _superseded():
                    return
                if task.cancelled:
                    self._subtitle_status(task, pgettext("subtitles", "cancelled"), my_gen)
                    self._post_terminal("done", task, "cancelled", my_gen)
                    return
                if getattr(task, "paused", False):
                    return
                if self._refused_offline(task, my_gen):
                    return
                self._run_caption_only_task(task, run_generation=my_gen)
            except Exception as e:  # noqa: BLE001
                if not _superseded():
                    self._post_terminal("error", task, str(e), my_gen)
            finally:
                _finalize_owned_process(task, my_gen)
                yt_dlp_update.end_download(run_key)
            return

        if _is_smtv_task(task):
            # A pause that lands before SMTV streaming starts must not keep
            # streaming: pause_download() already released the slot, so
            # continuing here would fetch from the CDN for a task the user
            # explicitly paused -- possibly concurrently with the next waiting
            # download process_queue() just started in that freed slot. The
            # generation check covers the resume race: pause then fast resume
            # clears the flag while this run was still blocked, and only a
            # newer run's bump proves this one stale. Matches the pre-start
            # pause guard the media path already has (lines 1246-1247).
            if _superseded():
                return
            if task.cancelled:
                self._post_terminal("done", task, "cancelled", my_gen)
                return
            if getattr(task, "paused", False):
                return
            try:
                # Reports its own terminal event, with the media path's staleness contract:
                # a newer run owns all reporting for this task object.
                self._run_smtv_with_fallback(task, my_gen, run_key)
            finally:
                _finalize_owned_process(task, my_gen)
            return

        try:
            _prepare_downloader()

            # A pause that landed before the media phase starts must not
            # keep downloading: pause_download() already tree-killed the
            # process (if any) and released the single-download slot, so
            # continuing here would fetch subtitles / start a full media
            # download for a task the user explicitly paused — possibly
            # concurrently with the next waiting download process_queue()
            # just started in that freed slot. The generation check covers
            # the resume race: pause then fast resume clears the flag while
            # this run was still blocked, and only a newer run's bump
            # proves this one stale. A cancel landing in the same window
            # is the stop this guard historically missed: cancel sets no
            # generation, so without an explicit check the run fell
            # through to _media_phase and downloaded the whole video for
            # a task the user had already cancelled (possibly alongside
            # the next task, if the stop path freed the slot). Report the
            # stop the way every other cancel path here does, then bail.
            if _superseded():
                return
            if task.cancelled:
                # A resumed task still has its earlier run's partial files.
                self.remove_partial_files(task)
                self._post_terminal("done", task, "cancelled", my_gen)
                return
            if getattr(task, "paused", False):
                return
            if self._refused_offline(task, my_gen):
                return

            if getattr(task, "captions_first", False):
                if (self._try_playlist_captions(task, my_gen) or _superseded() or task.paused
                        or getattr(task, "app_closing", False)):
                    return
                if task.cancelled:
                    self._post_terminal("done", task, "cancelled", my_gen)
                    return
                if self._refused_offline(task, my_gen):
                    return

            if task.subtitles_enabled and not task.cancelled:
                reported_cancel = self._subtitle_phase(task, run_generation=my_gen)
                # Re-check after the subtitle phase: a pause during it only
                # kills the subtitle process, and without this the media
                # download would still run. A cancel landing after
                # _subtitle_phase's own post-wait check — i.e. during its
                # slow extras-conversion loop — must be REPORTED, not just
                # bailed on: every other cancel arm in this file posts
                # "done cancelled", and a silent return here would leave the
                # stop unreported (row/slot/history rely on the worker's
                # event, same contract the pre-start guard got in f58a4be).
                # _subtitle_phase returns True when it already posted that
                # event (cancel during its process drain), so each stop
                # still reports exactly once; superseded stays first (a
                # newer run owns all reporting) and pause keeps its silent
                # contract (pause_download owns the row/slot/reporting).
                if _superseded():
                    return
                if task.cancelled:
                    self.remove_partial_files(task)
                    if not reported_cancel:
                        self._subtitle_status(task, pgettext("subtitles", "cancelled"), my_gen)
                        self._post_terminal("done", task, "cancelled", my_gen)
                    return
                if getattr(task, "paused", False):
                    return
                if self._refused_offline(task, my_gen):
                    return

            self._media_phase(task, run_generation=my_gen)
        except Exception as e:  # noqa: BLE001
            if not _superseded():
                # The app's own refusal (a file already there, a playlist link) is not a failed download.
                task._download_refused = isinstance(e, DownloadRefused)
                self._post_terminal("error", task, str(e), my_gen)
        finally:
            _finalize_owned_process(task, my_gen)
            yt_dlp_update.end_download(run_key)

    def _enqueue_smtv_siblings_async(
        self, episode: smtv_mod.SmtvEpisode, *,
        make_subbed_video: bool = False, transcribe_language: str | None = None,
        translate_to_english: bool = False, auto_transcribe: bool | None = None, **kwargs: Any,
    ) -> None:
        """Build the other parts' tasks on a worker thread, then queue them on
        the Tk thread (the main window stayed frozen while every part page
        was fetched)."""
        from core._threads import safe_thread

        app = self.app
        app.download_events.put((
            "log", None,
            f"Supreme Master TV: looking up {len(episode.siblings)} more part(s)...",
        ))

        def _add(tasks: list["VideoDownloadTask"]) -> None:
            if getattr(app, "_closing", False):
                return
            for t in tasks:
                t.make_subbed_video = make_subbed_video
                t.auto_transcribe = auto_transcribe
                t.transcribe_language = transcribe_language
                t.translate_to_english = translate_to_english
                app.download_queue.append(t)
            app.refresh_download_queue()
            self.process_queue()

        def _work() -> None:
            tasks = self._build_smtv_sibling_tasks(episode, **kwargs)
            if tasks:
                app.post_to_main(lambda: _add(tasks))

        safe_thread(_work, name="smtv-siblings")

    def _build_smtv_sibling_tasks(
        self,
        episode: smtv_mod.SmtvEpisode,
        *,
        mode: str,
        video_label: str,
        folder: str,
        format_label: str,
        output: str,
    ) -> list["VideoDownloadTask"]:
        """One VideoDownloadTask per sibling part.

        Each sibling page is fetched in this thread (one HTTP GET per part,
        up to 30 s each: run it off the Tk thread) so the per-task
        format_info carries the part-specific CDN URLs. The current episode is NOT included; the
        caller already enqueued it.
        """
        from app.domain.tasks import VideoDownloadTask

        # Detect chosen mode against the parent episode's format_info
        chosen_mode_video = None
        chosen_mode_audio = None
        if mode == "Audio":
            chosen_mode_audio = "audio"
        else:
            quality_lookup = {
                "HD 1080p": "video-1080",
                "HD 720p":  "video-720",
                "SD 396p":  "video-396",
            }
            chosen_mode_video = quality_lookup.get(video_label, "video-best")

        sibling_tasks: list["VideoDownloadTask"] = []
        for sib in episode.siblings:
            try:
                sib_episode = smtv_mod.fetch_episode(sib.url, timeout=30.0)
            except smtv_mod.SmtvError as e:
                self.app.download_events.put(
                    ("log", None, f"SMTV sibling fetch failed for {sib.url}: {e}")
                )
                continue

            try:
                if chosen_mode_audio:
                    # The part's own mp3, else the sound of one of its videos.
                    source = smtv_mod.audio_choice(sib_episode)
                    if source is None:
                        raise smtv_mod.SmtvError(f"no audio or video file for {sib.url}")
                    sib_format = {
                        "mode": "Audio",
                        "audio": {
                            "kind": "smtv",
                            "mode": "audio" if source.quality == "audio" else smtv_mod.AUDIO_FROM_VIDEO,
                            "quality": source.quality, "url": source.download_url,
                        },
                        "video": None,
                        "output": output,
                        "episode": sib_episode,
                    }
                else:
                    sib_url = smtv_mod.best_url_for_mode(sib_episode, chosen_mode_video or "video-best")
                    sib_format = {
                        "mode": "Audio and video",
                        "audio": None,
                        "video": {
                            "kind": "smtv", "mode": chosen_mode_video or "video-best",
                            "quality": chosen_mode_video or "video-best",
                            "url": sib_url,
                        },
                        "output": output,
                        "episode": sib_episode,
                    }
            except smtv_mod.SmtvError as e:
                self.app.download_events.put(
                    ("log", None, f"SMTV sibling mode unavailable for {sib.url}: {e}")
                )
                continue

            sibling_tasks.append(
                VideoDownloadTask(
                    sib.url,
                    folder,
                    f"{format_label} (part {sib.part})" if sib.part else format_label,
                    sib_format,
                    sib_episode.title,
                    subtitles_enabled=False,
                    subtitle_lang="",
                    detected_language="",
                )
            )

        return sibling_tasks

    def _run_smtv_task(
        self, task: "VideoDownloadTask", *, run_generation: int | None = None
    ) -> None:
        """Direct CDN download for an SMTV task, bypassing yt-dlp.

        The format_info dict (built by format_service._apply_smtv_formats
        and ratified by enqueue_from_form) holds the chosen mode and the
        CDN URL. We stream chunks, post progress events into the existing
        download_events queue, atomic-rename .part -> final, and (if the
        episode has an article-text transcript) write <base>.txt
        alongside. On completion we emit done_full so the
        auto-transcribe-after-download wiring works the same way as the
        YouTube flow.
        """
        app = self.app
        info = task.format_info or {}
        chosen = info.get("audio") if info.get("mode") == "Audio" else info.get("video")
        if not isinstance(chosen, dict) or chosen.get("kind") != "smtv":
            raise RuntimeError("SMTV task missing chosen format")
        cdn_url = chosen.get("url")

        # Try to recover the parsed episode (preferred path), else
        # re-fetch on the worker thread. fetch_episode raises on
        # failure, so `episode` is always a real SmtvEpisode after
        # this block.
        cached = info.get("episode")
        if isinstance(cached, smtv_mod.SmtvEpisode):
            episode: smtv_mod.SmtvEpisode = cached
        else:
            if _skip_network_launch(task, run_generation):
                if task.cancelled and (run_generation is None
                                       or getattr(task, "_run_generation", run_generation) == run_generation):
                    self._post_terminal("done", task, "cancelled", run_generation)
                return
            episode = smtv_mod.fetch_episode(task.url, timeout=30.0)

        if not isinstance(cdn_url, str) or not cdn_url:
            cdn_url = smtv_mod.best_url_for_mode(episode, chosen.get("mode", ""))

        raw_basename = _smtv_basename_from_url(cdn_url)
        if raw_basename:
            # The CDN basename comes from the page's ?file= value, which is
            # attacker-influenceable; an NTFS ADS colon ("a:b") or a Windows
            # reserved device stem (CON/PRN/NUL/COM1...) would otherwise reach
            # os.path.join and yield a zero-byte / redirected file or an
            # OSError on write. Run it through the same sanitiser smtv.py
            # already applies in filename_for()/transcript_filename(), and
            # fall back to a safe default if it sanitises down to nothing.
            basename = smtv_mod._sanitise_filename(raw_basename, keep_extension=True) or "smtv_episode"
        else:
            # filename_for() already sanitises its CDN/title-derived name.
            basename = smtv_mod.filename_for(
                episode, chosen.get("mode", "video-best")
            )
        mode = chosen.get("mode", "")
        output = str(info.get("output") or "").lower()
        from_video = mode == smtv_mod.AUDIO_FROM_VIDEO
        extract_audio = from_video or (
            mode == "audio" and output in _SMTV_AUDIO_OUTPUTS and output != "mp3"
        )
        convert_video = mode.startswith("video") and output in ("mkv", "webm")
        audio_args: list[str] = []
        if (extract_audio or convert_video) and not _smtv_ffmpeg_available():
            raise RuntimeError("ffmpeg is needed for the selected output format")
        if extract_audio:
            audio_ext, audio_args = _smtv_audio_output(output)
            if not from_video and "copy" in audio_args:
                # The direct audio source is MP3. AAC containers need an encode.
                audio_args = ["-c:a", "aac", "-b:a", "128k", *audio_args[audio_args.index("-f"):]]
            stem = _smtv_audio_stem(basename) if from_video else os.path.splitext(basename)[0]
            target_path = os.path.join(task.folder, stem + audio_ext)
        elif convert_video:
            target_path = os.path.join(task.folder, os.path.splitext(basename)[0] + "." + output)
        else:
            target_path = os.path.join(task.folder, basename)

        def _superseded() -> bool:
            return (
                run_generation is not None
                and getattr(task, "_run_generation", run_generation)
                != run_generation
            )

        # Fetching the episode may take long enough for a stop or a retry.
        if _superseded():
            return
        if task.cancelled:
            self._post_terminal("done", task, "cancelled", run_generation)
            return
        if getattr(task, "paused", False):
            return

        app.download_events.put(
            ("log", task, for_details(f"--- SMTV download: {basename} ({cdn_url}) ---"))
        )

        # Two tasks may have the same name and generation. Keep every
        # intermediate on the destination volume in this run's own directory.
        with tempfile.TemporaryDirectory(dir=task.folder, prefix=".wts-", ignore_cleanup_errors=True) as stage:
            tag = f".r{run_generation}" if extract_audio and run_generation is not None else ""
            part_path = os.path.join(stage, basename + tag + ".part")
            finished_part = part_path
            try:
                self._stream_smtv_file(task, cdn_url, part_path, run_generation=run_generation)
                if _superseded():
                    return
                if task.cancelled:
                    self._post_terminal("done", task, "cancelled", run_generation)
                    return
                if getattr(task, "paused", False):
                    return
                if extract_audio:
                    finished_part = os.path.join(stage, os.path.basename(target_path) + tag + ".part")
                    app.download_events.put(
                        ("log", task, for_details(f"--- Preparing audio: {os.path.basename(target_path)} ---"))
                    )
                    self._extract_smtv_audio(task, part_path, finished_part, audio_args, _superseded)
                elif convert_video:
                    finished_part = os.path.join(stage, "converted.part")
                    codec = (["-c", "copy", "-f", "matroska"] if output == "mkv" else
                             ["-c:v", "libvpx-vp9", "-row-mt", "1", "-cpu-used", "4",
                              "-c:a", "libopus", "-f", "webm"])
                    timeout = burn_subs.burn_timeout(burn_subs.probe_duration(part_path))
                    if _superseded() or task.cancelled:
                        raise burn_subs.BurnCancelled("Video conversion cancelled")
                    burn_subs._run_ffmpeg(
                        [_smtv_ffmpeg(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                         "-i", part_path, "-map", "0:v:0", "-map", "0:a?", *codec, finished_part],
                        timeout=timeout, cancel_check=lambda: bool(task.cancelled) or _superseded(),
                        on_process=lambda proc: _register_media_process(task, proc, run_generation),
                        **new_session_kwargs(),
                    )
                if not _is_nonempty_file(finished_part):
                    raise RuntimeError("The selected output file is empty")
            except burn_subs.BurnCancelled:
                if not _superseded():
                    self._post_terminal("done", task, "cancelled", run_generation)
                return
            except Exception:
                if _superseded():
                    return
                raise

            if _superseded():
                return
            if task.cancelled:
                self._post_terminal("done", task, "cancelled", run_generation)
                return

            from core import convert as _convert

            try:
                installed: dict[str, os.stat_result] = {}
                target_path = _convert._publish_staged_output(finished_part, target_path, ownership=installed)
                if not _superseded() and hasattr(task, "completed_media"):
                    task.completed_media = {download_guard.norm(target_path): _stamp_fields(installed[target_path])}
            except (OSError, _convert.ConvertError) as e:
                raise RuntimeError(f"could not finalise download to {target_path}: {e}") from e

        self._write_smtv_transcript(
            task, episode,
            os.path.basename(target_path)
            if mode.startswith("video") or mode in ("audio", smtv_mod.AUDIO_FROM_VIDEO) else None,
        )

        self._post_terminal(
            "done_full", task, {"status": "finished", "saved_path": target_path}, run_generation,
        )

    def _extract_smtv_audio(
        self, task: "VideoDownloadTask", source: str, dest: str, codec_args: list[str],
        superseded: "Callable[[], bool]",
    ) -> None:
        """ffmpeg: the first audio stream of the downloaded video *source* into *dest*.

        Raises ``burn_subs.BurnCancelled`` on a cancel or a superseding run, RuntimeError
        when ffmpeg fails.
        """
        generation = getattr(task, "_run_generation", None)

        def run(args: list[str]) -> None:
            # _run_ffmpeg starts the process before its first stop check: never start one for a
            # run that is already cancelled or superseded.
            if task.cancelled or superseded():
                raise burn_subs.BurnCancelled("Audio extraction cancelled")
            burn_subs._run_ffmpeg(
                [
                    _smtv_ffmpeg(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                    "-i", source, "-map", "0:a:0", "-vn", "-sn", "-dn", *args, dest,
                ],
                timeout=3600.0,
                cancel_check=lambda: bool(task.cancelled) or superseded(),
                on_process=lambda proc: _register_media_process(task, proc, generation),
                **new_session_kwargs(),
            )

        try:
            try:
                run(codec_args)
            except subprocess.CalledProcessError:
                if "copy" not in codec_args:
                    raise
                # m4a/aac copy the sound as is, which only works for AAC; any other source
                # codec is encoded to AAC instead.
                run(["-c:a", "aac", "-b:a", "128k", *codec_args[codec_args.index("-f"):]])
        except subprocess.CalledProcessError as e:
            lines = (e.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            detail = " / ".join(dict.fromkeys([lines[0], lines[-1]])) if lines else ""
            raise RuntimeError(
                "could not take the audio out of the video"
                + (f": {detail}" if detail else f" (ffmpeg exit {e.returncode})")
            ) from e
        except OSError as e:
            raise RuntimeError(f"could not start ffmpeg to take the audio out: {e}") from e

    def _write_smtv_transcript(
        self, task: "VideoDownloadTask", episode: smtv_mod.SmtvEpisode, media_basename: str | None,
    ) -> None:
        """Save the page's text as ``<media stem>.description.txt`` beside the download (or
        under the episode's own name when there is no media name). A write failure is logged
        only: the download itself succeeded.

        It is the page's description: for long programmes a short summary, for some news
        clips the script, often nothing (measured on real pages, 2026-10-21). As
        ``<stem>.txt`` it took the name the transcription's own .txt needs, which moved every
        transcript of such a download to ``<stem> (1).*``.
        """
        transcript_text = (episode.transcript_text or "").strip()
        if not transcript_text:
            return
        stem = os.path.splitext(media_basename or smtv_mod.transcript_filename(episode))[0]
        transcript_basename = stem + ".description.txt"
        transcript_path = os.path.join(task.folder, transcript_basename)
        from core import convert

        try:
            transcript_path = convert._publish_new_output(
                transcript_path, (transcript_text + "\n").encode("utf-8"),
            )
            transcript_basename = os.path.basename(transcript_path)
            self.app.download_events.put(
                ("log", task, for_details(f"--- SMTV page text saved: {transcript_basename} ---"))
            )
        except (OSError, convert.ConvertError) as e:
            self.app.download_events.put(
                ("log", task, f"transcript write failed for {transcript_basename}: {e}")
            )

    def _run_smtv_with_fallback(
        self, task: "VideoDownloadTask", run_generation: int, run_key: object,
    ) -> None:
        """The site's own server first; when that download fails, the same video from YouTube.

        The site's server keeps the article text, the audio-only file some episodes have and
        the original quality, so it stays first; a failure there (server down, a dropped or
        truncated transfer) no longer ends the job while the page names a YouTube copy.
        Exactly one terminal event is posted, unless a newer run owns the task.
        """
        try:
            self._run_smtv_task(task, run_generation=run_generation)
            return
        except Exception as e:  # noqa: BLE001 - reported below, or handed to the fallback
            official_error = e
        if getattr(task, "_run_generation", run_generation) != run_generation:
            return  # a newer run owns all reporting for this task
        try:
            if self._smtv_youtube_fallback(task, official_error, run_generation, run_key):
                return
        except Exception as e:  # noqa: BLE001 - the fallback failing must still report once
            if getattr(task, "_run_generation", run_generation) == run_generation:
                self._post_terminal(
                    "error", task, f"{official_error}; the YouTube copy failed too: {e}",
                    run_generation,
                )
            return
        self._post_terminal("error", task, str(official_error), run_generation)

    def _smtv_youtube_fallback(
        self, task: "VideoDownloadTask", official_error: Exception, run_generation: int,
        run_key: object,
    ) -> bool:
        """Download the episode's YouTube copy into the same folder, in the same mode.

        Returns False (and does nothing) when there is no usable copy, the task was cancelled
        or paused, or Work offline is on, or this edition has no link downloader; True once it
        has posted the task's terminal event or a stop that landed during its waits owns the
        reporting.
        """
        from app.domain.tasks import VideoDownloadTask

        if not distribution.media_download_enabled():
            return False

        app = self.app
        info = task.format_info or {}
        episode = info.get("episode")
        yt_url = smtv_mod.youtube_watch_url(episode if isinstance(episode, smtv_mod.SmtvEpisode) else None)
        if (yt_url is None or task.cancelled or getattr(task, "paused", False) or getattr(task, "app_closing", False)
                or offline.is_offline()):
            return False
        audio = info.get("mode") == "Audio"
        app.download_events.put(("log", task, for_details(
            f"--- The download from the site's own server failed ({official_error}); "
            f"trying the same video on YouTube: {yt_url} ---")))
        output = str(info.get("output") or "").lower()
        if output not in (_SMTV_AUDIO_OUTPUTS if audio else ("mp4", "mkv", "webm")):
            output = "mp3" if audio else "mp4"
        fallback = VideoDownloadTask(
            folder=task.folder, url=yt_url, format_label="",
            format_info={"mode": "Audio" if audio else "Audio and video",
                         "output": output},
        )
        self.maybe_update_yt_dlp(task)
        yt_dlp_update.begin_download(run_key)
        try:
            # Both waits above can take up to a minute and there is no process yet for a
            # Cancel to kill, so the stop checks are asked again before the fallback starts
            # (the media and caption-only paths do the same after these waits). A newer run
            # or a pause owns the row; a cancel is reported like every other cancel path.
            if getattr(task, "_run_generation", run_generation) != run_generation:
                return True
            if task.cancelled:
                self.remove_partial_files(task)
                self._post_terminal("done", task, "cancelled", run_generation)
                return True
            if getattr(task, "paused", False):
                return True
            if offline.is_offline():
                self._post_terminal(
                    "error", task, f"{official_error}; {offline.refused('the YouTube copy')}",
                    run_generation,
                )
                return True
            command = self.build_download_command(fallback)
            return_code, error_line, last_line, saved_path, _final = self._run_media_process(
                task, command, run_generation)
            without_cookies = strip_cookie_args(command)
            if (return_code and without_cookies != command
                    and not _stop_requested(task, run_generation)
                    and _is_cookie_extraction_error(error_line or last_line)):
                self._note_cookie_failure(task, error_line or last_line, "the YouTube copy")
                return_code, error_line, last_line, saved_path, _final = self._run_media_process(
                    task, without_cookies, run_generation)
        finally:
            yt_dlp_update.end_download(run_key)
        if getattr(task, "_run_generation", run_generation) != run_generation:
            return True  # a newer run owns the task now: stay silent
        if task.cancelled:
            self.remove_partial_files(task)
            self._post_terminal("done", task, "cancelled", run_generation)
        elif getattr(task, "paused", False):
            self._post_terminal("done", task, "paused", run_generation)
        elif return_code or not saved_path:
            reason = error_line or last_line or f"yt-dlp exit code {return_code}"
            self._post_terminal(
                "error", task, f"{official_error}; the YouTube copy failed too: {reason}",
                run_generation,
            )
        elif os.path.splitext(saved_path)[1].lower() != "." + output:
            # A combined fallback stream can bypass the requested merge.
            # Keep the file and report exactly what could not be delivered.
            self._post_terminal("error", task, f"Could not save the requested {output} format.",
                                run_generation, output_paths=[saved_path])
        else:
            if isinstance(episode, smtv_mod.SmtvEpisode):
                self._write_smtv_transcript(task, episode, os.path.basename(saved_path))
            self._post_terminal(
                "done_full", task, {"status": "finished", "saved_path": saved_path}, run_generation,
            )
        return True

    @staticmethod
    def _smtv_response(req: urllib.request.Request, stopped: "Callable[[], bool]") -> "Generator[Any, None, None]":
        """Yield the opened response, then its data as it arrives; ends early once *stopped* says so.

        The blocking calls run in their own thread: a server that sends slowly, or nothing at all,
        must not hold up a Cancel. After a stop that thread closes the connection by itself, at
        the latest when its 60 s limit passes; its data goes nowhere."""
        from core._threads import safe_thread

        received: Queue[Any] = Queue(maxsize=8)
        done = threading.Event()

        def put(item: Any) -> None:
            while not done.is_set():
                try:
                    received.put(item, timeout=0.2)
                    return
                except Full:
                    continue

        def transfer() -> None:
            try:
                with urllib.request.urlopen(req, timeout=60.0) as resp:
                    put(resp)
                    # read1: what has arrived, not a full buffer.
                    while not done.is_set() and (chunk := resp.read1(262144)):
                        put(chunk)
                put(None)
            except Exception as e:  # noqa: BLE001 - raised again by the waiting side
                put(e)

        safe_thread(transfer, name="smtv-download")
        try:
            while not stopped():
                try:
                    item = received.get(timeout=0.2)
                except Empty:
                    continue
                if isinstance(item, Exception):
                    raise item
                if item is None:
                    return
                yield item
        finally:
            done.set()

    def _stream_smtv_file(
        self, task: "VideoDownloadTask", url: str, dest_path: str,
        *, run_generation: int | None = None,
    ) -> None:
        """Chunked GET → write to dest_path with progress events.

        Posts ``progress`` events throttled to once per ~500 ms so we
        don't drown the Tk poll loop. Honours ``task.cancelled`` and a
        superseding re-dispatch: *run_generation* identifies this run, and
        a bump means a retry took the task over while this stream was
        blocked in a read, so the old transfer must stop.
        """
        app = self.app

        def _stopped() -> bool:
            if task.cancelled:
                return True
            return (
                run_generation is not None
                and getattr(task, "_run_generation", run_generation)
                != run_generation
            )

        # Already stale/cancelled before any network or file side effect:
        # the pre-start guard in _run_task ran before the (up-to-30 s)
        # fetch_episode, so a stop can land in that window.
        if _stopped():
            return
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) WhisperTranscriberSuite"
            },
        )
        try:
            if _skip_network_launch(task, run_generation):
                return
            with contextlib.closing(self._smtv_response(req, _stopped)) as items:
                resp = next(items, None)
                if resp is None:
                    return  # stopped during the wait for the headers
                total = _content_length_or_none(resp)
                downloaded = 0
                last_emit = 0.0
                # A retry can take over during the wait for headers.
                if _stopped():
                    return
                content_range = resp.headers.get("Content-Range") if resp.headers else None
                if getattr(resp, "status", None) == 206 or content_range is not None:
                    # The request was for the whole file. Content-Length
                    # alone only measures this response's range.
                    span = re.fullmatch(r"bytes 0-(\d+)/(\d+)", content_range or "", re.I)
                    if not span or int(span[1]) + 1 != int(span[2]):
                        raise RuntimeError("Incomplete media response")
                    total = int(span[2])
                media = download_guard.MediaResponse(resp.headers.get("Content-Type") if resp.headers else None)
                with open(dest_path, "wb") as out:
                    for chunk in items:
                        if _stopped():
                            return
                        media.check(chunk)
                        out.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if total and (now - last_emit) >= 0.5:
                            percent = (downloaded / total) * 100.0
                            app.download_events.put(_RunEvent("progress", task, percent, run_generation))
                            last_emit = now
                if _stopped():
                    return
                # A clean EOF before Content-Length bytes have arrived
                # means the CDN dropped the connection mid-transfer — no
                # exception is raised in that case. Treat the partial file
                # as a failed download; otherwise _run_smtv_task renames
                # it to the final name and auto-transcribes a corrupt clip.
                if total is not None and downloaded != total:
                    raise RuntimeError(
                        f"SMTV CDN download truncated: received {downloaded} "
                        f"of {total} bytes"
                    )
                # When the CDN omits Content-Length (chunked transfer) total
                # is None and a connection dropped mid-stream looks like
                # success; and a "Content-Length: 0" error/edge body yields
                # total==0 (falsy), slipping past every `if total` gate and
                # the `0 < 0` truncation check. In both cases a zero-byte
                # file would be finalised as a valid download. Reject it.
                if downloaded == 0:
                    raise RuntimeError(
                        "SMTV CDN download empty: received 0 bytes"
                    )
                app.download_events.put(_RunEvent("progress", task, 100.0, run_generation))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"SMTV CDN HTTP {e.code}: {e.reason}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"SMTV CDN network error: {e.reason}") from e
        except TimeoutError as e:
            raise RuntimeError("SMTV CDN read timeout") from e

    @staticmethod
    def _remove_owned_subtitles(
        task: "VideoDownloadTask", paths: list[str], *, previous: dict[str, os.stat_result] | None = None,
    ) -> None:
        for path in paths:
            if previous and previous.get(path) is task.subtitle_files.get(path):
                continue  # Reused from before this retry.
            owned = task.subtitle_files.pop(path, None)
            if owned is None:
                continue
            try:
                if _unchanged_file(path, owned):
                    from core.convert import _retire_unchanged
                    _retire_unchanged(path, owned)
            except OSError as error:
                logger.debug("Could not remove cancelled subtitle %s: %s", path, error)

    def _record_subtitle(
        self, task: VideoDownloadTask, track: str, path: str, *, source_hash: str = "",
        source_path: str = "", export_key: str = "",
    ) -> None:
        """Remember the actual collision-safe name, identity and bytes of each install."""
        try:
            snapshot = task.subtitle_files[path]
            digest = source_hash or _caption_hash(path)
            if not _unchanged_file(path, snapshot):
                return
            name = os.path.basename(path)
            receipts = task.subtitle_receipts
            group = receipts.get(track, {})
            if not isinstance(group, dict) or (source_hash and group.get("hash") != source_hash):
                group = {}
            if not source_hash and not _verified_track(task.folder, group, source_path):
                return
            if source_hash and group and group.get("track", [])[:1] != [name]:
                # An OTR embeds the VTT's actual filename. A fresh numbered
                # copy needs a matching OTR even when the text is identical.
                # A caption document also carries the source stem as its title.
                group = {k: v for k, v in group.items() if k != ".otr" and not k.endswith(":smtv_docx")}
            kind = "track" if source_hash else export_key or os.path.splitext(path)[1].lower()
            group = {**group, kind: [name, _stamp_fields(snapshot), digest]}
            if source_hash:
                group["hash"] = source_hash
            task.subtitle_receipts = {**receipts, track: group}
            self._checkpoint_subtitles(task)
        except Exception:
            logger.info("Could not record a subtitle output", exc_info=True)

    def _checkpoint_subtitles(self, task: VideoDownloadTask) -> None:
        try:
            history = _app_attr(self.app, "history")
            if history is not None and task.history_id:
                history.save_subtitle_receipts(task.history_id, task.subtitle_receipts)
        except Exception:
            logger.info("Could not checkpoint a subtitle output", exc_info=True)

    def _run_subtitle_process(
        self, task: "VideoDownloadTask", sub_lang: str, *, force_no_cookies: bool = False,
        run_generation: int | None = None, stage_folder: str | None = None,
    ) -> tuple[list[str], bool, int, str]:
        """Run one yt-dlp caption fetch to completion.

        Returns ``(written_files, no_captions_warning, return_code,
        last_error_line)``; streams every output line to the task log.
        A run that was cancelled, paused or replaced by a newer run of the
        same task starts nothing and returns ``([], False, 0, "")``.
        """
        if _stop_requested(task, run_generation):
            return [], False, 0, ""
        from core.convert import _publish_staged_output

        # The downloader may delete a previous subtitle even with overwrite
        # disabled. Give each attempt a new directory on the destination volume.
        command = self.build_subtitle_command(task, sub_lang, force_no_cookies=force_no_cookies)
        if _skip_network_launch(task, run_generation):
            return [], False, 0, ""
        index = command.index("-o") + 1
        parent = _caption_stage_parent(os.path.abspath(task.folder))
        with tempfile.TemporaryDirectory(dir=parent, prefix=".subs-", ignore_cleanup_errors=True) as stage:
            command[index] = os.path.join(stage.replace("%", "%%"), os.path.basename(command[index]))
            files, warning, rc, error = self._collect_subtitles(task, command, run_generation)
            published: list[str] = []
            installed: list[str] = []

            def rollback() -> None:
                # A resumed run can already be using this row's earlier
                # tracks. Only roll back files installed by this attempt.
                if run_generation is None or getattr(task, "_run_generation", run_generation) == run_generation:
                    self._remove_owned_subtitles(task, installed)

            if rc or _stop_requested(task, run_generation):
                return [], warning, rc, error
            try:
                for path in dict.fromkeys(files):
                    # A log line alone cannot confer ownership of a public file.
                    if (download_guard.norm(os.path.dirname(path)) != download_guard.norm(stage)
                            or os.path.islink(path) or not _is_nonempty_file(path)):
                        continue
                    target = os.path.join(stage_folder or task.folder, os.path.basename(path))
                    start, end = getattr(task, "section_start", None), getattr(task, "section_end", None)
                    if start is not None or end is not None:
                        # Keep the full-length fetch private. The public file
                        # and every companion use the same clipped timeline.
                        try:
                            clipped = _clip_caption(path, start, end)
                        except (OSError, ValueError, RuntimeError) as exc:
                            warning = True
                            self.app.download_events.put(("log", task, f"Could not trim captions: {exc}"))
                            continue
                        if not clipped:
                            warning = True
                            continue
                        if _stop_requested(task, run_generation):
                            rollback()
                            return [], warning, rc, error
                        path = clipped
                    if stage_folder:
                        # Keep optional tracks private until all requested conversions succeed.
                        published.append(_publish_staged_output(path, target))
                        continue
                    # Key by requested name even when the installed file was numbered.
                    track = os.path.basename(target)
                    digest = _caption_hash(path)
                    group = task.subtitle_receipts.get(track)
                    # Caption-only retries also carry in-memory install stats
                    # from the failed attempt, even without a queue record.
                    owned = task.subtitle_files.get(target)
                    if (not group and owned is not None and os.path.isfile(target)
                            and _unchanged_file(target, owned) and _caption_hash(target) == digest):
                        self._record_subtitle(task, track, target, source_hash=digest)
                        published.append(target)
                        continue
                    if isinstance(group, dict) and group.get("hash") == digest:
                        previous = _verified_output(task.folder, group.get("track"))
                        if previous and group["track"][2] == digest:
                            published.append(previous)
                            continue
                    saved = _publish_staged_output(path, target, ownership=task.subtitle_files)
                    installed.append(saved)
                    published.append(saved)
                    self._record_subtitle(task, track, saved, source_hash=digest)
                    if _stop_requested(task, run_generation):
                        rollback()
                        return [], warning, rc, error
            except Exception:
                rollback()
                raise
            return published, warning, rc, error

    def _collect_subtitles(
        self, task: "VideoDownloadTask", command: list[str], run_generation: int | None,
    ) -> tuple[list[str], bool, int, str]:
        with yt_dlp_update.child_environment(_utf8_subprocess_env()) as env:
            return self._read_captions(env, task, command, run_generation)

    def _read_captions(
        self, env: dict[str, str] | None, task: "VideoDownloadTask", command: list[str], run_generation: int | None,
    ) -> tuple[list[str], bool, int, str]:
        app = self.app
        # Check after any preparation of the destination, including on retry.
        if _skip_network_launch(task, run_generation):
            return [], False, 0, ""
        proc = subprocess.Popen(
            command,
            cwd=os.path.dirname(os.path.abspath(app.entry_file)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            # Isolate so a cancel/exit can kill yt-dlp AND its ffmpeg child.
            **new_session_kwargs(),
        )
        if run_generation is not None and getattr(task, "_run_generation", run_generation) != run_generation:
            # A newer run took the task while this one was starting: never take its process slot.
            kill_download_tree(proc)
            return [], False, 0, ""
        task.process = proc
        if _launch_stopped(task, run_generation):
            # The stop landed between the check above and the slot: it could not see this process.
            kill_download_tree(proc)
        wrote_files: list[str] = []
        video_ids: list[str] = []
        no_subs_warning = False
        last_error_line = ""
        last_line = ""
        lines: list[str] = []
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip()
            if line.startswith("wts-caption-id:"):
                try:
                    video_ids.append(str(json.loads(line.partition(":")[2])))
                except ValueError:
                    video_ids.append("")
                continue
            if not line:
                continue
            last_line = line
            lines.append(line)
            if "error" in line.lower():
                last_error_line = line
            # yt-dlp's own output; what went wrong in the end is told once, below.
            app.download_events.put(("log", task, for_details(line)))
            if "Writing video subtitles to:" in line:
                wrote_files.append(line.split("Writing video subtitles to:", 1)[1].strip())
            elif (
                "no subtitles for the requested languages" in line.lower()
                or "no automatic captions for the requested languages" in line.lower()
            ):
                no_subs_warning = True
        sub_rc = proc.wait()
        # Only clear the slot if it is still ours. A pause+resume can start
        # a newer run that has already assigned its own Popen here; nulling
        # it would make that live process unkillable/unwaitable.
        if task.process is proc:
            task.process = None
        # yt-dlp prints "Writing video subtitles to:" BEFORE it writes: after an Errno 22 the
        # file is missing or empty, and reporting it as downloaded gave "could not be read".
        wrote_files = [p for p in wrote_files if _is_nonempty_file(p)]
        missing = 0 if sub_rc else download_guard.count_missing_parts("\n".join(lines))
        if missing:
            app.download_events.put(("log", task, _missing_notice(task, missing)))
            if getattr(task, "captions_first", False) and not task.caption_only:
                return [], True, 0, ""
        if getattr(task, "caption_only", False):
            task.missing_parts = missing
        verify_id = getattr(task, "caption_only", False) or getattr(task, "captions_first", False)
        if verify_id and not sub_rc and not _stop_requested(task, run_generation):
            expected = task.format_info.get("caption_video_id")
            if len(video_ids) > 1:
                raise DownloadRefused(_("This link opens several videos. Paste a link to one video."))
            if wrote_files and expected and video_ids != [expected]:
                raise DownloadRefused(_("The downloaded file could not be identified in the folder."))
        return wrote_files, no_subs_warning, sub_rc, last_error_line or last_line

    def _fetch_subtitles(
        self, task: "VideoDownloadTask", sub_lang: str, run_generation: int | None = None,
        *, stage_folder: str | None = None,
    ) -> tuple[list[str], bool, int]:
        """Caption fetch with the same cookie fallback as the media download.

        A cookie-jar read failure (browser open and locking its database,
        DPAPI) is a local problem: public captions need no login, so retry
        once without the browser cookies. Returns ``(written_files,
        no_captions_warning, return_code)``.
        """
        wrote_files, no_subs_warning, sub_rc, error_line = self._run_subtitle_process(
            task, sub_lang, run_generation=run_generation, stage_folder=stage_folder
        )
        if (
            sub_rc
            and not wrote_files
            and not task.cancelled
            and not getattr(task, "paused", False)
            and (
                run_generation is None
                or getattr(task, "_run_generation", run_generation) == run_generation
            )
            and _cookies_from_browser_args(self.app.app_config.get("cookies_from_browser", ""))
            and _is_cookie_extraction_error(error_line)
        ):
            self._note_cookie_failure(task, error_line, "the captions")
            wrote_files, no_subs_warning, sub_rc, _ = self._run_subtitle_process(
                task, sub_lang, force_no_cookies=True, run_generation=run_generation, stage_folder=stage_folder
            )
        return wrote_files, no_subs_warning, sub_rc

    def _reserve_name(self, task: "VideoDownloadTask", run_generation: int | None) -> None:
        """Choose the video's file name before the caption phase, so the captions are written
        under the same ``Title (N)`` as the video and never reuse an older download's caption file
        (the media phase picks that number again, see :meth:`_claim_names`). A plan that cannot
        be made leaves the plain name."""
        preferred = getattr(task, "name_number", 0)
        lock = _media_lock(task)
        if not lock.acquire(timeout=_STOP_WAIT):
            return
        try:
            command = download_guard.with_keep_source(self.build_download_command(task))
            items = self._plan_pass(task, command, run_generation)
            if not items or _stop_requested(task, run_generation):
                return
            created = getattr(task, "created_paths", None)
            _cmd, _items, _owned, number = self._claim_names(
                task, command, items, created if isinstance(created, list) else [],
                preferred=preferred if isinstance(preferred, int) else 0, reserve=True,
            )
            task.name_number = number
        except (offline.OfflineModeError, DownloadRefused):
            raise  # A refused plan must stop the companion subtitle fetch too.
        except Exception:  # noqa: BLE001 - the captions then keep the plain name
            logger.warning("could not choose the file name before the captions", exc_info=True)
        finally:
            _release_run_claims(task)
            lock.release()

    def _subtitle_note(self, task: "VideoDownloadTask", message: str, generation: int | None) -> None:
        """Remember on the row why its ticked subtitles are missing ("" = nothing to say)."""
        self.app.download_events.put(_RunEvent("subtitle_note", task, message, generation))

    def _subtitle_status(self, task: "VideoDownloadTask", message: str, generation: int | None) -> None:
        self.app.download_events.put(_RunEvent("subtitle_status", task, message, generation))

    def _subtitle_phase(self, task: "VideoDownloadTask", run_generation: int | None = None) -> bool:
        """Fetch subtitles before the media download.

        Returns True when this call already reported a terminal cancel
        (``done cancelled``), so ``_run_task``'s post-phase stop-check can
        avoid posting a second one for the same stop.
        """
        app = self.app
        if _stop_requested(task, run_generation):
            # Cancelled, paused or replaced before the phase began: start no yt-dlp at all. The
            # caller reports the cancel (this returns False) and returns at once for the others.
            return False
        sub_lang = self.resolve_subtitle_lang(task)
        if not sub_lang:
            self._subtitle_status(task, _("no language detected"), run_generation)
            app.download_events.put(("log", task, _no_subtitles(
                task, _("no language detected"), "Skipping subtitles: original language could not be detected.")))
            self._subtitle_note(task, _("no language detected"), run_generation)
            return False

        self._subtitle_status(task, _("fetching subtitles ({language})...", language=sub_lang), run_generation)
        app.download_events.put(("log", task, f"--- Subtitle phase: requesting {sub_lang} ---"))
        self._reserve_name(task, run_generation)
        prior_files = dict(getattr(task, "subtitle_files", {}))
        wrote_files, no_subs_warning, sub_rc = self._fetch_subtitles(
            task, sub_lang, run_generation
        )
        if run_generation is not None and getattr(task, "_run_generation", run_generation) != run_generation:
            # A newer run owns the task, its files and all reporting (the caller returns at once);
            # a caption file with this name may already be that run's.
            return False
        if task.cancelled:
            self._remove_owned_subtitles(task, wrote_files, previous=prior_files)
            self._subtitle_status(task, pgettext("subtitles", "cancelled"), run_generation)
            self._post_terminal("done", task, "cancelled", run_generation)
            return True
        if getattr(task, "paused", False):
            self._subtitle_status(task, pgettext("subtitles", "paused"), run_generation)
            return False
        if wrote_files:
            self._subtitle_status(task, ngettext("✓ saved {n} subtitle file", "✓ saved {n} subtitle files",
                                                  len(wrote_files)), run_generation)
            app.download_events.put(("log", task, f"--- Subtitle phase: wrote {len(wrote_files)} file(s) ---"))
            # Also offer the downloaded auto-subtitle in SMTV / oTranscribe /
            # Express Scribe formats, written alongside the .vtt/.srt. Each
            # format is best-effort (write_subtitle_extra_formats never
            # raises); failures are logged but don't affect the subtitle
            # phase's own success status.
            for sub_file in wrote_files:
                if task.cancelled:
                    # The caller reports the cancel; no more extras for it.
                    break
                language, kind = _caption_track(task, sub_file, sub_lang)
                try:
                    receipts = getattr(task, "subtitle_receipts", {})
                    track = next((key for key, group in receipts.items()
                                  if isinstance(group, dict) and isinstance(group.get("track"), list)
                                  and group["track"][:1] == [os.path.basename(sub_file)]), "")
                    if track and not _verified_track(task.folder, receipts[track], sub_file):
                        continue
                    reuse = {ext for ext in (".txt", ".otr", ".docx")
                             if track and _verified_output(task.folder, receipts[track].get(ext))}
                    if len(reuse) == 3:
                        continue
                    extras = write_subtitle_extra_formats(
                        sub_file,
                        reuse=reuse,
                        # Record the install, before a later render gives
                        # another writer time to replace the first export.
                        ownership=getattr(task, "subtitle_files", None),
                        language=language,
                        work_title=os.path.splitext(os.path.basename(sub_file))[0],
                        # Only automatic tracks repeat lines; an uploader's
                        # track is left exactly as written.
                        dedupe=kind == "auto",
                    )
                except Exception as e:  # noqa: BLE001
                    app.download_events.put(
                        ("log", task, f"Extra subtitle formats for {sub_file} failed: {e}")
                    )
                    continue
                for extra in extras:
                    if track:
                        self._record_subtitle(task, track, extra, source_path=sub_file)
                    app.download_events.put(("log", task, for_details(f"Also wrote: {extra}")))
        elif no_subs_warning:
            self._subtitle_status(task, _("no captions available"), run_generation)
            app.download_events.put(("log", task, _no_subtitles(
                task, _("no captions available"),
                "--- Subtitle phase: no captions available for the requested language ---")))
            self._subtitle_note(task, _("no captions available"), run_generation)
        elif sub_rc:
            self._subtitle_status(task, _("failed (rc={code})", code=sub_rc), run_generation)
            self._subtitle_note(task, _("no captions available"), run_generation)
            app.download_events.put(
                ("log", task, _no_subtitles(
                    task, _("failed (rc={code})", code=sub_rc),
                    f"--- Subtitle phase: yt-dlp exit code {sub_rc} (continuing with media) ---"))
            )
        else:
            self._subtitle_status(task, _("completed (no files written)"), run_generation)
            app.download_events.put(("log", task, _no_subtitles(
                task, _("completed (no files written)"),
                "--- Subtitle phase: completed without writing files ---")))
            self._subtitle_note(task, _("no captions available"), run_generation)
        return False

    def _try_playlist_captions(self, task: VideoDownloadTask, generation: int) -> bool:
        """Skip speech only when a usable human track was actually saved."""
        from app.services.format_service import caption_lang_map, probe_video, video_language
        from app.services.playlist_service import manual_track

        if not getattr(task, "captions_first", False) or not task.video_key:
            return False
        from core.convert import CONVERT_TARGETS

        process = None

        def register(proc: subprocess.Popen[str]) -> None:
            nonlocal process
            process = proc
            _register_media_process(task, proc, generation)

        try:
            formats = task.format_info.get("caption_formats") or self.app.app_config.get("output_formats") or ["srt"]
            if any(fmt.lower() not in CONVERT_TARGETS for fmt in formats):
                return False
            try:
                probe = probe_video(self.app, task.url, [], stopped=lambda: _launch_stopped(task, generation),
                                    on_start=register)
            finally:
                if process is not None and task.process is process:
                    task.process = None
            if probe.returncode or _launch_stopped(task, generation):
                return False
            info = json.loads(probe.stdout)
            if (not isinstance(info, dict) or "entries" in info
                    or str(info.get("id")) != task.video_key[1]):
                return False
            code = manual_track(caption_lang_map(info), task.transcribe_language or video_language(info),
                                task.translate_to_english)
            if not code or _launch_stopped(task, generation):
                return False
            parent = _caption_stage_parent(os.path.abspath(task.folder))
            with tempfile.TemporaryDirectory(dir=parent, prefix=".tracks-", ignore_cleanup_errors=True) as stage:
                self._run_caption_only_task(task, generation, manual_code=code, stage_folder=stage,
                                            video_duration=info.get("duration"))
            return task.caption_only
        except Exception:
            # A broken optional lookup or unusable track must not cost the user their transcript.
            logger.info("Could not use the video's subtitles", exc_info=True)
            return task.caption_only

    def _run_caption_only_task(
        self, task: VideoDownloadTask, run_generation: int | None = None, *, manual_code: str = "",
        stage_folder: str | None = None, video_duration: float | None = None,
    ) -> None:
        lock = _media_lock(task)
        if not lock.acquire(timeout=_STOP_WAIT):
            raise DownloadRefused(_(
                "The earlier run of this download is still stopping. Wait a moment and try again."
            ))
        try:
            if not _stop_requested(task, run_generation):
                self._run_caption_locked(task, run_generation, manual_code, stage_folder, video_duration)
            elif task.cancelled and not manual_code:
                self._post_terminal("done", task, "cancelled", run_generation)
        finally:
            lock.release()

    def _run_caption_locked(
        self, task: VideoDownloadTask, run_generation: int | None, manual_code: str,
        stage_folder: str | None, video_duration: float | None,
    ) -> None:
        """"Use captions instead" shortcut: fetch only the existing captions
        and convert them to the transcript formats chosen in Advanced
        settings ('output_formats'). Never downloads media and never
        queues a transcription -- that's the whole point of the shortcut.

        Reuses the same yt-dlp ``--skip-download --write-subs
        --write-auto-subs`` invocation as :meth:`_subtitle_phase`, but
        (unlike that method, which is a bonus step before a media
        download) this is the task's entire run, so it posts its own
        terminal ``done``/``done_full``/``error`` event instead of falling
        through to a media phase.
        """
        app = self.app
        sub_lang = manual_code or self.resolve_subtitle_lang(task)
        if not sub_lang:
            self._subtitle_status(task, _("no language detected"), run_generation)
            self._post_terminal(
                "error", task, "Could not resolve a caption language for this video.",
                run_generation,
            )
            return

        self._subtitle_status(task, _("fetching captions ({language})...", language=sub_lang), run_generation)
        app.download_events.put(("log", task, f"--- Caption-only phase: requesting {sub_lang} ---"))
        prior_files = dict(getattr(task, "subtitle_files", {}))
        staging = {"stage_folder": stage_folder} if stage_folder else {}
        wrote_files, no_subs_warning, sub_rc = self._fetch_subtitles(
            task, sub_lang, run_generation, **staging
        )
        if (
            run_generation is not None
            and getattr(task, "_run_generation", run_generation) != run_generation
        ):
            # Pause+fast-resume while this run was blocked in the caption
            # fetch: a newer run owns the task now and will do all terminal
            # reporting. Posting "error" here (the killed process wrote
            # nothing) would flip the fresh run's row to error and release
            # its download slot out from under it.
            return

        if task.cancelled:
            self._remove_owned_subtitles(task, wrote_files, previous=prior_files)
            self._subtitle_status(task, pgettext("subtitles", "cancelled"), run_generation)
            if not manual_code:  # The playlist caller owns the cancellation event.
                self._post_terminal("done", task, "cancelled", run_generation)
            return

        if getattr(task, "paused", False):
            # Pause is stop-and-continue: pause_download() tree-killed this
            # process and the row already reads "paused". Falling through to
            # the failure branch below would flip it to "error" and lose the
            # Resume action; resume re-runs this same task (yt-dlp skips the
            # already-fetched caption).
            self._subtitle_status(task, pgettext("subtitles", "paused"), run_generation)
            return

        if manual_code and (not wrote_files or sub_rc):
            app.download_events.put(("log", task, "Creator subtitles unavailable. Using media instead."))
            return
        if not wrote_files:
            # The reason goes to the log and the history in English; the
            # status line shows it in the interface language.
            if no_subs_warning:
                reason, shown = "no captions available", _("no captions available")
            elif sub_rc:
                reason, shown = f"failed (rc={sub_rc})", _("failed (rc={code})", code=sub_rc)
            else:
                reason, shown = "completed (no files written)", _("completed (no files written)")
            self._subtitle_status(task, shown, run_generation)
            self._post_terminal(
                "error", task, f"Could not fetch captions for this video: {reason}", run_generation,
            )
            return

        if manual_code:
            wrote_files = [p for p in wrote_files if _caption_track(task, p, "")[0] == manual_code]
            if not wrote_files:
                app.download_events.put(("log", task, "Chosen creator track missing. Using media instead."))
                return
        caption_path = wrote_files[0]
        from core import convert as _convert

        try:
            segments = _convert.parse_to_segments(caption_path)
            if manual_code:
                duration = task.section_end or video_duration
                if duration and task.section_start:
                    duration -= task.section_start
                if reason := _coverage_problem(segments, duration):
                    app.download_events.put(("log", task, f"Creator subtitles: {reason}. Using media instead."))
                    return
        except _convert.ConvertError as e:
            if manual_code:
                app.download_events.put(("log", task, "Unreadable creator subtitles. Using media instead."))
                return
            # parse_to_segments reads and parses the caption file, so a
            # pause+resume can take the task over while it runs -- the
            # generation check above is stale by now. A newer run owns all
            # terminal reporting; posting "error" here would flip the fresh
            # run's row and release its slot, exactly the contract the
            # re-check after the conversion loop below enforces.
            if (
                run_generation is not None
                and getattr(task, "_run_generation", run_generation) != run_generation
            ):
                return
            self._subtitle_status(task, _("conversion failed"), run_generation)
            self._post_terminal(
                "error", task, f"Captions were downloaded but could not be read: {e}", run_generation,
            )
            return

        # Only auto-generated YouTube captions have the rolling-window
        # duplicate-text artifact; a manual/creator track must not be
        # touched (see core.convert.dedupe_rolling_captions).
        _code, caption_kind = _caption_track(task, caption_path, sub_lang)
        if caption_kind == "auto":
            segments = _convert.dedupe_rolling_captions(segments)

        # A failed job can already have published some formats. Match the actual
        # numbered track and distinguish formats that share an extension.
        receipts = getattr(task, "subtitle_receipts", {})
        track = "" if manual_code else next((key for key, group in receipts.items()
            if isinstance(group, dict) and isinstance(group.get("track"), list)
            and group["track"][:1] == [os.path.basename(caption_path)]
            and _verified_track(task.folder, group, caption_path)), "")

        # Re-run carries format_info forward. Older tasks have no snapshot.
        formats = (getattr(task, "format_info", None) or {}).get("caption_formats")
        wanted_formats = [f for f in (formats or app.app_config.get("output_formats") or ["srt"]) if f]
        convertible = set(_convert.CONVERT_TARGETS)
        written: list[str] = []
        skipped: list[str] = []
        failures: list[str] = []
        seen_defaults: set[str] = set()
        # Formats named after their extension first, so "txt" keeps
        # "name.txt" and "express_scribe" is the one renamed below.
        for fmt in sorted(
            wanted_formats,
            key=lambda f: _convert.output_extension_for(f.lower()) != f.lower(),
        ):
            if _stop_requested(task, run_generation):
                break
            fmt_lower = fmt.lower()
            if fmt_lower not in convertible:
                # docx / pdf need extra context convert_file doesn't offer
                # (see its module docstring) -- not available from this
                # shortcut. Not a failure: every other requested format
                # still gets produced.
                skipped.append(fmt_lower)
                continue
            # txt and express_scribe both default to "name.txt": the second
            # gets "name.express_scribe.txt", as in a transcription.
            target = None
            default = (
                os.path.splitext(caption_path)[0]
                + "." + _convert.output_extension_for(fmt_lower)
            )
            default_key = os.path.normcase(default)
            if default_key in seen_defaults:
                root, ext = os.path.splitext(default)
                target = f"{root}.{fmt_lower}{ext}"
            try:
                key = f"caption:{caption_kind}:{fmt_lower}"
                out_path = _verified_output(task.folder, receipts[track].get(key)) if track else ""
                if not out_path:
                    out_path = _convert.convert_file(
                        caption_path, fmt_lower, target, segments=segments, overwrite=False,
                        ownership=task.subtitle_files if track else None,
                    )
                    if track:
                        self._record_subtitle(task, track, out_path, source_path=caption_path, export_key=key)
                written.append(out_path)
                seen_defaults.add(default_key)
            except (OSError, RuntimeError, _convert.ConvertError) as e:
                failures.append(f"{fmt_lower}: {e}")
                app.download_events.put(
                    ("log", task, for_details(f"Caption conversion to {fmt_lower} failed: {e}"))
                )

        # The conversion loop above can be slow (rolling-caption dedupe plus a
        # write per requested format). Re-check ownership before posting
        # anything terminal: a resume landing in that window means a newer run
        # owns this task, and a success/error event from here would flip the
        # fresh run's row and release the download slot it holds. A cancel or
        # pause in the same window is likewise handled by its own path, so
        # report it the same way the post-wait checks above do.
        if (
            run_generation is not None
            and getattr(task, "_run_generation", run_generation) != run_generation
        ):
            return
        if task.cancelled:
            self._remove_owned_subtitles(task, wrote_files, previous=prior_files)
            self._subtitle_status(task, pgettext("subtitles", "cancelled"), run_generation)
            if not manual_code:  # The playlist caller owns the cancellation event.
                self._post_terminal("done", task, "cancelled", run_generation)
            return
        if getattr(task, "paused", False):
            self._subtitle_status(task, pgettext("subtitles", "paused"), run_generation)
            return

        if skipped:
            app.download_events.put((
                "log", task, for_person(
                    _("Unavailable: {reason}", reason=", ".join(skipped)), problem=True,
                    detail="Skipped for the caption-only shortcut (need a full "
                           "transcription run to produce these): " + ", ".join(skipped)),
            ))

        if manual_code:
            if not written or skipped or failures:
                return
            # Publish only a complete set. Roll back this attempt's unchanged files
            # if a later name cannot be installed or a stop lands during publication.
            owned: dict[str, os.stat_result] = {}
            installed = []
            try:
                for path in [*wrote_files, *written]:
                    target = os.path.join(task.folder, os.path.basename(path))
                    installed.append(_convert._publish_staged_output(path, target, ownership=owned))
                    if _launch_stopped(task, run_generation):
                        return
                written = installed[len(wrote_files):]
                task.subtitle_files.update({p: owned[p] for p in installed[:len(wrote_files)]})
                task.caption_only = True
            finally:
                if not task.caption_only:
                    for path, stamp in owned.items():
                        with contextlib.suppress(OSError):
                            if _unchanged_file(path, stamp):
                                _convert._retire_unchanged(path, stamp)
            task.caption_kind = "manual"
            task.subtitle_lang = manual_code
            task.caption_langs = {manual_code: "manual"}
            task.format_label = f"Captions only ({manual_code})"
        if failures:
            self._subtitle_status(task, _("conversion failed"), run_generation)
            self._post_terminal("error", task, "Caption conversion failed for " + ", ".join(failures),
                                run_generation, output_paths=written)
            return

        if not written:
            self._subtitle_status(task, _("conversion failed"), run_generation)
            # Terminal events carry the run's generation: a pause + resume
            # landing after the ownership re-check above must not see this
            # stale error flip the fresh run's row (see _post_terminal).
            self._post_terminal(
                "error", task,
                "Captions were downloaded but none of the selected output "
                "formats could be produced from them.",
                run_generation,
            )
            return

        self._subtitle_status(
            task, ngettext("captions converted to {n} format", "captions converted to {n} formats",
                           len(written)), run_generation,
        )
        app.download_events.put((
            "log", task,
            for_person(_("Saved {name}", name=", ".join(os.path.basename(w) for w in written)),
                       detail="--- Caption-only phase: wrote "
                              + ", ".join(os.path.basename(w) for w in written) + " ---"),
        ))
        self._post_terminal(
            "done_full", task, {"status": "finished", "saved_path": written[0]}, run_generation,
            output_paths=written,
        )

    def _run_media_process(
        self, task: "VideoDownloadTask", command: list[str], run_generation: int | None = None,
    ) -> tuple[int, str, str, str | None, bool]:
        """Run one yt-dlp media download to completion.

        Returns ``(return_code, last_error_line, last_line, saved_path,
        saved_is_final)``. Streams progress/log events exactly like before;
        pulled out of ``_media_phase`` so a cookie-extraction failure can
        retry the same download once, without cookies, using this same
        parsing logic.

        ADR 0019: the run holds the job's lock from the plan pass to its own
        cleanup (a resume waits for the run it replaces to finish stopping),
        refuses to start when a file it would use belongs to someone else
        (``DownloadRefused``), and removes only what the job created.
        """
        if _stop_requested(task, run_generation):
            return 1, "", "", None, False
        lock = _media_lock(task)
        if not lock.acquire(timeout=_STOP_WAIT):
            raise DownloadRefused(_(
                "The earlier run of this download is still stopping. Wait a moment and try again."
            ))
        try:
            return self._run_media_locked(task, command, run_generation)
        finally:
            _release_run_claims(task)
            lock.release()

    def _plan_pass(
        self, task: "VideoDownloadTask", command: list[str], run_generation: int | None = None,
        *, _retry_without_cookies: bool = False,
    ) -> "list[download_guard.PlannedItem] | None":
        """Ask yt-dlp which files the download will write (nothing is downloaded).

        None when the plan could not be made (no network, a site yt-dlp cannot
        list ahead, a stop): the run then relies on the checks that need no plan.
        """
        with yt_dlp_update.child_environment(_utf8_subprocess_env()) as env:
            return self._read_plan(env, task, command, run_generation, _retry_without_cookies)

    def _read_plan(
        self, env: dict[str, str] | None, task: "VideoDownloadTask", command: list[str],
        run_generation: int | None, _retry_without_cookies: bool,
    ) -> "list[download_guard.PlannedItem] | None":
        app = self.app

        def note(reason: str) -> None:
            # Not shown to the user: the real run reports its own errors, and the plan is an
            # extra check, not a requirement.
            logger.info("download plan pass skipped: %s", reason)

        plan_command = download_guard.plan_command(command)
        if _skip_network_launch(task, run_generation):
            return None
        try:
            proc = subprocess.Popen(
                plan_command,
                cwd=os.path.dirname(os.path.abspath(app.entry_file)),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                **new_session_kwargs(),
            )
        except OSError as e:
            note(str(e))
            return None
        _register_media_process(task, proc, run_generation)
        try:
            out, err = proc.communicate(timeout=_PLAN_TIMEOUT)
        except subprocess.TimeoutExpired:
            kill_download_tree(proc, children_first=True)
            try:
                proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001
                pass
            note("it took too long")
            return None
        except Exception as e:  # noqa: BLE001 - a plan pass must never break the download itself
            note(str(e))
            return None
        finally:
            if task.process is proc:
                task.process = None
        if _stop_requested(task, run_generation):
            return None
        if proc.returncode:
            last = (err or out or "").strip().splitlines()
            note(last[-1] if last else f"yt-dlp exit code {proc.returncode}")
            # Keep file ownership checks available when browser cookies are unreadable.
            stripped = strip_cookie_args(command)
            if (
                not _retry_without_cookies
                and stripped != command
                and is_cookie_extraction_error(err or out or "")
            ):
                value = str(app.app_config.get("cookies_from_browser", "") or "").strip()
                if cookies_unreadable_for_good(value, err or out or ""):
                    remember_cookie_failure(app, value)
                return self._plan_pass(task, stripped, run_generation, _retry_without_cookies=True)
            return None
        items = download_guard.parse_plan(out or "", command)
        if len(items) == 1 and re.search(r"(?m)^wts-source:True:https?$", out or ""):
            items = [download_guard.PlannedItem(items[0].source, items[0].final, direct_http=True)]
        # Every dispatched UI run has a generation, even if its queue slot
        # changed hands while the plan was being read.
        if len(items) > 1 and (run_generation is not None or app.__dict__.get("download_current") is task):
            raise DownloadRefused(_("This link opens several videos. Paste a link to one video."))
        return items or None

    def _claim_names(
        self, task: "VideoDownloadTask", command: list[str],
        items: "list[download_guard.PlannedItem] | None", created: list[str], preferred: int = 0,
        reserve: bool = False, *, response: dict[str, str] | None = None,
    ) -> "tuple[list[str], list[download_guard.PlannedItem] | None, dict[str, list[int]], int]":
        """Choose the names a run writes (the plain title, or the first free 'Title (N)') and
        claim them for *task*.

        Returns ``(command, items, resume_stamps, number)``; *number* is 0 for the plain name. *preferred*
        is the number the caption phase already wrote its files under: it is used again while it
        is still free for this job, so the captions and the video share one name.
        """
        app = self.app
        number = 0
        key = _job_key(task)
        token = id(task)
        direct = bool(items and items[0].direct_http)
        version = _remote_version(task.url, direct) if items and not reserve else {}
        if response is not None:
            response.update(version)
        with _CLAIMS_LOCK:
            claims = _load_claims()
            # Names this job owns: claimed by an earlier run of it, or by the same download
            # (link, format, range) before the app was restarted.
            # A stem this task claimed in this run of the app and finished has no entry left: it
            # stays the task's for a quick resume.
            owned = {
                s for s in (getattr(task, "claimed_stems", None) or [])
                if s not in claims or _claim_usable(s, claims[s], task, app)
            } | {
                s for s, rec in claims.items()
                if rec["key"] == key and _claim_usable(s, rec, task, app)
            }
            # Leave the old partial alone. Normal collision handling selects a
            # new number, including when resuming a previously numbered file.
            for stem in tuple(owned):
                prior_version = claims.get(stem, {}).get("version")
                if isinstance(prior_version, dict) and any(
                    name in prior_version and prior_version[name] != value for name, value in version.items()
                ):
                    owned.remove(stem)
                    # Keep a non-resumable reservation. Deleting the claim
                    # would let Re-run adopt the old task's created paths.
                    claims[stem].update(reserved=True, task="")
            resume_stamps = _resume_paths(task, created, claims, owned)
            resume_paths = set(resume_stamps)
            if not items and resume_paths:
                busy = _hold_run_names({_claim_stem(p, claims) for p in resume_paths}, token)
                if busy is not None:
                    raise DownloadRefused(_taken_message(busy))
            if items:
                held = {s for s, t in _RUN_CLAIMS.items() if t != token}
                held |= {s for s, rec in claims.items() if _held_by_another(rec, task, app)}
                # A partial proves nothing about a finished file restored beside it.
                # Exclude that name from all three routes, including choose_number.
                conflicts = download_guard.conflicting_partials(items, owned)
                held.update(conflicts)
                owned.difference_update(conflicts)
                keys = [download_guard.stem_key(i) for i in items]
                if not preferred:
                    resumable = {s for s in owned if s in claims and claims[s]["key"] == key}
                    claim_token = _task_token(task)
                    mine = {s for s in resumable if claims[s]["task"] == claim_token}
                    # Re-run gets a new token but retains its original destinations.
                    # They select among already valid claims, never establish ownership.
                    if not mine:
                        paths = getattr(task, "partial_paths", None) or []
                        mine = resumable.intersection(_claim_stem(p, claims) for p in paths)
                    verified_sources = {
                        p for p in resume_stamps
                        if isinstance(claims.get(_claim_stem(p, claims), {}).get("identities"), dict)
                    }
                    preferred = download_guard.resume_number(
                        items, mine or resumable, held, verified_sources=verified_sources,
                    )
                fixed = [download_guard.numbered(i, preferred) for i in items] if preferred > 0 else []
                if fixed and not (
                    any(download_guard.stem_key(c) in held for c in fixed)
                    or download_guard.find_clash(fixed, resume_paths, exact=True)
                ):
                    # The caption phase or an earlier partial already used this number.
                    number = preferred
                elif any(k in held for k in keys) or download_guard.find_clash(items, resume_paths, exact=True):
                    # The name is taken by a file that is not this job's (an earlier download, the
                    # same title from another link): write to the first free "Title (N)", never
                    # touching the existing file.
                    number = download_guard.choose_number(items, owned, held, resume_paths=resume_paths)
                # Bound retries on filesystems that report every lock as busy.
                for _attempt in range(16):
                    candidates = [download_guard.numbered(i, number) for i in items] if number else items
                    busy = _hold_run_names({download_guard.stem_key(i) for i in candidates}, token)
                    if busy is None:
                        break
                    held.add(busy)
                    number = download_guard.choose_number(items, owned, held, resume_paths=resume_paths)
                else:
                    raise DownloadRefused(_taken_message(items[0].final))
                plain = os.path.basename(items[0].final)
                if number:
                    command = download_guard.numbered_command(command, number)
                    items = candidates
                if number and number != preferred:
                    app.download_events.put((
                        "log", task,
                        for_details(f"--- {plain} is already in the folder; saving this download as "
                                    f"{os.path.basename(items[0].final)} ---"),
                    ))
                for item in items:
                    k = download_guard.stem_key(item)
                    if reserve and k in owned:
                        continue  # Keep genuine resume records through the caption pass.
                    prior = claims.pop(k, None)  # Newest claims survive the trim.
                    claims[k] = _new_claim(key, task, reserve)
                    previous = prior.get("version") if prior and k in owned else None
                    if version or isinstance(previous, dict):
                        claims[k]["version"] = {**(previous if isinstance(previous, dict) else {}), **version}
                        if response is not None and item is items[0] and direct:
                            # A failed probe must not discard the partial's known full length.
                            response.update(claims[k]["version"])
                    if prior and prior["key"] == key and isinstance(prior.get("identities"), dict):
                        # Going offline or failing to spawn leaves these
                        # files untouched. Keep their proof through launch.
                        retained = {p: stamp for p, stamp in resume_stamps.items()
                                    if _claim_stem(p, {k}) == k and prior["identities"].get(p) == stamp}
                        claims[k]["identities"] = retained
                        claims[k]["files"] = list(retained)
                        claims[k]["checked_inventory"] = prior.get("checked_inventory") is True
                    if prior and prior["key"] == key and (missing := _missing_of(prior)):
                        # The partial resumes behind the gaps its earlier run left.
                        claims[k]["missing"] = sorted(missing)
                        if isinstance(getattr(task, "missing_pieces", None), set):
                            task.missing_pieces |= missing
                    if not reserve and hasattr(task, "claimed_stems") and k not in task.claimed_stems:
                        task.claimed_stems.append(k)
                    # Only earlier media claims may authorize files in the snapshot.
                _save_claims(claims)
        return command, items, resume_stamps, number

    @staticmethod
    def _renumber_subtitles(
        task: "VideoDownloadTask", plan: list[download_guard.PlannedItem], old: int, new: int,
    ) -> None:
        """Follow a late media collision without moving edits or unrelated sidecars."""
        from core.convert import _install_new_output, _publish_new_output, _retire_unchanged

        files = getattr(task, "subtitle_files", None)
        if not files:
            return
        receipts = dict(getattr(task, "subtitle_receipts", {}))
        by_name = {
            receipt[0]: (key, kind, receipt)
            for key, group in receipts.items() if isinstance(group, dict)
            for kind, receipt in group.items() if isinstance(receipt, list)
            and len(receipt) == 3 and isinstance(receipt[0], str)
        }
        updated: dict[str, dict[str, Any]] = {}
        keys: dict[str, str] = {}
        # Match each original path only once, longest stem first (Talk and Talk.Part2).
        remaining = dict(files)
        for item in sorted(plan, key=lambda i: len(i.final), reverse=True):
            before = download_guard.numbered(item, old) if old else item
            after = download_guard.numbered(item, new) if new else item
            prefix = os.path.splitext(before.final)[0] + "."
            # Install captions first. The OTR must point to the actual new name.
            for path, snapshot in sorted(remaining.items(), key=lambda pair: pair[0].endswith(".otr")):
                if not os.path.normcase(path).startswith(os.path.normcase(prefix)):
                    continue
                del remaining[path]
                target = os.path.splitext(after.final)[0] + "." + path[len(prefix):]
                try:
                    if not _unchanged_file(path, snapshot):
                        continue
                    entry = by_name.get(os.path.basename(path))
                    # A retry may have replaced a receipt after an edit with the same size and time.
                    if receipts and not entry:
                        continue
                    if entry and _verified_output(task.folder, entry[2]) != path:
                        continue
                    digest = entry[2][2] if entry else ""
                    if entry and entry[1] == ".otr":
                        new_track = updated.get(entry[0], {}).get("track")
                        if not new_track:
                            continue
                        data = json.loads(Path(path).read_bytes())
                        data["media"] = new_track[0]
                        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
                        digest = hashlib.sha256(payload).hexdigest()
                        target = _publish_new_output(target, payload, ownership=files)
                        moved = False
                    else:
                        moved = _install_new_output(path, target, ownership=files)
                    if entry:
                        key, kind, _ = entry
                        proof = [os.path.basename(target), _stamp_fields(files[target]), digest]
                        if _verified_output(task.folder, proof) != target:
                            continue
                        updated.setdefault(key, {})[kind] = proof
                        if kind == "track" and receipts[key].get("hash") == digest:
                            updated[key]["hash"] = digest
                            keys[key] = os.path.basename(os.path.splitext(after.final)[0]) + "." + key[
                                len(os.path.basename(prefix)):]
                    if not moved and _unchanged_file(path, snapshot):
                        _retire_unchanged(path, snapshot)
                    files.pop(path, None)
                except (OSError, ValueError, TypeError) as error:
                    logger.warning("Could not move subtitle %s to %s: %s", path, target, error)
        if keys:
            for old_key, new_key in keys.items():
                receipts.pop(old_key, None)
                receipts[new_key] = updated[old_key]
            task.subtitle_receipts = receipts

    def _run_media_locked(
        self, task: "VideoDownloadTask", command: list[str], generation: int | None
    ) -> tuple[int, str, str, str | None, bool]:
        with yt_dlp_update.child_environment(_utf8_subprocess_env()) as env:
            return self._transfer_media(env, task, command, generation)

    def _transfer_media(
        self, env: dict[str, str] | None, task: "VideoDownloadTask", command: list[str], generation: int | None,
        retry_size: str | None = None,
    ) -> tuple[int, str, str, str | None, bool]:
        app = self.app
        folder = str(getattr(task, "folder", "") or "")
        created = getattr(task, "created_paths", None)
        if not isinstance(created, list):
            created = []
            try:
                task.created_paths = created
            except AttributeError:
                pass
        command = download_guard.with_keep_source(command)
        # A name claim cannot prove that a source survived a pause unchanged.
        snapshots = getattr(task, "source_snapshots", {})
        for source in getattr(task, "pending_sources", ()):
            if os.path.lexists(source) and (
                source not in snapshots or not _unchanged_file(source, snapshots[source])
            ):
                raise DownloadRefused(_taken_message(source))
        original_command = list(command)
        audio = download_guard.command_audio_format(command) is not None
        items = self._plan_pass(task, command, generation)
        if _stop_requested(task, generation):
            return 1, "", "", None, False
        preferred = getattr(task, "name_number", 0)
        preferred = preferred if isinstance(preferred, int) else 0
        plan = items
        response: dict[str, str] = {}
        command, items, resume_stamps, number = self._claim_names(
            task, command, items, created, preferred, response=response,
        )
        resumed_paths = set(resume_stamps)
        if plan and items and number != preferred:
            self._renumber_subtitles(task, plan, preferred, number)
            self._checkpoint_subtitles(task)
            task.name_number = number
        # What was in the folder before this run: a file of this list that the job
        # did not create is not the job's to resume, convert or delete.
        before = _listing(folder)
        # Discard stale announcements before cancellation or audio cleanup
        # can mistake a restored file for a source from a previous attempt.
        if items:
            current_stems = {download_guard.stem_key(item) for item in items}
            resumed_paths = {p for p in resumed_paths if _claim_stem(p, current_stems) in current_stems}
        created[:] = [
            p for p in created if download_guard.norm(p) in resumed_paths or (
                download_guard.norm(p) not in before and any(download_guard.is_own(r, [p]) for r in resumed_paths)
            )
        ]
        try:
            # Permission to continue a legacy partial does not grant
            # permission to delete it. Require the exact previous receipt.
            verified: set[str] = set()
            if resumed_paths:
                with _CLAIMS_LOCK:
                    claims = _load_claims()
                for path in resumed_paths:
                    claim = claims.get(_claim_stem(path, claims), {})
                    receipt = claim.get("identities")
                    if (claim.get("checked_inventory") is True and isinstance(receipt, dict)
                            and receipt.get(path) == resume_stamps[path]
                            and _media_stamp(path) == resume_stamps[path]):
                        verified.add(path)
            task._start_listing = before - verified
        except AttributeError:
            pass

        def foreign(path: str) -> bool:
            key = download_guard.norm(path)
            return key in before and key not in resumed_paths

        if _skip_network_launch(task, generation):
            return 1, "", "", None, False
        # Only the real transfer prints this marker. The plan must remain
        # a simulation and progress/destination messages must remain enabled.
        segmented = live = False
        index = command.index("--") if "--" in command else len(command)
        command[index:index] = ["--no-quiet", "--no-simulate", "--print=before_dl:wts-stream:%(protocol)s:%(is_live)s"]
        done_prefix = "wts-audio-done:"
        if audio:
            index = command.index("--") if "--" in command else len(command)
            command[index:index] = ["--no-quiet", f"--print=after_move:{done_prefix}%(filepath)s"]
        proc = subprocess.Popen(
            command,
            cwd=os.path.dirname(os.path.abspath(app.entry_file)),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            # Isolate so a cancel/exit can kill yt-dlp AND its ffmpeg merge
            # child (otherwise orphaned, holding the .part/output handle).
            **new_session_kwargs(),
        )
        _register_media_process(task, proc, generation)

        saved_path: str | None = None
        saved_is_final = False
        last_error_line = ""
        last_line = ""
        refused: str | None = None
        last_source: str | None = None
        convert_open: str | None = None        # audio file being written, not yet complete
        pairs: list[tuple[str, str]] = []      # (source, audio file) per extracted item
        sources: list[str] = []                # sources this run downloaded in audio mode
        reused: dict[str, list[int]] = {}
        # Iterate THIS run's stdout/wait, never the shared task.process
        # attribute: a pause+resume can assign a newer run's Popen to
        # task.process while this loop is still draining, and
        # task.process.wait() would then block on (and mis-report) the new
        # download instead of this one.
        source_path = items[0].source if items and plan and plan[0].direct_http else ""
        partial = resume_stamps.get(download_guard.norm(source_path + ".part")) if source_path else None
        size_hash = retry_size if retry_size is not None else response.get("Content-Length")
        short_wav = False
        wrong_range = False
        transferred = None
        sleeping = False
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip()
            if line and (sleeping or line.startswith("[download] Sleeping ")):
                delay = _sleep_seconds(line)
                if delay or sleeping:
                    deadline = time.monotonic() + delay if delay else 0
                    app.download_events.put(_RunEvent("download_wait", task, deadline, generation))
                sleeping = bool(delay)
            if line.startswith("wts-stream:"):
                segmented = any(tag in line for tag in ("m3u8", "dash"))
                live = line.endswith(":True")
                continue
            if audio and line.startswith(done_prefix):
                # A later item can fail before it announces any destination.
                # Once this item is complete it can never be a partial again.
                convert_open = None
                last_source = None
                continue
            parsed = parse_progress_line(line)
            if partial and line.startswith("[download] Resuming download at byte "):
                wrong_range |= line.split()[-1] != str(partial[2])
            if partial and line == "[download] Unable to resume":
                # yt-dlp can write the rejected 206 body as a complete file.
                wrong_range = True
            if parsed and parsed.get("status") == "finished":
                transferred = parsed.get("downloaded_bytes")
            if parsed and "percent" in parsed:
                app.download_events.put(_RunEvent("progress", task, float(parsed["percent"]), generation))
            elif line:
                last_line = line
                # Case-insensitive: yt-dlp emits both "ERROR:" and
                # lowercase "[error]"-style lines depending on the
                # extractor/postprocessor, and an uppercase-only match
                # silently missed the real reason on the latter.
                if "error" in line.lower():
                    last_error_line = line
                kind = _announcement(line)
                if kind is not None:
                    path = kind[1]
                    taken = ""
                    if kind[0] in ("dest", "already", "extract"):
                        # A second writer can finish after the snapshot. An
                        # existing movie is usable only as a verified resume.
                        key = download_guard.norm(path)
                        # Gone already: a quick merge used the piece up before its line was read.
                        if kind[0] == "already" and (
                            key not in resumed_paths or _media_stamp(path) not in (None, resume_stamps[key])
                        ):
                            taken = path
                        elif foreign(path):
                            taken = path
                        elif kind[0] == "dest" and foreign(path + ".part"):
                            taken = path + ".part"
                        elif kind[0] == "dest":
                            # The plan avoids these names. Without a plan, stop while the
                            # merge or conversion that would overwrite them is still ahead.
                            taken = next((p for p in _scratch_files(task, path, command) if foreign(p)), "")
                    if taken:
                        # Not the job's file: stop before yt-dlp resumes, converts or
                        # reports it (the plan pass normally refuses this earlier).
                        refused = taken
                        kill_download_tree(proc)
                        break
                    if kind[0] == "dest":
                        convert_open = None
                        last_source = path
                        if download_guard.norm(path + ".part") not in before:
                            # Starts from its first piece, so earlier gaps may close.
                            pieces = getattr(task, "missing_pieces", None) or set()
                            pieces -= {p for p in pieces if p[0] == download_guard.norm(path)}
                        _add_path(created, path)
                        if audio:
                            sources.append(path)
                    elif kind[0] == "already":
                        convert_open = None
                        last_source = path
                        reused[path] = resume_stamps[download_guard.norm(path)]
                        # A restart has no in-memory list of the last run's
                        # sources. Preserve only the verified ones on retry.
                        if download_guard.norm(path) in resumed_paths:
                            _add_path(created, path)
                            if audio:
                                _add_path(sources, path)
                    elif kind[0] == "merge":
                        _add_path(created, path)
                    elif kind[0] == "extract":
                        short_wav = short_wav or bool(last_source) and _short_wav(last_source)
                        convert_open = path
                        # Pause is visible before the process finishes stopping.
                        # Remember the completed input as extraction begins.
                        if last_source and last_source not in snapshots:
                            try:
                                snapshots[last_source] = os.stat(last_source, follow_symlinks=False)
                            except OSError:
                                logger.debug("Cannot verify audio source %s", last_source, exc_info=True)
                        _add_path(created, path)
                        pairs.append((last_source or "", path))
                elif part := download_guard.missing_part(line):
                    _note_missing(task, last_source or "", part)
                _remember_formats(task, line)
                dest = parse_destination_line(line)
                if dest is not None:
                    path, is_final = dest
                    _remember_partial(task, line, path)
                    # A final (post-processed) path wins and locks; a plain
                    # per-stream fragment never overwrites a final one,
                    # because fragments are deleted during a merge.
                    if is_final or not saved_is_final:
                        saved_path = path
                        saved_is_final = saved_is_final or is_final
                elif rewrite := _REWRITE_RE.match(line.strip()):
                    _remember_partial(task, line, rewrite[1] or rewrite[2])
                app.download_events.put(("log", task, for_details(line)))  # yt-dlp's own output

        return_code = proc.wait()
        if task.process is proc:
            task.process = None
        stopped = bool(return_code) or _stop_requested(task, generation)
        # There may be more output and a long wait after an "already"
        # line. Never give the original claim a replacement's identity.
        for path, expected in reused.items():
            current = _media_stamp(path)
            # The merger can legitimately consume an intermediate stream.
            if current is not None and current != expected:
                _drop_path(created, path)
                refused = refused or path
        if segmented and saved_path and not stopped and refused is None:
            check_timeline = not live and "--download-sections" not in command and "--sponsorblock-remove" not in command
            timeline = (_stream_seconds(task.url) or None) if check_timeline else 0
            check = _packet_check(saved_path, timeline)
            stopped = _stop_requested(task, generation)
            if check < 0 and not stopped:
                _forget_claims(task, release_names=False)
                created.clear()
                reason = _("{name} could not be read as audio or video.", name=os.path.basename(saved_path))
                return 1, reason, "", None, False
            if check > 0 and not stopped and not getattr(task, "missing_pieces", None):
                if check == 2:
                    notice = about_file(saved_path, _("Some audio may be missing from this recording."))
                    app.download_events.put(("log", task, for_person(notice, problem=True)))
                else:
                    _note_missing(task, saved_path, "coverage")
        # Check raw bytes before extraction/remux changes the file size.
        if refused is None and (partial or retry_size is not None) and not _stop_requested(task, generation):
            owned = _media_snapshot(source_path)
            if owned and not pairs and (transferred is not None or retry_size is not None or wrong_range):
                transferred = owned.st_size
            mismatch = size_hash and transferred is not None and (
                hashlib.sha256(str(transferred).encode()).hexdigest() != size_hash
            )
            if wrong_range or mismatch:
                _forget_claims(task, release_names=False)
                created.clear()
                if retry_size is not None:
                    return 1, "Incomplete download", "", None, False
                # Only retire the exact renamed partial. Other outputs stay
                # untouched and the new plan will choose a free name.
                if (not stopped and owned and partial and download_guard.norm(source_path + ".part") in verified
                        and partial[1] and _stamp_fields(owned)[:2] == partial[:2]
                        and owned.st_size == transferred and not pairs):
                    _remove_job_file(app, task, source_path, "incomplete download", owned=owned)
                fresh = original_command
                fresh[fresh.index("-c")] = "--no-continue"
                return self._transfer_media(env, task, fresh, generation, size_hash or "")
        # Same-format extraction can finish before we read its announcement.
        # In that case yt-dlp kept the original under a different name.
        if short_wav or (not stopped and not refused and any(
            src == dst and src.lower().endswith(".wav") and not foreign(orig := src[:-4] + ".orig" + src[-4:])
            and _short_wav(orig) for src, dst in pairs
        )):
            # Tell, do not refuse: the file on the server itself can be cut.
            if not stopped and saved_path and not getattr(task, "missing_pieces", None):
                _note_missing(task, saved_path, "coverage")
        if refused is None:
            # Never stamp a restored source as ours on failure, or adopt it
            # as a completed file when the converter exits successfully.
            for source in {s for s, _ in pairs if s}:
                snapshot = snapshots.get(source)
                key = download_guard.norm(source)
                if (snapshot is None or _media_stamp(source) != _stamp_fields(snapshot)
                        or (key in resumed_paths and resume_stamps[key] != _stamp_fields(snapshot))):
                    _drop_path(created, source)
                    _drop_path(sources, source)
                    resumed_paths.discard(key)
            if convert_open and stopped:
                # ExtractAudio announces this name before opening it. We cannot
                # distinguish a partial from a recording restored during wait.
                # Leave it alone and make a retry pick a free destination.
                if os.path.lexists(convert_open):
                    app.download_events.put((
                        "log", task, for_person(
                            _("Cancelled. A partial copy may remain in {folder}.",
                              folder=os.path.dirname(convert_open)), problem=True,
                            detail=f"Audio conversion stopped. Check this unverified file: {convert_open}"),
                    ))
                _drop_path(created, convert_open)
                resumed_paths.discard(download_guard.norm(convert_open))
                pairs = [p for p in pairs if p[1] != convert_open]
            # The source of a converted item is the job's own copy (yt-dlp was told to keep
            # it): remove it once the audio file is complete, never a file the job did not create.
            for source, audio_file in pairs:
                if (source and download_guard.norm(source) != download_guard.norm(audio_file)
                        and download_guard.is_own(source, created)):
                    snapshot = snapshots.get(source)
                    if snapshot is not None and _is_nonempty_file(audio_file):
                        _remove_job_file(app, task, source, "converted source", owned=snapshot)
                    resumed_paths.discard(download_guard.norm(source))
                    _drop_path(created, source)
                    if source in sources:
                        sources.remove(source)
            earlier = [p for p in (getattr(task, "pending_sources", None) or [])
                       if download_guard.norm(p) in resumed_paths]
            pending: list[str] = [*earlier, *(s for s in sources if s not in earlier)]
            task.pending_sources = [
                s for s in pending
                if os.path.exists(s) and not any(
                    download_guard.norm(s) == download_guard.norm(src) for src, _a in pairs
                )
            ]
            if not stopped:
                task.pending_sources = []
                if hasattr(task, "completed_media"):
                    task.completed_media = {
                        download_guard.norm(p): stamp for p in [*created, *resumed_paths]
                        if (stamp := _media_stamp(p)) is not None
                    }
                task.source_snapshots = {}
                created.clear()
                task.missing_parts = len(getattr(task, "missing_pieces", None) or ())
                task.missing_pieces = set()
                if task.missing_parts:
                    app.download_events.put(("log", task, _missing_notice(task, task.missing_parts)))
                task.partial_paths = []
                task.partial_stamps = None
                task.merge_temps = set()
                task.stream_format_ids = set()
                _forget_claims(task, release_names=False)
                try:
                    # Keep foreign pre-existing files out of filename recovery.
                    task._start_listing = before - resumed_paths
                except AttributeError:
                    pass
            else:
                task.source_snapshots = {s: snapshots[s] for s in task.pending_sources if s in snapshots}
                _note_claim_files(task, [*created, *task.pending_sources,
                                         *getattr(task, "merge_temps", ())])
        if refused is not None:
            raise DownloadRefused(_taken_message(refused))
        return return_code, last_error_line, last_line, saved_path, saved_is_final

    def _media_phase(self, task: "VideoDownloadTask", run_generation: int | None = None) -> None:
        app = self.app
        cookie_setting = str(app.app_config.get("cookies_from_browser", "") or "")
        configured = bool(_cookies_from_browser_args(cookie_setting))
        # This run already found the browser's cookies unreadable: the command is built without
        # them (_cookies_setting), so say so once instead of trying and failing again.
        skipped_cookies = configured and cookies_failed_before(app, cookie_setting)
        cookies_configured = configured and not skipped_cookies
        if skipped_cookies:
            app.download_events.put((
                "log", task, for_details(
                    f"Log-in cookies from {cookie_setting.strip()} are skipped: they could not be "
                    "read earlier in this session."),
            ))

        return_code, last_error_line, last_line, saved_path, _ = (
            self._run_media_process(task, self.build_download_command(task), run_generation)
        )

        if run_generation is not None and getattr(task, "_run_generation", run_generation) != run_generation:
            # Pause+fast-resume while this run was draining the killed
            # media process: a newer run owns the task now, so stay
            # completely silent — no cookie retry (a second yt-dlp that
            # would clobber task.process), no "error" post (it would flip
            # the fresh run's row to error and release its slot). A stale
            # "paused" done event is likewise already guarded in _finish.
            return

        # A cookie-jar read failure (browser still open, locked profile,
        # unsupported keyring, ...) is a LOCAL problem, not the site
        # rejecting the request — most URLs don't need the cookies at all,
        # so retry once without them before giving up. This keeps "Cookies
        # from browser" usable for the sites that actually need it while no
        # longer breaking every other download whenever the browser happens
        # to be open.
        retried_without_cookies = False
        cookies_unreadable = skipped_cookies  # for good: only those are remembered
        if (
            return_code
            and not task.cancelled
            and not getattr(task, "paused", False)
            and cookies_configured
            and _is_cookie_extraction_error(last_error_line or last_line)
        ):
            retried_without_cookies = True
            # Chrome / Edge / Brave on Windows encrypt cookies so only the
            # browser itself can read them (App-Bound Encryption; "Failed to
            # decrypt with DPAPI" or "Could not copy ... cookie database");
            # closing the browser does not help there, unlike a locked file.
            cookies_unreadable = self._note_cookie_failure(
                task, last_error_line or last_line, "this download"
            )
            return_code, last_error_line, last_line, saved_path, _ = (
                self._run_media_process(
                    task, self.build_download_command(task, force_no_cookies=True), run_generation,
                )
            )
            if (
                run_generation is not None
                and getattr(task, "_run_generation", run_generation) != run_generation
            ):
                # Same staleness check as above the retry, re-applied: the
                # retry's own process drain is exactly as long-running and
                # blocking as the first one, so a pause+fast-resume landing
                # DURING the retry must be caught here too -- without this,
                # a stale run could still post a terminal event for, or
                # release the download slot out from under, the fresh run
                # the resume already started.
                return

        if task.cancelled:
            self.remove_partial_files(task)
            self._post_terminal("done", task, "cancelled", run_generation)
        elif getattr(task, "paused", False):
            # R2 stop-and-continue "pause": the process was tree-killed by
            # pause_download, so the wait() returns nonzero — but this is a
            # deliberate hold, not a failure. Land on "paused" and keep the
            # partial .part so a later resume continues via -c/--continue.
            self._post_terminal("done", task, "paused", run_generation)
        elif return_code:
            # Surface the real reason (yt-dlp's ERROR line) rather than a
            # bare exit code, so a login-walled site (Facebook → enable
            # "Cookies from browser") or a site-specific failure
            # (Dailymotion HLS) is actually diagnosable from the queue.
            reason = last_error_line or last_line
            msg = f"Download failed (yt-dlp exit code {return_code})"
            if reason:
                msg = f"{msg}: {reason}"
            low = reason.lower()
            if mentions_missing_js_runtime(reason):
                msg += "  — " + missing_js_runtime_hint(app.yt_dlp_path())
            # A file-system error is reported as what it is, never as a cookie or login problem.
            elif file_system_hint(low):
                msg += "  — " + file_system_hint(low)
            # Cookies are blamed only when the request without them failed on a login wall.
            elif (retried_without_cookies or skipped_cookies) and cookies_unreadable and (
                looks_like_login_wall(reason) or _mentions_login(low)
            ):
                msg += "  — " + cookies_blocked_text()
            elif retried_without_cookies and looks_like_login_wall(reason):
                msg += (
                    "  — could not read cookies from your browser, and the "
                    "download failed again without them too: this video "
                    "most likely needs a logged-in session. Fully close the "
                    "browser picked under 'Log-in cookies' (Download tab) and "
                    "retry so yt-dlp can read its cookie jar, or the video "
                    "may simply be private."
                )
            # ENOSPC as Python and ffmpeg word it, and Windows' own text for
            # ERROR_DISK_FULL (112) and ERROR_HANDLE_DISK_FULL (39).
            elif any(k in low for k in _DISK_FULL_CUES):
                msg += "  — your disk is full: clear some space and try again."
            # Specific phrases only — bare "age"/"account" matched unrelated
            # errors ("storage", "page", "message").
            elif _mentions_login(low):
                if cookies_configured:
                    msg += (
                        "  — the site still wants a logged-in session: check "
                        "that you are logged in to it in the browser picked "
                        "under 'Log-in cookies' (Download tab), then retry."
                    )
                else:
                    msg += (
                        "  — this site likely needs a logged-in session: pick "
                        "your browser under 'Log-in cookies' in the Download "
                        "tab and retry."
                    )
            elif (
                yt_dlp_update.looks_outdated(reason)
                and not yt_dlp_update.can_self_update()
            ):
                # No "Update it" bar here (the macOS app's yt-dlp cannot
                # update itself), so say what does help.
                msg += "  — " + yt_dlp_update.outdated_hint()
            self._post_terminal("error", task, msg, run_generation)
            if yt_dlp_update.should_offer_update(reason):
                self._offer_yt_dlp_update(reason)
        else:
            payload = {"status": "finished", "saved_path": saved_path}
            self._post_terminal("done_full", task, payload, run_generation)

    def poll(self) -> None:
        app = self.app
        # Stop pumping (and re-arming) once shutdown begins so no new
        # download work starts during teardown (Audit P2-5).
        if getattr(app, "_closing", False):
            return
        try:
            self._poll_once()
        finally:
            app.after(300, self.poll)

    _polling: bool = False

    def poll_behind_window(self) -> None:
        """:meth:`poll` while a native window of macOS stops Tk's timers. No event opens a window."""
        if not getattr(self.app, "_closing", False):
            self._poll_once()

    def _poll_once(self) -> None:
        if self._polling:
            return  # an event is being handled further up
        self._polling = True
        try:
            self._take_events()
        finally:
            self._polling = False

    def wait_seconds(self, task: "VideoDownloadTask") -> int:
        wait = self._waits.get(id(task))
        if wait and task.status == "running" and wait[1] == getattr(task, "_run_generation", None):
            return wait[3]
        return 0

    def _tick_waits(self) -> bool:
        # Share the existing Tk poll timer. Repaint only when the displayed second changes.
        if not self._waits:
            return False
        now = time.monotonic()
        live = {id(t) for t in self.app.download_queue}
        changed = False
        for key, (task, generation, deadline, shown) in list(self._waits.items()):
            remaining = math.ceil(deadline - now)
            if (remaining <= 0 or key not in live or task.status != "running"
                    or generation != getattr(task, "_run_generation", None)):
                del self._waits[key]
                changed = True
            elif remaining != shown:
                self._waits[key] = (task, generation, deadline, remaining)
                changed = True
        return changed

    def _take_events(self) -> None:
        app = self.app
        processed_any = False
        while True:
            try:
                event = app.download_events.get_nowait()
                kind, task, payload = event
            except Empty:
                break
            processed_any = True

            try:
                self._dispatch_event(
                    app, kind, task, payload,
                    generation=getattr(event, "generation", None),
                    output_paths=getattr(event, "output_paths", None),
                )
            except Exception:  # noqa: BLE001
                # One malformed/unexpected event must never wedge the whole
                # download pump -- an uncaught exception here would skip the
                # app.after(300, self.poll) re-arm below and silently stop
                # ALL further download progress/done/error events.
                logger.exception("Download event handling failed for %r", kind)

        if self._tick_waits() or processed_any:
            # Rebuild the Treeview ONCE per tick, after the whole batch is
            # drained -- not once per event. A single active download can
            # emit dozens of progress/log lines per tick; rebuilding the
            # full Treeview that many times in one frame was pure waste.
            # Guarded the same way as _dispatch_event above: a failure here
            # must not skip the re-arm below and wedge the pump.
            try:
                app.refresh_download_queue()
            except Exception:  # noqa: BLE001
                logger.exception("Download queue refresh failed")

        # A row that waits for another row's transcription gets no download event when that ends.
        if any(getattr(row, "media_source", None) is not None and row.status == "waiting"
               for row in _app_attr(app, "download_queue", ())):
            try:
                self.process_queue()
            except Exception:  # noqa: BLE001
                logger.exception("Could not start the next download")

    def _dispatch_event(
        self, app: "App", kind: str, task: "VideoDownloadTask", payload: Any,
        *, generation: int | None = None, output_paths: list[str] | None = None,
    ) -> None:
        """The per-event body of :meth:`poll`, split out so it can be
        wrapped in one try/except there without re-indenting every branch.

        ``generation`` is the ``_run_generation`` of the run that posted a
        progress, status or terminal event. A pause + resume in the gap
        between the post and this poll tick re-dispatches the same task
        object under a newer generation; the old run's event would then
        finish or fail the resumed run and release the download slot its
        process still holds (and could start its auto-transcription), so
        it is dropped here. An event with no generation is always applied.
        """
        if (
            generation is not None
            and getattr(task, "_run_generation", generation) != generation
        ):
            logger.debug(
                "Dropping the %r event of a superseded download run (%s < %s)",
                kind, generation, getattr(task, "_run_generation", None),
            )
            return
        if kind == "download_wait":
            self._waits[id(task)] = (task, generation, payload, 0)
            return
        if kind in ("progress", "done", "done_full", "error", "subtitle_status"):
            self._waits.pop(id(task), None)
        if kind == "progress":
            # Defensive coercion: a non-numeric / NaN / inf percent
            # (a malformed yt-dlp progress JSON, a future event source)
            # would make int(payload) raise ValueError/OverflowError,
            # which _dispatch_event's caller now catches -- but coerce
            # defensively anyway so a bad payload degrades to 0% instead
            # of being swallowed as a logged, silently-dropped event.
            try:
                pct = float(payload)
            except (TypeError, ValueError):
                pct = 0.0
            if pct != pct or pct in (float("inf"), float("-inf")):
                pct = 0.0
            task.progress = min(100, max(0, int(pct)))
        elif kind == "log":
            app.log(payload)
        elif kind == "subtitle_note":
            task.subtitle_note = str(payload)
        elif kind == "subtitle_status":
            # This label is next to the link's language picker. A paused row
            # can still be draining while another link is being inspected.
            fields = getattr(app, "__dict__", {})
            url_var = fields.get("download_url_var")
            current = fields.get("download_current")
            if current is not None and current is not task:
                return
            if current is None and getattr(self, "_subtitle_status_owner", id(task)) != id(task):
                return
            if url_var is not None and task.url != smtv_mod.clean_url(url_var.get()):
                return
            app.subtitle_status_var.set(payload)
        elif kind == "done":
            self._finish(task, payload, saved_path=None)
            self._hide_yt_dlp_offer_after(payload)
        elif kind == "done_full":
            if output_paths and not _stop_requested(task, generation):
                task.transcript_paths = output_paths
            self._finish(task, payload["status"], saved_path=payload.get("saved_path"))
            self._hide_yt_dlp_offer_after(payload["status"])
        elif kind == "error":
            # Late-error guard, the error-event twin of _finish's
            # late-success guard: the worker posts "error" while the task
            # is still live, but the event then waits in download_events
            # for the next poll tick (up to 300 ms), and some producers
            # (the SMTV except branch, the _run_task except branches)
            # never check the stop flags at all before posting. A
            # cancel/pause click landing in that gap already owns the row;
            # flipping it to "error" would undo the stop state — on a
            # paused row that drops the Resume action, exactly the
            # failure mode the caption-only pause guard exists to prevent.
            # Land on the task's stop state instead and keep the message
            # in the log, mirroring how _finish converts a late
            # "finished" to the stop state.
            if getattr(task, "cancelled", False):
                task.status = "cancelled"
            elif getattr(task, "paused", False):
                task.status = "paused"
            else:
                task.status = "error"
                _report_download_failure(app, task, classify_download_error(str(payload or "")))
            import time as _time
            if getattr(task, "end_time", None) is None:
                try:
                    task.end_time = _time.time()
                except AttributeError:
                    pass
            app.log(for_person(
                about_file(getattr(task, "title", "") or "", str(payload)), detail=str(payload), problem=True,
            ) if task.status == "error" else for_details(str(payload)))
            # Close the history row too: left "running" it read
            # "interrupted" on the next launch, with no error text.
            paths = (output_paths or []) if task.status == "error" else []
            if paths:
                if getattr(task, "caption_only", False):
                    task.transcript_paths = paths
                task.saved_path = paths[0]
            self._finish_history(task, task.status, paths, error=str(payload or ""))
            self._playlist_result(task, str(payload) if task.status == "error" else "")
            if app.download_current is task:
                app.download_current = None
            self.process_queue()
        else:
            logger.warning("Unrecognized download event kind: %r", kind)
        if kind in ("done", "done_full", "error") and getattr(app, "__dict__", {}).get("_star_longest"):
            app._star_queue_end(successful=task.status == "finished" and not getattr(task, "transcript_error", ""))

    def _start_history(self, task: "VideoDownloadTask") -> None:
        """Open the task's history row. A paused or retried task that already
        has one continues in it, so one download is one row (every resume
        used to add a row and leave the old one "paused")."""
        history = getattr(self.app, "history", None)
        if history is None:
            return
        task._history_start_attempted = True
        try:
            row = int(getattr(task, "history_id", 0) or 0)
            if row and history.reopen_download(row):
                return
            task.history_id = history.insert_download(
                url=task.url, title=task.title, folder=task.folder,
                format_label=task.format_label,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Could not record the download in history")
            # A transient reopen failure must not orphan a saved queue entry.
            if not getattr(task, "saved_queue_state", ""):
                task.history_id = 0

    def _subbed_without_video(self, task: "VideoDownloadTask", saved_path: str) -> str:
        """A "Make subtitled video" download with no picture: the row ends as
        an error here, before a transcription that could not be used. Returns
        the error text, or "" when the chain may go on."""
        if not getattr(task, "make_subbed_video", False):
            return ""
        from app.services import subbed_video
        return subbed_video.refuse_without_video(self.app, task, saved_path)

    def _finish_history(
        self, task: "VideoDownloadTask", status: str, output_paths: list[str],
        *, error: str = "", transcript_pending: bool = False,
    ) -> bool:
        """Finalise the task's history row; one retry on a failure (a short
        database lock), then an error in the log rather than a silent
        "running" row that the next launch shows as "interrupted"."""
        history = getattr(self.app, "history", None)
        row = int(getattr(task, "history_id", 0) or 0)
        if history is None or (not row and not getattr(task, "_history_start_attempted", False)):
            return True
        media_info = None
        if (status == "finished" and len(output_paths) == 1 and not getattr(task, "caption_only", False)
                and not getattr(task, "make_subbed_video", False)):
            media_info = _media_info(task, output_paths[0])
        if status == "finished" and (missing := getattr(task, "missing_parts", 0)):
            media_info = {**(media_info or {}), "missing_parts": missing}
        if status == "finished" and (key := getattr(task, "video_key", None)):
            media_info = {**(media_info or {}), "video_key": key}
        last: Exception | None = None
        for _attempt in range(2):
            try:
                written = history.finish_download(
                    row, status=status, output_paths=output_paths,
                    detected_language=getattr(task, "detected_language", "") or "",
                    error=error, media_info=media_info, transcript_pending=transcript_pending,
                )
                if written is not False:
                    return True
                last = RuntimeError("Download history row was not found")
                break
            except Exception as e:  # noqa: BLE001
                last = e
        logger.error("history record update failed for download %s: %s", row, last)
        # The subtitle-burn thread calls this too: log through the thread-safe
        # path when the app has one (the plain log writes a Tk widget).
        log = getattr(self.app, "log_threadsafe", None) or self.app.log
        log(f"history record update failed: {last}")
        return False

    def remove_partial_files(self, task: "VideoDownloadTask") -> list[str]:
        """Delete what a cancelled download left in the user's folder: the
        ``.part`` / ``.ytdl`` / ``.part-Frag*`` files and unmerged streams
        of the files yt-dlp announced. Only for a cancel: a pause keeps them
        so a resume continues. Returns the removed paths."""
        removed: list[str] = []
        paths = list(getattr(task, "partial_paths", None) or [])
        created = list(getattr(task, "created_paths", None) or [])
        listing = getattr(task, "_start_listing", None) or frozenset()
        with _CLAIMS_LOCK:
            claims = _load_claims()

        def protected(path: str) -> bool:
            record = claims.get(_claim_stem(path, claims))
            if record is None:
                return False
            if _held_by_another(record, task, self.app):
                return True
            # A user can replace a partial or an unconverted recording
            # while the failed row is waiting for Retry or Cancel.
            identities = record.get("identities")
            if isinstance(identities, dict):
                key = download_guard.norm(path)
                return key not in identities or identities[key] != _media_stamp(path)
            return False

        for dest in paths:
            for leftover in partial_download_files(
                dest, paths, getattr(task, "stream_format_ids", None) or None,
                merge_temp=dest in getattr(task, "merge_temps", ()),
            ):
                # A partial that another task holds (its claim is written under that task, which is
                # running, paused or queued) is not this task's to delete, whatever name this task
                # once announced. The claim of a task that is done with it protects nothing.
                snapshot = _media_snapshot(leftover)
                if snapshot is None or protected(leftover):
                    continue
                # A file that was in the folder before the run and that the job did not
                # create is somebody else's, even when its name matches an announced one.
                key = download_guard.norm(leftover)
                if key in listing:
                    continue
                stamps = getattr(task, "partial_stamps", None)
                if stamps is not None and stamps.get(key) != _stamp_fields(snapshot):
                    continue
                try:
                    from core.convert import _retire_unchanged
                    _retire_unchanged(leftover, snapshot)
                    if not os.path.lexists(leftover):
                        removed.append(leftover)
                except OSError as e:
                    self.app.download_events.put(
                        ("log", task, f"Could not remove the partial file {leftover}: {e}")
                    )
        # The audio sources a cancelled audio download had fetched but not converted.
        for source in list(getattr(task, "pending_sources", None) or []):
            if protected(source):
                continue
            if download_guard.is_own(source, created) and os.path.isfile(source):
                try:
                    snapshot = getattr(task, "source_snapshots", {}).get(source)
                    if snapshot is None or not _unchanged_file(source, snapshot):
                        continue
                    from core.convert import _retire_unchanged
                    _retire_unchanged(source, snapshot)
                    if not os.path.lexists(source):
                        removed.append(source)
                except OSError as e:
                    self.app.download_events.put(
                        ("log", task, f"Could not remove the partial file {source}: {e}")
                    )
        try:
            task.partial_paths = []
            task.partial_stamps = None
            task.merge_temps = set()
            task.pending_sources = []
            task.source_snapshots = {}
            task.created_paths = []
        except AttributeError:
            pass
        _forget_claims(task)
        for leftover in removed:
            self.app.download_events.put(("log", task, for_details(f"Removed partial file: {leftover}")))
        return removed

    def cancel_stopped(self, task: "VideoDownloadTask") -> None:
        """Cancel of a download no worker runs for (paused, or waiting after a
        resume): remove its partial files and close its history row, which a
        worker would otherwise do."""
        if getattr(task, "restored_claim", False) and not task.claimed_stems:
            for path in _retire_restored_parts(task):
                self.app.download_events.put(("log", task, for_details(f"Removed partial file: {path}")))
        self.remove_partial_files(task)
        self._finish_history(task, "cancelled", [])

    def _recover_saved_path(self, task: "VideoDownloadTask", parsed: str | None) -> str | None:
        """Find the file a finished download actually produced on disk.

        saved_path is parsed from yt-dlp stdout and can be wrong (a
        postprocessor rename, or a filename character that slips past the
        utf-8 fix). Returns None when nothing plausible is found or when
        several files fit equally well (see ``_find_recovered_path``).
        """
        return self._find_recovered_path(task, parsed)[0]

    def _find_recovered_path(
        self, task: "VideoDownloadTask", parsed: str | None
    ) -> tuple[str | None, bool]:
        """``(path, ambiguous)``: the media file this download produced.

        Candidates are media files in the target folder touched since the
        task started, minus what is never a download: hidden files, the
        ``.burn-*`` temp and the placeholder or result of a subtitled-video
        chain of this run burning in the same folder (recorded by
        ``core.burn_subs``, never matched by name), and empty files.
        One candidate wins; several are told apart by the expected title (the
        parsed name, else the task title), newest first. With several and no
        title match nothing is returned and ``ambiguous`` is True, so the
        caller fails clearly instead of transcribing someone else's file.
        yt-dlp's unmerged ``.f137`` / ``.temp`` part files are not candidates either.
        """
        folder = getattr(task, "folder", "") or (
            os.path.dirname(parsed) if parsed else ""
        )
        if not folder or not os.path.isdir(folder):
            return None, False
        media_exts = {
            ".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv",
            ".m4a", ".mp3", ".opus", ".aac", ".flac", ".wav", ".ogg",
        }
        started = float(getattr(task, "start_time", None) or 0.0)
        before = getattr(task, "_start_listing", frozenset())
        found: list[tuple[float, str]] = []
        try:
            names = os.listdir(folder)
        except OSError:
            return None, False
        for name in names:
            if os.path.splitext(name)[1].lower() not in media_exts:
                continue
            if name.startswith(".") or is_download_intermediate(name):
                continue
            full = os.path.join(folder, name)
            if download_guard.norm(full) in before:
                continue
            if _changed_download(task, full):
                continue
            if burn_subs.is_reserved(full) or burn_subs.is_own_output(full):
                continue
            try:
                if not os.path.isfile(full):
                    continue
                if os.path.getsize(full) == 0:
                    continue
                mtime = os.path.getmtime(full)
            except OSError:
                continue
            if mtime + 5.0 < started:  # untouched since the download began
                continue
            found.append((mtime, full))
        if not found:
            return None, bool(getattr(task, "completed_media", None))

        def split_number(stem: str) -> tuple[str, str]:
            numbered = re.fullmatch(r"(.+) \(([1-9][0-9]*)\)", stem)
            return (_name_key(numbered[1]), numbered[2]) if numbered else (_name_key(stem), "")

        announced, suffix = split_number(os.path.splitext(os.path.basename(parsed or ""))[0])
        number = getattr(task, "name_number", None)
        planned = str(number or suffix)
        title = str(getattr(task, "title", "") or "")
        trimmed = trim_title(title, title_byte_budget(folder, ""))
        title_key, title_suffix = split_number(trimmed)
        if number and title_suffix:
            # The collision number is appended after the title's own digits.
            title_key = _name_key(trimmed)
        wanted = {key for key in (announced, title_key) if key}
        planned = planned or title_suffix
        # Older tasks without either a plan or an announcement may still
        # have been saved under a numbered name.
        unknown_number = number is None and not announced and not planned
        # A time-range task's title carries the queue decoration
        # "…  -  trim 0:51 -> 1:25" while the file on disk is named
        # "<title> (clip 0.00.51-0.01.25).<ext>" (build_download_command),
        # so the decorated title's key can never equal the file's. Offer
        # the stem the plan actually built (the decoration is rebuilt from
        # the same stored bounds, so the strip is exact, never a guess).
        sections_arg = _download_sections_arg(
            getattr(task, "section_start", None), getattr(task, "section_end", None)
        )
        if sections_arg is not None:
            title = str(getattr(task, "title", "") or "")
            tail = f"  -  trim {_time_range_badge(getattr(task, 'section_start', None), getattr(task, 'section_end', None))}"
            if tail and title.endswith(tail):
                title = title[: -len(tail)]
            clip_key = name_key_of_title(title, folder, _section_name_suffix(sections_arg))
            if clip_key:
                wanted.add(clip_key)

        def _is_wanted(path: str) -> bool:
            key, candidate = split_number(os.path.splitext(os.path.basename(path))[0])
            return key in wanted and (unknown_number or candidate == planned)

        # A lone fresh file is taken only when it carries the expected name: another program
        # writing into the same folder during the download must not be taken as its output.
        # (Without any expected name, e.g. no title yet, the lone file is all there is.)
        if len(found) == 1 and not wanted:
            return found[0][1], False
        matching = [
            item for item in found
            if _is_wanted(item[1])
        ]
        if matching:
            return max(matching)[1], False
        return None, True

    def _download_result(
        self, task: "VideoDownloadTask", saved: str | None,
    ) -> tuple[str | None, bool]:
        """Use one identity check for the durable record and the queue handoff."""
        if saved:
            if _changed_download(task, saved):
                return None, True
            if os.path.isfile(saved):
                return saved, False
        if getattr(task, "caption_only", False):
            return None, False
        recovered, ambiguous = self._find_recovered_path(task, saved)
        if recovered and _changed_download(task, recovered):
            return None, True
        return recovered, ambiguous

    def _finish(self, task: "VideoDownloadTask", status: str, saved_path: str | None) -> None:
        app = self.app
        # Set when a "Make subtitled video" download turns out to have no picture.
        chain_error = ""
        chain_report = ""
        chain_settled = False
        speech_requested = False
        size_str = "?"
        # Stale-pause guard: a paused task that the user already resumed has
        # been re-dispatched (status running/waiting) and may even be the
        # current download again. The torn-down thread's late "paused" event
        # must not clobber that fresh run back to "paused".
        #
        # Cancel supersedes pause here (same precedence the error and
        # late-success branches use): the worker only posts "paused" while
        # the cancelled flag was still False, so if the flag is set by the
        # time the event drains, a cancel click in that gap is the newer
        # intent and landing "paused" would resurrect the cancelled row.
        if status == "paused":
            if getattr(task, "cancelled", False):
                status = "cancelled"
                # Stop-state history rows keep no output path (same as the
                # late-success guard below).
                saved_path = None
            elif getattr(task, "status", "") in ("running", "waiting"):
                return
        # Stale-cancel guard, same shape as the pause one above: a cancel
        # posts "done cancelled" from the worker, but that event can wait
        # in download_events for up to 300 ms. The queue's retry re-uses
        # the SAME task object (like resume does) and must clear the
        # cancelled flag to run again; if that re-dispatch happens before
        # the late event drains, processing it would flip the fresh row
        # back to "cancelled" and tear down the state the new run owns.
        # Key off the FLAG, not the status: every done-cancelled producer
        # in this file only posts after seeing task.cancelled True, while
        # whether cancel_click also sets the status synchronously is not
        # visible from here — status-only matching could swallow a
        # legitimate first cancel whose row still reads "running". After a
        # retry clears the flag, ANY state other than already-cancelled
        # means this event is stale: running/waiting (fresh run mid-flight),
        # or even transcribing/finished/paused/error if the re-run got far
        # enough before the late event drained. Flag still set (no retry
        # yet) or row already cancelled → finalise normally (idempotent).
        if (
            status == "cancelled"
            and not getattr(task, "cancelled", False)
            and getattr(task, "status", "") != "cancelled"
        ):
            return
        # Late-success guard: the worker checks cancelled/paused a moment
        # before posting done_full, so a stop click that lands after that
        # check (the event then waits in download_events for the next poll
        # tick, up to 300 ms) arrives here as a "finished" event while the
        # task is already stopped. Processing it would resurrect the row to
        # "finished"/"transcribing" and start auto-transcription for a
        # download the user stopped. Honour the stop state instead; the stop
        # path and a later resume own all further reporting. Drop the output
        # path too (the stop paths never carry one) -- the file stays on
        # disk and a resume re-detects it as already downloaded.
        if status == "finished":
            if getattr(task, "cancelled", False):
                status = "cancelled"
                saved_path = None
            elif getattr(task, "paused", False):
                status = "paused"
                saved_path = None
        task.status = status
        # Freeze the Elapsed column the moment the task is terminal,
        # regardless of which status it ended in (finished / error /
        # cancelled). Without this, app.fmt_time kept ticking.
        # Defensive getattr — the unit suite passes a SimpleNamespace
        # mock that doesn't carry end_time.
        if getattr(task, "end_time", None) is None:
            import time as _time
            try:
                task.end_time = _time.time()
            except AttributeError:
                pass
        if status == "finished":
            # Self-healing: saved_path is parsed from yt-dlp stdout, which can
            # mismatch the real file (a postprocessor rename, or an exotic
            # filename character that still slips past the utf-8 fix). If the
            # parsed path isn't on disk, fall back to the newest media file the
            # download just produced so the size readout AND auto-transcribe
            # still find it.
            recovered, ambiguous = self._download_result(task, saved_path)
            if not recovered or recovered != saved_path:
                if recovered:
                    if not saved_path or os.path.basename(recovered) != os.path.basename(saved_path):
                        app.log(for_details(f"(recovered downloaded file: {os.path.basename(recovered)})"))
                    saved_path = recovered
                else:
                    notice = (
                        _("The downloaded file could not be identified in the folder.")
                        if ambiguous else _("The download finished, but the output file could not be found.")
                    )
                    app.log(for_person(notice, problem=True))
                    chain_error = plain(notice)
                    if getattr(task, "make_subbed_video", False):
                        video_notice = _("No subtitled video was made.")
                        app.log(for_person(video_notice, problem=True))
                        chain_error += " " + plain(video_notice)
                    status = task.status = "error"
                    if not ambiguous:
                        _report_download_failure(app, task, "output_missing")
                    task.saved_path = None
                    saved_path = None
            if getattr(task, "_start_listing", None):
                task._start_listing = frozenset()
            if saved_path:
                task.progress = 100
                task.saved_path = saved_path
                # Friendly completion line — the user actually wants
                # to know "what file landed, where, how big". Ring
                # the bell so they notice even if they're in another
                # window or scrolling the console.
                try:
                    size = os.path.getsize(saved_path)
                    if size < 1024 * 1024:
                        size_str = f"{size / 1024:.1f} KB"
                    elif size < 1024 * 1024 * 1024:
                        size_str = f"{size / (1024 * 1024):.1f} MB"
                    else:
                        size_str = f"{size / (1024 * 1024 * 1024):.2f} GB"
                except OSError:
                    size_str = "?"
            # "Make subtitled video" always transcribes: its SRT is what the
            # burn stage needs (an SMTV article .txt has no timings).
            auto_transcribe = getattr(task, "auto_transcribe", None)
            if auto_transcribe is None:
                auto_transcribe = app.app_config.get("auto_transcribe_after_download")
            if (
                (auto_transcribe or getattr(task, "make_subbed_video", False))
                and saved_path
                and not getattr(task, "caption_only", False)
                and not chain_error
                and not (chain_error := self._subbed_without_video(task, saved_path))
            ):
                # A saved transfer is a fact even when the following speech
                # stage fails. Record the pending request in the same write,
                # before a synchronous callback can settle or lose it.
                speech_requested = not getattr(task, "make_subbed_video", False)
                if speech_requested:
                    self._finish_history(task, "finished", [saved_path], transcript_pending=True)
                try:
                    # Mark the hand-off before invoking a ready worker's callback:
                    # it can settle the row synchronously if the job is a duplicate.
                    task.status = "transcribing"
                    task.end_time = None
                    app.enqueue_transcription_from_download(
                        saved_path, task.detected_language, source_download=task
                    )
                    chain_settled = not speech_requested and task.status == "error"
                except Exception as e:  # noqa: BLE001
                    # The file is kept, but the row must not read as plain success while the
                    # transcription the person asked for never started.
                    chain_error = f"The download finished, but its transcription could not be started: {e}"
                    chain_report = chain_error
                    task.status = "error"
                    if speech_requested:
                        task.transcript_error = "error"
                        self._finish_history(task, "finished", [saved_path], error=chain_error,
                                             transcript_pending=True)
                    task.end_time = time.time() if getattr(task, "end_time", None) is None else task.end_time
        # A synchronous chain error already persisted its outcome and notified the user.
        # The history attempt comes first; a failed history write is logged by
        # _finish_history, but the file IS saved, so the success cues still follow.
        if not chain_settled and not speech_requested:
            paths = [saved_path] if saved_path else []
            if saved_path and getattr(task, "caption_only", False) and getattr(task, "transcript_paths", None):
                paths = task.transcript_paths
            self._finish_history(
                task, "error" if chain_error else status,
                paths, error=chain_error,
            )
        if not chain_settled and status == "finished" and saved_path:
            app.log(for_person(
                _("Downloaded: {name}", name=os.path.basename(saved_path)),
                detail=f"✓ Downloaded: {os.path.basename(saved_path)} "
                       f"({size_str}) → {os.path.dirname(saved_path) or '.'}"))
            if not speech_requested and getattr(app, "chime_on_complete_var", None) is not None:
                try:
                    if app.chime_on_complete_var.get():
                        app.bell()
                except Exception:  # noqa: BLE001
                    pass
            if task.status == "transcribing":
                app.log(for_details(f"-> Now transcribing: {os.path.basename(saved_path)}"))
            elif not speech_requested:
                desktop_alert.download_done(app, saved_path)
        if chain_report:
            app.log(chain_report)
        self._playlist_result(task)
        if app.download_current is task:
            app.download_current = None
        self.process_queue()

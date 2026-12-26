"""Centralized logging configuration.

The Tk app and the worker subprocess both call ``setup_logging`` once at
startup. The worker uses ``stream=sys.stderr`` so its JSON-on-stdout protocol
is never polluted.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import user_log_dir

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s — %(message)s"
LOG_FILENAME = "app.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3

UI_LOGGER_NAME = "whisper.ui"

# worker_log_filename() gives every worker process its own file, and
# core/voice_clone_worker.py names its own voiceclone-worker-<pid>.log;
# nothing else ever removes them, so the log dir would grow one file per
# worker (plus rotations) forever. _prune_worker_logs() keeps the newest
# few and drops the stale rest. The globs below must match exactly the
# two known producer names — a bare "*worker-*.log*" also catches
# unrelated user files that merely contain "worker-" (e.g. a dropped-in
# "reworker-output.log") and would delete them.
WORKER_LOG_KEEP = 10
WORKER_LOG_MAX_AGE_DAYS = 14
# Age alone lets a busy fortnight pile up (a worker log can reach 4 x 5 MB with
# its rotations), so the dead workers' logs are also capped by count and bytes,
# oldest first. The WORKER_LOG_KEEP newest and this process's own are exempt.
WORKER_LOG_MAX_FILES = 60
WORKER_LOG_MAX_BYTES = 200 * 1024 * 1024
_WORKER_LOG_GLOBS = ("worker-*.log*", "voiceclone-worker-*.log*")

_configured = False

# A signed download link (CDN policy / signature / key id) carries its secret
# in the query string, and some third-party libraries log the full URL. Every
# log handler formats through RedactingFormatter so none of it reaches a file.
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_REDACTED_TAIL = "?<redacted>"
_YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"})
_YOUTUBE_KEEP = ("v", "list")
_PLAIN_ID_RE = re.compile(r"[A-Za-z0-9_-]+\Z")


def _youtube_query(query: str) -> str:
    """The ``v`` / ``list`` parameters of a YouTube query (plain ids only)."""
    kept = []
    for part in query.split("&"):
        name, sep, value = part.partition("=")
        if sep and name in _YOUTUBE_KEEP and _PLAIN_ID_RE.match(value):
            kept.append(f"{name}={value}")
    return ("?" + "&".join(kept)) if kept else _REDACTED_TAIL


def _redact_url(token: str) -> str:
    """One URL (everything up to whitespace) cut to scheme://host/path.

    User info is stripped only from the authority (before the first ``/``,
    ``?`` or ``#``); everything from the first ``?`` or ``#`` on is dropped,
    whatever characters it holds. Idempotent.
    """
    scheme_end = token.index("//") + 2
    scheme, rest = token[:scheme_end], token[scheme_end:]
    cut = min((i for i in (rest.find(c) for c in "/?#") if i >= 0), default=len(rest))
    authority, remainder = rest[:cut], rest[cut:]
    authority = authority.rpartition("@")[2]
    q = min((i for i in (remainder.find(c) for c in "?#") if i >= 0), default=-1)
    if q < 0:
        return f"{scheme}{authority}{remainder}"
    path, tail = remainder[:q], remainder[q:]
    if tail == _REDACTED_TAIL:
        mark = _REDACTED_TAIL
    elif tail.startswith("?"):
        host = authority.lower().rpartition(":")[0] if authority.count(":") == 1 else authority.lower()
        query = tail[1:].split("#", 1)[0]
        mark = _youtube_query(query) if host in _YOUTUBE_HOSTS else _REDACTED_TAIL
    else:
        mark = ""  # a bare fragment
    return f"{scheme}{authority}{path}{mark}"


def redact_urls(text: str) -> str:
    """``text`` with every http(s) URL cut to scheme://host/path.

    User info, query string and fragment are dropped (a dropped query is
    shown as ``?<redacted>``; a YouTube link keeps its ``v`` and ``list``
    ids). A URL ends at the first whitespace, so nothing after a ``?``
    survives. Applying it twice gives the same text.
    """
    return _URL_RE.sub(lambda m: _redact_url(m.group(0)), text)


# Log messages carry text the app does not control (a video title, a file name
# with a newline, a value read back from hardware.json, an HTTP request line).
# Every character str.splitlines() treats as a line break (LF, CR, VT, FF, the
# FS/GS/RS separators, NEL, LS, PS) is shown as an escape in the MESSAGE, so
# such a value cannot start a second, forged log line. Only the message is
# covered: a traceback (exc_info / exc_text) and stack_info keep their own
# lines by design, and an exception's text inside a traceback is not escaped.
_LINE_BREAKS = {
    ord("\n"): "\\n", ord("\r"): "\\r", ord("\x0b"): "\\x0b",
    ord("\x0c"): "\\x0c", ord("\x1c"): "\\x1c", ord("\x1d"): "\\x1d",
    ord("\x1e"): "\\x1e", ord("\x85"): "\\x85",
    ord("\u2028"): "\\u2028", ord("\u2029"): "\\u2029",
}


class RedactingFormatter(logging.Formatter):
    """A Formatter whose whole output (message and traceback) is URL-redacted.

    The message is redacted first and then kept to one line (line breaks
    escaped), so text after a line break is not taken for part of a URL. The
    traceback and stack info are redacted but keep their own lines.
    """

    def format(self, record: logging.LogRecord) -> str:
        # A copy, so another handler of the same record sees the original.
        line = logging.makeLogRecord(record.__dict__)
        message = record.getMessage()
        # The details pane needs the native error. The log file must not
        # copy the recording name, the command line or the worker prefix.
        for warning in ("WARN: The voice could not be separated from the music", "Note: Demucs failed"):
            if warning in message:
                message = warning
                break
        line.msg = redact_urls(message).translate(_LINE_BREAKS)
        line.args = None
        line.exc_info = line.exc_text = line.stack_info = None
        text = super().format(line)
        tail = []
        # Not cached on the shared record: that would hand the unredacted
        # traceback to every other handler of the same record.
        exc_text = record.exc_text
        if not exc_text and record.exc_info:
            exc_text = self.formatException(record.exc_info)
        if exc_text:
            tail.append(exc_text)
        if record.stack_info:
            tail.append(self.formatStack(record.stack_info))
        if tail:
            text += "\n" + redact_urls("\n".join(tail))
        return text


def _prune_worker_logs(log_dir: Path) -> None:
    """Best-effort cleanup of stale per-process worker logs.

    Deletes files older than ``WORKER_LOG_MAX_AGE_DAYS``, and, oldest first,
    whatever lies beyond ``WORKER_LOG_MAX_FILES`` files or
    ``WORKER_LOG_MAX_BYTES`` in total. The ``WORKER_LOG_KEEP`` most recent
    worker-named files and this process's own logs are always kept, so a
    long-lived process's log is never unlinked out from under its open
    handler. ``app.log`` and unrelated files are never touched. Never raises: a
    file that is locked by another process is simply skipped.
    """
    try:
        found: dict[Path, tuple[float, int]] = {}
        for glob in _WORKER_LOG_GLOBS:
            for p in log_dir.glob(glob):
                if p.is_file() and p not in found:
                    st = p.stat()
                    found[p] = (st.st_mtime, st.st_size)
        candidates = sorted(found, key=lambda p: found[p][0], reverse=True)
    except OSError:
        return
    cutoff = time.time() - WORKER_LOG_MAX_AGE_DAYS * 24 * 60 * 60
    from core.process_exit import pid_alive

    named = re.compile(r"(?:voiceclone-)?worker-(\d+)\.log(?:\.\d+)?")
    own_pid = os.getpid()
    total = sum(found[p][1] for p in candidates[:WORKER_LOG_KEEP])
    for index, path in enumerate(candidates[WORKER_LOG_KEEP:], start=WORKER_LOG_KEEP):
        mtime, size = found[path]
        total += size
        m = named.fullmatch(path.name)
        # A live worker's log (ours included) is never removed: POSIX lets
        # an open file be unlinked, and the worker would log into the void.
        if m and (int(m.group(1)) == own_pid or pid_alive(int(m.group(1)))):
            continue
        too_many = index >= WORKER_LOG_MAX_FILES or total > WORKER_LOG_MAX_BYTES
        try:
            if mtime < cutoff or too_many:
                path.unlink()
        except OSError:
            continue


def _quiet_third_parties():
    for name in ("urllib3", "requests", "huggingface_hub", "filelock"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _file_handler() -> logging.handlers.RotatingFileHandler | None:
    for handler in logging.getLogger().handlers:
        if (isinstance(handler, logging.handlers.RotatingFileHandler)
                and isinstance(handler.formatter, RedactingFormatter)):
            return handler
    return None


def active_log_file() -> Path | None:
    """The file actually opened by setup_logging, if any."""
    handler = _file_handler()
    if handler is not None and handler.stream is not None and not handler.stream.closed:
        return Path(handler.baseFilename)
    return None


def setup_logging(level: str = "INFO", stream=None, filename: str | None = None) -> Path | None:
    """Configure the root logger. Idempotent; safe to call more than once.

    ``filename`` overrides the default ``app.log`` so a second process can
    own its OWN log file. A ``RotatingFileHandler`` rolls over by renaming
    the active file (app.log -> app.log.1); on Windows you cannot rename a
    file another process still holds open, so when the GUI process and any
    worker subprocess share one app.log the rollover raises
    ``PermissionError`` (WinError 32), logging swallows it, the rotation
    silently fails and the file grows past the 5 MB x 3 cap. The worker
    therefore passes a per-process name (``worker-<pid>.log``) so each
    process rotates its own file independently.

    Also calls :func:`_prune_worker_logs` so the per-process files don't
    accumulate forever.
    """
    global _configured

    root = logging.getLogger()
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    root.setLevel(numeric)

    formatter = RedactingFormatter(LOG_FORMAT)
    if _configured:
        current = active_log_file()
        if current is not None:
            return current
        # A failed rollover can leave a handler attached that will reopen
        # the file on the next write. Retire it before adding a replacement.
        previous = _file_handler()
        if previous is not None:
            root.removeHandler(previous)
            previous.close()
    else:
        # pythonw has no stderr. A null handler also prevents lastResort
        # from writing an unredacted message when file logging is unavailable.
        target = sys.stderr if stream is None else stream
        console = logging.StreamHandler(target) if target is not None else logging.NullHandler()
        console.setLevel(logging.WARNING)
        console.setFormatter(formatter)
        root.addHandler(console)
        _quiet_third_parties()
        _configured = True

    try:
        log_dir = user_log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        _prune_worker_logs(log_dir)
        log_file = log_dir / (filename or LOG_FILENAME)
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
    except OSError as error:
        logging.getLogger(__name__).warning("File logging unavailable: %s", error)
        return None
    file_handler.setLevel(numeric)
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    return log_file


def worker_log_filename(pid: int | None = None) -> str:
    """Per-process worker log name so each worker rotates its own file
    instead of fighting the GUI process over a single shared app.log
    (see ``setup_logging`` for the Windows-rename rationale)."""
    import os

    return f"worker-{pid if pid is not None else os.getpid()}.log"


def get_ui_logger() -> logging.Logger:
    """The user-facing log channel. Used by the Tk console widget feed."""
    return logging.getLogger(UI_LOGGER_NAME)


def _check_opener(proc: "subprocess.Popen[bytes]", cmd: list[str], folder: str) -> None:
    from core.opener import finish_opener

    try:
        finish_opener(proc, cmd, folder)
    except OSError:
        logging.getLogger(__name__).warning("Failed to open log folder %s", folder, exc_info=True)


def open_log_folder() -> Path | None:
    """Open the platformdirs log directory in the OS file manager."""
    import os

    from core.opener import start_opener

    folder = None
    try:
        folder = user_log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", str(folder)], stdin=subprocess.DEVNULL, check=False)
        else:
            # xdg-open runs the file manager in the foreground on some desktops:
            # this is the window's thread, so wait for the result on another.
            cmd = ["xdg-open", str(folder)]
            threading.Thread(
                target=_check_opener, args=(start_opener(cmd), cmd, str(folder)),
                name="open-log-folder", daemon=True,
            ).start()
    except OSError:
        logging.getLogger(__name__).warning("Failed to open log folder %s", folder, exc_info=True)
        return None
    return folder

"""Bounded, single-worker transcription job manager for the LAN server.

This module is intentionally Tk-free and imports nothing from ``app/``.
It owns a small in-memory job table and a SINGLE background worker thread
that processes queued jobs one at a time. Sequential processing is a
deliberate design choice, not a limitation:

  * ``core.transcriber`` keeps the ~3 GB Whisper model in a module-global
    (``MODEL`` / ``PIPELINE``). Loading it once and reusing it keeps the
    model HOT across jobs.
  * Running ``transcribe()`` concurrently against that shared global is
    unsafe; one worker thread naturally bounds concurrency to 1.

Each job's media is written into a per-job temp dir under
``user_cache_dir()/server_jobs/<uuid>/``. ``core.transcriber.transcribe``
writes its outputs NEXT TO the input file (the beside-input contract), so
the outputs land in that same per-job dir with no path-traversal risk.

A job is one of:

  * an UPLOAD — raw media bytes the handler streamed into the per-job dir,
  * a URL — an http(s) link downloaded with yt-dlp into the per-job dir
    first, then transcribed.

The transcribe driver is injected (``transcribe_fn``) so tests can run the
whole state machine against a fake that just writes dummy output files —
never the real model.
"""
from __future__ import annotations

import inspect
import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
import weakref
from contextlib import contextmanager
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator, Protocol

from core import __version__, distribution, offline
from core._checkpoint import _strict_sync, retire_archived_partial
from core.keep_awake import keep_awake, set_job_paused
from core.media_audio import stream_digest
from core.paths import input_stamp, same_input
from core.config import (
    PROJECT_FILE_NAME,
    user_cache_dir,
    user_data_dir,
    webhook_secret_valid,
)
from core.verified_download import rename_with_retry, replace_with_retry
from core.writers.base import replace_lone_surrogates
from core.server import dlproxy
from core.server.netguard import (
    GuardedHTTPHandler,
    GuardedHTTPSHandler,
    address_blocked,
)

logger = logging.getLogger(__name__)


_JSON_TRANSCRIPT_HEADER = re.compile(
    rb'\s*\[\s*(?:\]|\{\s*"start"\s*:\s*[0-9.eE+-]+\s*,'
    rb'\s*"end"\s*:\s*[0-9.eE+-]+\s*,\s*"text"\s*:)'
)


def _is_transcript_with_chapter_suffix(path: str) -> bool:
    # A media stem or template can end in ".chapters". The transcript writer
    # emits its fixed keys before the text, so long cues need no full JSON read.
    with open(path, "rb") as stream:
        return _JSON_TRANSCRIPT_HEADER.match(stream.read(256)) is not None


def is_staged_history_row(row: dict[str, Any]) -> bool:
    """Server staging is temporary and cannot be resumed as a desktop input."""
    options = row.get("run_options")
    if isinstance(options, dict) and options.get("server_job_kind"):
        return True
    # Older releases did not persist the job kind or clip bounds.
    folder = Path(row.get("file_path") or "").parent
    return bool(_JOB_DIR_NAME_RE.fullmatch(folder.name)
                and (folder.parent.name == "server_jobs" or (folder / _JOB_DIR_MARKER).is_file()))


def _reported_file(path: str) -> bool:
    """Let archiving retry an engine-reported file on an inconclusive stat."""
    try:
        try:
            info = os.stat(path)
        except FileNotFoundError:
            # A newly published file may not be visible on the first lookup.
            info = os.stat(path)
        return stat.S_ISREG(info.st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        # isfile would silently drop a locked result. A failed archive copy
        # instead records its path for recovery and warns the client.
        return True


def _same_output_contents(source: str, destination: str) -> bool:
    if os.path.getsize(source) != os.path.getsize(destination):
        return False
    with open(source, "rb") as original, open(destination, "rb") as kept:
        return (hashlib.file_digest(original, "sha256").digest()
                == hashlib.file_digest(kept, "sha256").digest())


def _relative_output_path(directory: str, path: str, *, resolve_links: bool = True) -> str | None:
    """A confined non-root path; lexical-only mode records aliases for retention."""
    try:
        root = os.path.normcase(os.path.abspath(directory))
        target = os.path.normcase(os.path.abspath(path))
        if target == root or os.path.commonpath([root, target]) != root:
            return None
        if resolve_links:
            real_root = os.path.normcase(os.path.realpath(root))
            real_target = os.path.normcase(os.path.realpath(target))
            if os.path.commonpath([real_root, real_target]) != real_root:
                return None
        # Preserve the actual spelling in the receipt; only comparisons fold case.
        return os.path.relpath(os.path.abspath(path), os.path.abspath(directory)).replace(os.sep, "/")
    except (OSError, ValueError):
        return None


def _every_file_passes(directory: str, accepts: Callable[[str], bool]) -> bool:
    """True when ``accepts`` takes every file under ``directory``.

    Any link or reparse point, any entry that is neither a folder nor a regular
    file, and any read error make it False: the caller is proving a folder holds
    nothing it did not account for, so doubt means "no".
    """
    pending = [directory]
    try:
        root = os.lstat(directory)
        if (os.path.islink(directory) or getattr(root, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            return False
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    attributes = entry.stat(follow_symlinks=False)
                    if (entry.is_symlink() or getattr(attributes, "st_file_attributes", 0)
                            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                        return False
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif not entry.is_file(follow_symlinks=False) or not accepts(entry.path):
                        return False
    except OSError:
        return False
    return True


def _pick_output(outputs: list[tuple[str, str]], fmt: str) -> str | None:
    """The path of the ``fmt`` entry of a job's outputs, or None.

    Matches first on the stored format KEY (e.g. ``smtv_docx``), then falls
    back to the on-disk EXTENSION so a plain ``?fmt=docx`` also finds an output
    stored under a registry key like ``smtv_docx``. A failed job's partial
    subtitles are only offered under their own key, never as the complete
    ``srt``.
    """
    want = fmt.lower()
    for f, p in outputs:
        if f.lower() == want:
            return p
    for f, p in outputs:
        if f == PARTIAL_OUTPUT_KEY:
            continue
        if os.path.splitext(p)[1].lstrip(".").lower() == want:
            return p
    return None


@contextmanager
def history_output_lock(work: Path, *, editing: bool = False) -> Iterator[None]:
    """Serialize viewer saves and moves of a working file named in History.

    Keep a bounded set of locks outside the tree removed by cleanup. An
    existing lock name still counts while removal is deleting the receipt.
    """
    from core.verified_download import DownloadError, exclusive_lock

    lock = work.with_name(f".wts-edit-{work.name[:2].lower()}.lock")
    if not (os.path.lexists(work / _KEEP_FILE) or os.path.lexists(work / _JOB_DIR_MARKER)
            or os.path.lexists(lock)):
        yield
        return
    try:
        with exclusive_lock(lock, "The server is moving this result. Reopen it from History.", strict=True):
            if editing and not os.path.lexists(work / _KEEP_FILE):
                raise OSError("This result has moved. Reopen it from History.")
            yield
    except DownloadError as exc:
        raise OSError(str(exc)) from exc


class _OutputChanged(OSError):
    """The bytes about to be published differ from the writer's receipt."""


def _copy_output_atomic(source: str, destination: str, *, exclusive: bool = False,
                        expected: bytes | None = None) -> None:
    fd, staging = tempfile.mkstemp(prefix=".server-output-", suffix=".tmp",
                                   dir=os.path.dirname(destination))
    try:
        with os.fdopen(fd, "r+b") as kept:
            shutil.copy2(source, staging)
            _strict_sync(kept)
            if expected is not None:
                kept.seek(0)
                if hashlib.file_digest(kept, "sha256").digest() != expected:
                    raise _OutputChanged("The copied result changed after transcription.")
            if exclusive and os.name != "nt":
                # Reuse the local export path's exclusive, synced copy on
                # volumes without hard links. It also cleans a failed copy.
                from core.server.mcp_files import _publish_posix

                directory = os.open(os.path.dirname(destination), os.O_RDONLY)
                try:
                    _publish_posix(kept, os.path.basename(staging), os.path.basename(destination), directory)
                finally:
                    os.close(directory)
        if exclusive and os.name != "nt":
            os.unlink(staging)
        elif exclusive:
            rename_with_retry(Path(staging), Path(destination))
        else:
            replace_with_retry(Path(staging), Path(destination))
        staging = None
    finally:
        if staging is not None:
            try:
                os.chmod(staging, 0o600)  # copy2 may have copied a read-only flag
                os.unlink(staging)
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception("server: could not remove staged output")


def read_output(job: Job, paths: list[str], *, refresh: Callable[[], list[str]]) -> tuple[str, bytes]:
    """Read a held job's live output, then its current archive after any read failure.

    Eviction can move the original away from an editable History path
    between lookup and open. Refresh only when falling back.
    """
    failure: OSError | None = None
    for index in range(2):
        current = paths if index == 0 else refresh()
        if len(current) <= index:
            break
        path = current[index]
        try:
            if not os.path.isfile(path):
                os.stat(path)  # Surface a permission error hidden by isfile.
                continue
            with open(path, "rb") as stream:
                data = stream.read()
            # Both candidates represent the same producer receipt. This also
            # protects the live file when recording History was disabled.
            shared = getattr(job, "shared_history", {})
            expected = getattr(job, "output_digests", {}).get(current[0], shared.get(path))
            if (expected is not None or path in shared) and hashlib.sha256(data).digest() != expected:
                logger.warning("server: a result changed after transcription")
                continue
            return path, data
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("server: cannot read result %s: %s", os.path.basename(path), exc)
            failure = exc
    if failure is not None:
        raise failure
    raise FileNotFoundError("Result file not found")


# --- public types ------------------------------------------------------------

# Status values a job moves through. Terminal states are "finished",
# "error", and "cancelled".
STATUS_QUEUED = "queued"
STATUS_DOWNLOADING = "downloading"
STATUS_RUNNING = "running"
STATUS_FINISHED = "finished"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"

_TERMINAL = frozenset({STATUS_FINISHED, STATUS_ERROR, STATUS_CANCELLED})


class TranscribeFn(Protocol):
    """The transcribe callable the manager drives.

    Mirrors ``core.transcriber.transcribe`` (task, progress_cb, log_cb,
    language_cb) so the real engine can be passed straight through, while
    tests inject a fake that writes dummy outputs.
    """

    def __call__(
        self,
        task: Any,
        progress_cb: Callable[[int], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
        language_cb: Callable[[str, float], None] | None = None,
    ) -> None: ...


# A callable that downloads an http(s) URL into ``dest_dir`` and returns the
# saved media path. Injected so tests don't hit the network.
DownloadFn = Callable[..., str]


class DownloadCancelled(Exception):
    """A URL download was stopped because its job was cancelled."""


@dataclass(frozen=True)
class DownloadLimits:
    """What a download function must honour while it runs.

    Passed as a third argument to download functions that accept one (a
    two-argument ``fn(url, dest_dir)`` still works and gets no limits).
    ``cancelled`` is polled; ``max_bytes`` / ``timeout_s`` of 0 mean no limit.
    ``warn`` tells the client about a usable but imperfect download.
    """

    cancelled: Callable[[], bool]
    max_bytes: int = 0
    timeout_s: float = 0.0
    warn: Callable[[str], None] | None = None


def _accepts_limits(fn: Callable[..., Any]) -> bool:
    """True if ``fn`` can take a third positional ``limits`` argument."""
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return True
    return any(p.name == "limits" and p.kind is not p.KEYWORD_ONLY
               for p in params)


# Default bounds for one URL download: a server must not fill the disk or be
# held by a stalled transfer for ever.
_DEFAULT_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024 * 1024
_DEFAULT_DOWNLOAD_TIMEOUT_S = 2 * 60 * 60.0

# Local media from a folder the owner granted is copied into the job folder.
# It is not a network transfer, so the download cap above does not apply; the
# free space of the job folder's drive is the limit. The headroom is kept for
# the engine's temporary audio and the result files.
_MIB = 1024 * 1024
_LOCAL_STAGING_HEADROOM_BYTES = 256 * _MIB


def require_staging_space(directory: str, size: int) -> None:
    """Refuse (``ValueError``, no path in the text) when ``size`` bytes plus
    working room do not fit on the drive that holds ``directory``."""
    free = shutil.disk_usage(directory).free
    needed = size + _LOCAL_STAGING_HEADROOM_BYTES
    if free >= needed:
        return
    raise ValueError(
        "not enough free disk space to stage this file: the copy needs about "
        f"{-(-needed // _MIB)} MiB (the file is {-(-size // _MIB)} MiB, plus "
        f"working room) but the drive that holds the server's job folder has "
        f"{free // _MIB} MiB free. Free some space, or convert the file to a "
        "smaller format such as FLAC or MP3, then try again.")


def _same_recording(before: os.stat_result, sample: str, current: BinaryIO) -> bool:
    now = os.fstat(current.fileno())
    # This digest has three places of a large file: too few to clear a changed write time.
    return before.st_mtime_ns == now.st_mtime_ns and same_input(
        input_stamp(before), input_stamp(now), sample, lambda: stream_digest(current))


def copy_local_media(src: BinaryIO, dest: BinaryIO, size: int) -> None:
    """Copy ``src`` to ``dest``: exactly ``size`` bytes (its length when it was
    opened), never more than ``size + 1`` read. A source that holds more or
    less by now is still being written or was cut: refuse, instead of staging
    half a recording or filling the disk."""
    copied = 0
    while copied <= size:
        chunk = src.read(min(_MIB, size + 1 - copied))
        if not chunk:
            break
        dest.write(chunk)
        copied += len(chunk)
    if copied != size:
        raise ValueError("local media changed while it was being copied; wait "
                         "until it is complete and try again")


# A job directory left by an earlier run (the job table is in memory only)
# is deleted at start-up once it is this old.
_STALE_JOB_DIR_AGE_S = 6 * 60 * 60.0
_JOB_DIR_NAME_RE = re.compile(r"^[0-9a-f]{32}$")
# Written into every job folder this version creates. Folders without it come
# from an older version, whose history rows may still point at their outputs,
# so the purge touches them only when every file in them is a byte-identical
# copy already in outputs_root (see ``_holds_only_archived_copies``). A delete
# that cannot finish writes the marker back (``_discard_dir``). The file names
# its owner (a JSON object with the server's process id, that process's start
# time and an instance id) so one server never purges a folder another server
# still uses.
_JOB_DIR_MARKER = ".wts-job"
# A marker with no readable owner (written by an older build) is purged only
# after this much longer idle time.
_LEGACY_JOB_DIR_AGE_S = 7 * 24 * 60 * 60.0
# Two start times this close (seconds) are the same process. Generous on
# purpose: on Linux a process start time is derived from the boot time,
# which moves when the system clock is stepped; a reused process id still
# differs by far more (the owner lived for hours, the folder is hours old).
_START_TIME_TOLERANCE_S = 60.0

# Written into a job folder whose outputs could not all be copied to
# outputs_root (disk full): a JSON list of the file names still to save. A
# folder holding it is deleted only after those files have a copy.
_KEEP_FILE = ".wts-keep"
# Removing the media of a finished job is retried this often (an engine or
# ffmpeg child may still hold the file open for a moment on Windows).
_KEEP_LIST_MAX_BYTES = 1024 * 1024
_MEDIA_REMOVE_ATTEMPTS = 4
_MEDIA_REMOVE_DELAY_S = 0.25
_UNSAVED_WARNING = (
    "The results could not be copied to the server's output folder (is the "
    "disk full?). Download them now; the server keeps this job's folder "
    "until they are copied.")

# Bounds of Job.warnings: a client reads them on every poll.
MAX_JOB_WARNINGS = 8
MAX_JOB_WARNING_CHARS = 1000

# What a cloud engine that died part-way leaves beside the media
# (core.transcriber._save_partial_subtitles): paid text, never deleted.
_PARTIAL_SUFFIX = ".partial.srt"
_PARTIAL_NAME = re.compile(r"(.+)\.partial(?: \([1-9][0-9]*\))?\.srt", re.IGNORECASE)
# The output key under which a failed job offers that file for download.
PARTIAL_OUTPUT_KEY = "partial_srt"


def _verify_output(path: str, expected: bytes) -> None:
    for attempt in range(3):
        try:
            with open(path, "rb") as stream:
                if hashlib.file_digest(stream, "sha256").digest() != expected:
                    raise _OutputChanged("The published result changed after transcription.")
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.05)


def _verified_location(original: str, path: str, expected: bytes) -> str:
    """A scanner can lock just the new archive. Verify the original before fallback."""
    try:
        _verify_output(path, expected)
        return path
    except PermissionError:
        if path == original:
            raise
        _verify_output(original, expected)
        return original


# Every JobManager by instance id, so a marker can be matched to a manager
# that is still running in THIS process. Weak: a dropped manager is gone.
_MANAGERS: "weakref.WeakValueDictionary[str, JobManager]" = (
    weakref.WeakValueDictionary())

# A callable that delivers one outgoing webhook payload. Injected so tests
# can capture deliveries without a network round-trip; the default is
# :func:`post_webhook`, which applies the SSRF gate.
WebhookFn = Callable[[str, dict[str, Any]], None]


@dataclass
class Job:
    """One transcription request and its live state."""

    job_id: str
    kind: str  # "upload" | "url"
    formats: list[str]
    language: str = ""
    # Second language of mixed-language audio ("" = one language); validated
    # by the handler, used only together with ``language``.
    language2: str = ""
    # Hugging Face id of the language model this job runs on (ADR 0016; "" = the server's
    # engine), chosen at submission; language_model_name is its display name.
    language_model: str = ""
    language_model_name: str = ""
    # Source description for history / logging (filename or URL).
    source: str = ""
    status: str = STATUS_QUEUED
    progress: int = 0
    error: str = ""
    # Language the engine detected (falls back to the requested language).
    # Surfaced in the OpenAI-compatible verbose_json response and in the
    # outgoing webhook payload.
    detected_language: str = ""
    # The media file to transcribe (set once an upload lands or a URL is
    # downloaded). Outputs are written beside it.
    media_path: str = ""
    # Per-job working directory; deleted on cleanup.
    work_dir: str = ""
    # Written output files, as (fmt, absolute_path) pairs.
    outputs: list[tuple[str, str]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    # Cooperative-cancel flag; the transcribe task object mirrors this.
    cancelled: bool = False
    # Cooperative-pause flag; the transcribe task object mirrors this so the
    # engine's ``while task.paused`` loop stalls the segment loop. The web
    # gets the same per-task pause/resume the desktop Queue has.
    paused: bool = False
    # Optional clip window (seconds) applied to the task; map onto the
    # _ServerTask.clip_start / clip_end attributes the engine already reads.
    clip_start: float | None = None
    clip_end: float | None = None
    # Validated per-job advanced options (vad/diarization/etc.). Also written
    # to work_dir/.whisperproject.json for file-based consumers.
    options: dict[str, Any] = field(default_factory=dict)
    # Set once the job is ending (outputs being saved): a cancel is refused.
    settling: bool = False
    # A visible problem that does not fail the job (outputs not archived).
    warning: str = ""
    # Notes for the client that do not fail the job, in the order they arose (for example "running
    # on the CPU because the GPU could not be used"). Added while the job runs; see add_warning().
    warnings: list[str] = field(default_factory=list)
    # Local MCP inputs are staged; exports go beside the original under this grant.
    local_source: str = ""
    local_root: str = ""
    local_recording: os.stat_result | None = None
    local_sample: str = ""
    no_speech: bool = False
    # A published copy can be edited independently of the running server.
    archived_outputs: dict[str, str] = field(default_factory=dict)
    shared_history: dict[str, bytes | None] = field(default_factory=dict)
    output_digests: dict[str, bytes] = field(default_factory=dict)
    # A failed local export changes the job status after transcription succeeded.
    export_failed_after_completion: bool = False
    # Working files whose History row was committed entirely outside the job.
    archived_history_sources: frozenset[str] = frozenset()
    chapter_path: str = ""
    # Keep producer-reported paths even if they cannot be offered for download.
    unconfirmed_outputs: list[str] = field(default_factory=list)
    partial_unsaved: bool = False
    partial_checkpoint: tuple[str, str, bytes] | None = None

    def needs_recovery(self) -> bool:
        """A writer receipt failed. Preserve the input and all working files."""
        return self.partial_unsaved or any(path in self.output_digests for path in self.unconfirmed_outputs)

    def retained_paths(self) -> list[str]:
        """Archive the companion last, outside the public transcript list."""
        paths = [path for _, path in self.outputs]
        if self.chapter_path:
            paths.append(self.chapter_path)
        return paths

    def add_warning(self, text: str) -> None:
        """Add one note for the client; blank and repeated notes are ignored.

        Called from the job thread while handler threads read ``public_dict()``: the list is
        replaced, never mutated in place, so a reader sees the old or the new list whole.
        """
        text = " ".join(str(text or "").split())
        if len(text) > MAX_JOB_WARNING_CHARS:
            text = text[:MAX_JOB_WARNING_CHARS - 3].rstrip() + "..."
        # Compare the stored form: a long note repeated on every tick is still one note.
        if not text or text in self.warnings or len(self.warnings) >= MAX_JOB_WARNINGS:
            return
        self.warnings = [*self.warnings, text]

    def set_warning(self, text: str) -> None:
        """Keep earlier diagnostics when another warning takes priority."""
        if self.warning and self.warning != text:
            self.add_warning(self.warning)
        self.warning = text

    def public_warnings(self) -> list[str]:
        """The client-safe copy of :attr:`warnings`: at most ``MAX_JOB_WARNINGS``, no host paths.

        One reader for every surface that shows them (``GET /api/jobs/<id>``, the MCP ``job_status``
        tool and the completion webhook), so none of them can drift from the others.
        """
        notes = self.warnings  # one read: add_warning() swaps the list
        return [redact_paths(note) for note in notes]

    def public_dict(self) -> dict[str, Any]:
        """The JSON shape returned by ``GET /api/jobs/<id>``."""
        data: dict[str, Any] = {
            "job_id": self.job_id,
            "status": self.status,
            "progress": self.progress,
            "error": self.error,
            "paused": self.paused,
            "outputs": [{"fmt": fmt, "name": os.path.basename(p)}
                        for fmt, p in self.outputs],
        }
        if self.warning:
            # Some warnings carry an engine's OSError text (a language model that
            # did not load): clients see file names, never the host's folders.
            data["warning"] = redact_paths(self.warning)
        notes = self.public_warnings()
        if notes:
            data["warnings"] = notes
        if self.language_model_name:
            data["language_model"] = self.language_model_name
        if self.status == STATUS_FINISHED and self.no_speech:
            data["no_speech"] = True
        return data

    def list_dict(self) -> dict[str, Any]:
        """The compact JSON shape returned by ``GET /api/jobs`` (list)."""
        return {
            "job_id": self.job_id,
            "status": self.status,
            "progress": self.progress,
            "paused": self.paused,
            "source": self.public_source(),
            "formats": list(self.formats),
            "created_at": self.created_at,
        }

    def public_source(self) -> str:
        """The source as shown to clients: a URL job loses its query and
        user info (they often hold a token); an upload shows its file name."""
        return strip_url_secrets(self.source) if self.kind == "url" else self.source


class _ServerTask:
    """The task object passed to ``transcribe_fn`` for EVERY server job.

    Despite the lean shape, this is NOT a cancel-only helper: it is the one
    task duck-type the engine sees for all LAN/web jobs. It MUST mirror every
    attribute ``core.transcriber.transcribe`` (and ``resume_transcription``)
    reads off a task, or the engine raises ``AttributeError`` mid-run and the
    job dies with no output. Currently read by the engine:

      * ``file_path``, ``language``, ``output_formats`` (inputs)
      * ``languages``: the mixed-language pair, or None (input)
      * ``language_model``: the language model id for this job, or "" (read by
        ``core.server._real_transcribe``, not by the engine); ``route_warning`` is set
        back when that model could not load
      * ``output_paths``, ``detected_language``, ``language_probability``
        (written back by the engine)
      * ``resume``, ``clip_start``, ``clip_end``, ``history_id`` (inputs)
      * ``checkpoint_failures`` (the periodic checkpoint writer's counter)
      * the cooperative ``cancelled`` flag AND the ``paused`` flag, both read
        bare inside the segment loop (``while task.paused and not
        task.cancelled``). Both are bridged to the owning ``Job`` so the
        web's pause/resume/cancel routes flip the live task: setting
        ``job.paused`` stalls the engine's segment loop, ``job.cancelled``
        ends it. They must EXIST or the loop raises.

    Using a plain object keeps this module free of any ``app/`` task import
    while still satisfying the engine's duck-typed access. Keep this in sync
    with the attributes ``core.transcriber.transcribe`` reads.
    """

    def __init__(self, job: Job) -> None:
        from pathlib import Path

        from core.config import _validate_overrides

        self.file_path: str = job.media_path
        self.run_id: str = uuid.uuid4().hex[:16]
        # Snapshot and apply the same validated options, even on a full disk
        # or if the job's settings file is briefly unreadable.
        options = getattr(job, "options", None)
        self.server_overrides = (
            _validate_overrides(options, Path(self.file_path).parent / PROJECT_FILE_NAME)
            if options else None
        )
        self.language: str | None = job.language or None
        self.languages: tuple[str, str] | None = (
            (job.language, job.language2)
            if job.language and getattr(job, "language2", "") else None)
        self.language_model: str = getattr(job, "language_model", "")
        self.route_warning: str = ""
        self.speaker_labels_failed = False
        self.speaker_labels_missing = False
        self.output_formats: list[str] | None = list(job.formats) or None
        self.output_paths: list[str] | None = None
        # An upload cannot use a desktop resume checkpoint after cleanup.
        self.is_server = True
        self._finished_copy = ""
        self.raw_receipts: dict[str, bytes] = {}
        self.checkpoint_digests: dict[str, bytes] = {}
        # Set by the engine when the run found no speech. The API answers
        # with the empty transcript, just as desktop outputs contain no cues.
        self.no_speech: bool = False
        self.detected_language: str = ""
        self.language_probability: float = 0.0
        self.resume: bool = False
        # Clip window is set from the job (validated on submit); the engine
        # reads clip_start/clip_end off the task via getattr.
        self.clip_start: float | None = job.clip_start
        self.clip_end: float | None = job.clip_end
        self.history_id: int = 0
        # Read and updated by the engine's periodic checkpoint writer.
        self.checkpoint_failures: int = 0
        self._job = job

    def add_warning(self, text: str) -> None:
        """Tell the client something about this run without failing it (see ``Job.warnings``)."""
        self._job.add_warning(text)

    @property
    def cancelled(self) -> bool:
        return self._job.cancelled

    @cancelled.setter
    def cancelled(self, value: bool) -> None:
        self._job.cancelled = bool(value)

    @property
    def paused(self) -> bool:
        return self._job.paused

    @paused.setter
    def paused(self, value: bool) -> None:
        self._job.paused = bool(value)


class JobManager:
    """Bounded queue + single worker thread driving transcriptions.

    Thread-safe. The handler thread(s) call :meth:`submit_upload` /
    :meth:`submit_url` / :meth:`get` / :meth:`cancel`; one private worker
    thread runs :meth:`_drain`.
    """

    def __init__(
        self,
        transcribe_fn: TranscribeFn,
        *,
        download_fn: DownloadFn | None = None,
        max_jobs: int = 100,
        max_queued: int = 50,
        record_history: bool = True,
        jobs_root: str | None = None,
        webhook_url: str = "",
        webhook_sender: WebhookFn | None = None,
        webhook_secret: str = "",
        webhook_header: str = "",
        outputs_root: str | None = None,
        max_download_bytes: int = _DEFAULT_MAX_DOWNLOAD_BYTES,
        download_timeout_s: float = _DEFAULT_DOWNLOAD_TIMEOUT_S,
    ) -> None:
        self._transcribe = transcribe_fn
        self._download = download_fn
        self._max_download_bytes = max_download_bytes
        self._download_timeout_s = download_timeout_s
        self._max_jobs = max_jobs
        self._max_queued = max_queued
        self._record_history = record_history
        # Outgoing completion webhook (empty = disabled). ``webhook_sender``
        # is a test seam; the default ``post_webhook`` applies the SSRF gate.
        self._webhook_url = (webhook_url or "").strip()
        # Optional shared secret sent as a header on every webhook POST. It
        # is kept only inside the default sender below: never logged, never
        # echoed.
        # Used verbatim, never trimmed: trimming "\r\n" to "" would turn a
        # bad secret into an unauthenticated delivery. An invalid secret makes
        # post_webhook refuse every delivery instead.
        secret = webhook_secret or ""
        header = webhook_header or DEFAULT_WEBHOOK_HEADER
        if webhook_sender is not None:
            self._webhook_sender = webhook_sender
        elif secret:
            def _send_with_secret(url: str, payload: dict[str, Any]) -> None:
                post_webhook(url, payload, secret=secret, header_name=header)

            self._webhook_sender = _send_with_secret
        else:
            self._webhook_sender = post_webhook
        self._jobs_root = (
            jobs_root if jobs_root is not None
            else str(user_cache_dir() / "server_jobs")
        )
        # Finished outputs are copied here for the history row: the job
        # directory above is temporary (cap eviction, start-up purge).
        if outputs_root is not None:
            self._outputs_root = outputs_root
        elif jobs_root is not None:
            self._outputs_root = os.path.join(
                os.path.dirname(os.path.abspath(jobs_root)), "server_outputs")
        else:
            self._outputs_root = str(user_data_dir() / "server_outputs")
        self._instance_id = uuid.uuid4().hex
        _MANAGERS[self._instance_id] = self
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._idle_stop_pending = threading.Event()
        # Cancellation and the worker's claim must be mutually exclusive.
        self._queue: deque[str] = deque()
        self._ready = threading.Condition(self._lock)
        self._stop = threading.Event()
        # The private speech upload never enters the public job list, history
        # or completion machinery. Its HTTP handler owns the decoder slot.
        self._lan: tuple[int, threading.Event] | None = None
        self.lan_loading = threading.Event()
        self.lan_access: Any = None
        self.lan_last_use = 0.0
        self.lan_load_failed = ""
        self._lan_model: weakref.ReferenceType[Any] | None = None
        self._lan_revision = ""
        self._worker: threading.Thread | None = None

    # --- lifecycle -----------------------------------------------------------

    @property
    def stopped(self) -> bool:
        """True once :meth:`stop` has been signalled.

        Polled by long-lived HTTP handlers (the OpenAI-compatible route
        waits for its job) so they don't hang on a server that is shutting
        down with the job still queued.
        """
        return self._stop.is_set()

    def start(self) -> None:
        """Start the background worker thread (idempotent)."""
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            os.makedirs(self._jobs_root, exist_ok=True)
            self._purge_stale_dirs_locked()
            self._stop.clear()
            self._idle_stop_pending.clear()
            self._worker = threading.Thread(
                target=self._drain, name="server-job-worker", daemon=True
            )
            self._worker.start()

    def _purge_stale_dirs_locked(self) -> None:
        """Delete job directories an earlier run left behind.

        The job table lives in memory only, so after a restart nothing can
        reach the old ``<jobs_root>/<id>`` directories (uploads of up to
        several GB). Only directories named like a job id, not in this
        table, untouched for :data:`_STALE_JOB_DIR_AGE_S` and whose OWNER is
        provably gone go; finished outputs a history row points at were
        copied to ``outputs_root`` already. Servers in one or several
        processes share the folder (the GUI's web access, ``gui.py serve``, a
        second app window), so a job table that lacks a folder does not make
        it an orphan: the marker names the owning server (see
        :func:`_marker_owner_state`), and a live owner keeps its folders.
        """
        try:
            names = os.listdir(self._jobs_root)
        except OSError:
            return
        now = time.time()
        removed = 0
        for name in names:
            if name in self._jobs or not _JOB_DIR_NAME_RE.match(name):
                continue
            path = os.path.join(self._jobs_root, name)
            marker = os.path.join(path, _JOB_DIR_MARKER)
            try:
                if not os.path.isdir(path):
                    continue
                if os.path.isfile(marker):
                    state = _marker_owner_state(_read_text(marker))
                    if state == "live":
                        continue
                    limit = (_STALE_JOB_DIR_AGE_S if state == "gone"
                             else _LEGACY_JOB_DIR_AGE_S)
                elif self._holds_only_archived_copies(path):
                    # What an older build left when a delete could not finish (on
                    # Windows a file a handler still had open) and the marker went
                    # with the rest: nothing in it is the only copy of anything.
                    limit = _STALE_JOB_DIR_AGE_S
                else:
                    continue
                if os.path.getmtime(path) > now - limit:
                    continue
            except OSError:
                continue
            except Exception:  # noqa: BLE001 - one odd folder never stops start
                logger.exception("server: could not judge job folder %s", name)
                continue
            if self._discard_dir(path):
                removed += 1
        if removed:
            logger.info("server: removed %d old job folder(s)", removed)

    def _marker_text(self) -> str:
        """The content of this server's job-folder marker (its identity)."""
        return json.dumps({
            "v": 1, "pid": os.getpid(),
            "started": _process_start_time(os.getpid()),
            "instance": self._instance_id,
        })

    def _write_marker(self, work_dir: str) -> None:
        """Mark ``work_dir`` as this server's job folder, unless it already is."""
        try:
            with open(os.path.join(work_dir, _JOB_DIR_MARKER), "x",
                      encoding="utf-8") as f:
                f.write(self._marker_text())
        except OSError:
            pass  # already marked, or the folder is simply never purged

    def _holds_only_archived_copies(self, directory: str) -> bool:
        """True when ``directory`` holds files and every one is a byte-identical
        copy of a file already in its ``outputs_root`` archive folder.

        That is the proof the purge needs for a folder without a marker: such a
        folder is either from an older build, whose history rows may still point
        at its files (those have no archived copy, so this says False), or the
        rest of a job folder this server could not finish deleting.
        """
        archive = os.path.join(self._outputs_root, os.path.basename(directory)[:12])
        checked = 0

        def archived(path: str) -> bool:
            nonlocal checked
            relative = _relative_output_path(directory, path)
            if relative is None:
                return False
            copy = os.path.join(archive, *relative.split("/"))
            if _relative_output_path(self._outputs_root, copy) is None or not os.path.isfile(copy):
                return False
            checked += 1
            return _same_output_contents(path, copy)

        return _every_file_passes(directory, archived) and checked > 0

    def _discard_dir(self, work_dir: str, job: Job | None = None) -> bool:
        """Delete a job folder, unless it holds results not saved elsewhere.

        Persist first: the job's outputs and the engine's partial subtitles
        (see :meth:`_protected_files`) are copied to ``outputs_root`` before
        the folder goes; if a copy fails the folder stays and ``False`` is
        returned. ``job`` is the job that owns the folder; the start-up
        purge has none, and then only what the folder itself proves counts.
        """
        if not work_dir:
            return True
        work = Path(work_dir)
        # A failed copy can put this exact path in History. Keep a save
        # from landing after the copy but before removal, including on restart.
        try:
            (work / _KEEP_FILE).lstat()
        except FileNotFoundError:
            return self._discard_after_save(work_dir, job)
        except OSError:
            return False
        if (_JOB_DIR_NAME_RE.fullmatch(work.name)
                and _read_keep_record(str(work / _KEEP_FILE)) != ([], False)):
            try:
                with history_output_lock(work):
                    return self._discard_after_save(work_dir, job, retire_receipt=True)
            except OSError as exc:
                logger.warning("server: deferred cleanup of %s: %s", work.name, exc)
                return False
        return self._discard_after_save(work_dir, job)

    def _discard_after_save(self, work_dir: str, job: Job | None, *, retire_receipt: bool = False) -> bool:
        if not self._save_protected(work_dir, job):
            logger.warning(
                "server: kept job folder %s: its results could not be "
                "copied", os.path.basename(work_dir))
            if job is not None:
                # The job is leaving the table: its input is of no use any
                # more and can be gigabytes, whatever happens to the results.
                self._drop_input_media(job)
            return False
        if retire_receipt:
            # The History transaction committed. Even if a reader holds a
            # Windows file open, the leftover is no longer the editable copy.
            (Path(work_dir) / _KEEP_FILE).unlink(missing_ok=True)
        _rmtree_quiet(work_dir)
        if os.path.isdir(work_dir):
            # Something would not go (on Windows a file a handler is still
            # reading): the delete took the marker with the rest, and a folder
            # without one is never judged by the start-up purge again. Mark it
            # so a later start reclaims what is left.
            self._write_marker(work_dir)
        return True

    def _protected_files(self, work_dir: str, job: Job | None,
                         required: tuple[str, ...] = ()) -> list[str]:
        """Files of ``work_dir`` that must have a durable copy before it goes.

        * the job's outputs and the engine's own ``<media>.partial.srt``
          (never the media: a client may upload a file that ends in
          ``.partial.srt``, and copying client data would let it fill the
          output folder);
        * the names in the folder's keep list (a failed archive wrote it);
        * without a job (start-up purge), a ``X.partial.srt`` with a media
          file ``X.<ext>`` beside it: a run that died before it could settle.
          A lone ``big.partial.srt`` is a client's upload, not a partial.
        """
        media = (os.path.normcase(os.path.abspath(job.media_path))
                 if job is not None and job.media_path else "")
        # A transient second stat must never drop a validated receipt entry.
        found = {os.path.normcase(os.path.abspath(path)): path for path in required}

        def add(path: str, *, is_output: bool = False) -> None:
            if not path or not os.path.isfile(path):
                return
            key = os.path.normcase(os.path.abspath(path))
            if _relative_output_path(work_dir, path) is None or (key == media and not is_output):
                return
            found.setdefault(key, path)

        if job is not None:
            for out in job.retained_paths():
                add(out, is_output=True)
            add(self._partial_file(job))
        try:
            names = os.listdir(work_dir)
        except OSError:
            return list(found.values())
        if job is None:
            for name in names:
                partial = _PARTIAL_NAME.fullmatch(name)
                if not partial:
                    continue
                stem = partial.group(1)
                if any(other != name and not other.startswith(".")
                       and not _PARTIAL_NAME.fullmatch(other)
                       and os.path.splitext(other)[0] == stem
                       for other in names):
                    add(os.path.join(work_dir, name))
        return list(found.values())

    def _save_protected(self, work_dir: str, job: Job | None) -> bool:
        """Give every protected file of ``work_dir`` a copy; True if all have one."""
        dest_dir = os.path.join(
            self._outputs_root, os.path.basename(os.path.normpath(work_dir))[:12])
        saved = True
        relocated: dict[str, str] = {}
        uncertain = False
        record = None
        keep = os.path.join(work_dir, _KEEP_FILE)
        required: tuple[str, ...] = ()
        try:
            os.lstat(keep)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        else:
            record = _read_keep_record(keep)
            listed = record[0] if record is not None else None
            uncertain = record[1] if record is not None else False
            required = tuple(os.path.join(work_dir, *name.split("/")) for name in listed or ())
            # A missing, escaped or unreadable named result is uncertainty,
            # not proof that every result has already been copied elsewhere.
            if listed is None or any(
                _relative_output_path(work_dir, path) is None or not os.path.isfile(path)
                for path in required
            ):
                logger.error("server: the keep list of job folder %s is "
                             "unreadable or unresolved; the folder is kept",
                             os.path.basename(work_dir))
                return False
        for src in self._protected_files(work_dir, job, required):
            relative = _relative_output_path(work_dir, src)
            if relative is None:
                saved = False
                continue
            dest = os.path.join(dest_dir, *relative.split("/"))
            try:
                if _relative_output_path(self._outputs_root, dest) is None:
                    raise OSError("Output archive path escapes its directory")
                # A published archive may now be the user's only saved edit.
                # The job marker survives a restart even when the map is gone.
                published = (job is not None and src in job.archived_outputs
                             or os.path.lexists(os.path.join(work_dir, _JOB_DIR_MARKER))
                             or uncertain)
                shared = job is not None and dest in job.shared_history and os.path.lexists(dest)
                identical = not shared and os.path.isfile(dest) and _same_output_contents(src, dest)
                if shared or (published and not identical and os.path.lexists(dest)):
                    folder = os.path.basename(os.path.normpath(work_dir)) + "-original"
                    dest = os.path.join(self._outputs_root, folder, *relative.split("/"))
                    if _relative_output_path(self._outputs_root, dest) is None:
                        raise OSError("Original output path escapes its directory")
                    identical = os.path.isfile(dest) and _same_output_contents(src, dest)
                if not identical:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    _copy_output_atomic(src, dest, exclusive=published)
                relocated[src] = dest
                if job is not None:
                    if src in job.shared_history:
                        # A failed archive put the working copy in History.
                        # A successful retry might already contain edits.
                        job.shared_history[dest] = job.shared_history[src]
                        previous = job.archived_outputs.get(src)
                        expected = job.output_digests.get(src)
                        if previous and previous != dest and expected is not None:
                            # History follows the edit. A reader holding
                            # this job still needs the producer's bytes.
                            try:
                                _verify_output(dest, expected)
                            except OSError:
                                continue
                    job.archived_outputs[src] = dest
            except OSError as e:
                logger.warning("server: could not keep %s: %s",
                               os.path.basename(src), e)
                saved = False
        if saved and (uncertain or required):
            # A retained folder may also contain a viewer export created
            # after settlement. Leave its History paths and receipt intact.
            saved = self._only_retained_files(work_dir, set(relocated))
        if saved and relocated:
            try:
                from core.history import HistoryDB, default_db_path, has_transcript_comparison
                path = default_db_path()
                # Disabling NEW records does not invalidate rows an earlier
                # server saved. An absent database needs no repair or creation.
                if path.exists():
                    # A normal live job published only archive paths. A restart,
                    # extra partial, missing receipt or comparison still needs
                    # the full transactional relocation before removal.
                    if (job is not None and record == ([], False)
                            and job.archived_history_sources == relocated.keys()
                            and not has_transcript_comparison(path, relocated)):
                        return True
                    with HistoryDB(path, recover_corrupt=False) as db:
                        db.relocate_transcription_outputs(relocated)
            except Exception as e:  # noqa: BLE001 - uncertainty keeps originals
                logger.warning("server: kept original outputs: history paths "
                               "could not be saved: %s", e)
                saved = False
        return saved

    def _only_retained_files(self, directory: str, retained: set[str]) -> bool:
        """Prove a retained folder has no unaccounted-for files or links."""
        accounted = {os.path.normcase(os.path.abspath(path)) for path in retained}
        # PROJECT_FILE_NAME is the settings file this server wrote for the job
        # (never a result), so it must not keep the folder retained for ever.
        accounted.update(os.path.normcase(os.path.join(os.path.abspath(directory), name))
                         for name in (_KEEP_FILE, _JOB_DIR_MARKER, PROJECT_FILE_NAME))
        return _every_file_passes(
            directory, lambda path: os.path.normcase(os.path.abspath(path)) in accounted)

    def _write_keep_file(self, job: Job, paths: list[str], *, uncertain: bool = False) -> None:
        """Record which files of the job folder still lack a durable copy.

        Written as real UTF-8 (not ``\\uXXXX`` escapes): Persian titles would
        otherwise grow six-fold. If even this write fails, the names go to
        the log at error level, the last trace of where the results are.
        """
        names = sorted({relative for path in paths
                        if (relative := _relative_output_path(job.work_dir, path, resolve_links=False)) is not None})
        # Flat lists keep their original encoding. A versioned object for
        # nested paths makes older readers fail closed and retain the folder.
        receipt: Any = {"version": 1, "paths": names} if any("/" in name for name in names) else names
        if uncertain:
            # Older list/v1 readers reject v2 and keep the whole directory.
            receipt = {"version": 2, "uncertain": True, "paths": names}
        try:
            with open(os.path.join(job.work_dir, _KEEP_FILE), "w",
                      encoding="utf-8") as f:
                json.dump(receipt, f, ensure_ascii=False)
                _strict_sync(f)
        except OSError as e:
            logger.error(
                "server: could not write the keep list of job %s (%s); "
                "results without a copy in %s: %s",
                job.job_id, e, job.work_dir, ", ".join(names))

    def _lan_busy_locked(self) -> bool:
        return (self.stopped or self._idle_stop_pending.is_set() or self._lan is not None
                or any(job.status not in _TERMINAL for job in self._jobs.values()))

    def lan_model_revision(self, model: Any) -> str:
        """Called under the engine lock. Never pin weights or reuse a freed object's id."""
        if self._lan_model is None or self._lan_model() is not model:
            self._lan_model = weakref.ref(model)
            self._lan_revision = uuid.uuid4().hex
        return self._lan_revision

    def check_lan(self, *, require_owner: bool = False) -> None:
        """Allow an idle preflight or the current upload handler only."""
        if offline.is_offline() or not self._lock.acquire(blocking=False):
            raise RuntimeError("Speech server unavailable")
        try:
            if self._lan and self._lan[0] == threading.get_ident():
                if not self._lan[1].is_set() and not self.stopped:
                    return
            if require_owner or self._lan_busy_locked():
                raise RuntimeError("Speech server busy")
        finally:
            self._lock.release()

    @contextmanager
    def lan_job(self) -> Iterator[Callable[[], bool]]:
        """Reserve from before upload through reply, including during shutdown."""
        cancel = threading.Event()
        if offline.is_offline() or not self._lock.acquire(blocking=False):
            raise RuntimeError("Speech server unavailable")
        try:
            if self._lan_busy_locked():
                raise RuntimeError("Speech server busy")
            self._lan = threading.get_ident(), cancel
        finally:
            self._lock.release()
        try:
            yield lambda: cancel.is_set() or self.stopped or offline.is_offline()
        finally:
            with self._ready:
                self._lan = None
                self._ready.notify_all()

    def lan_active(self) -> bool:
        return self._lan is not None

    def lan_stopped(self) -> bool:
        current = self._lan
        return current is None or current[1].is_set() or self.stopped or offline.is_offline()

    def cancel_lan(self) -> bool:
        current = self._lan
        if current is None:
            return False
        current[1].set()
        return True

    def prepare_stop(self) -> int | None:
        """Count active jobs without blocking Tk on a folder copy.

        Only an idle queue may stop without confirmation. Close admission
        under the same lock so a new job cannot slip into that interval.
        None means the count is unknown and a prompt is needed.
        """
        if not self._lock.acquire(blocking=False):
            return None
        try:
            active = sum(job.status not in _TERMINAL for job in self._jobs.values())
            active += int(self.lan_active())
            if not active:
                self._idle_stop_pending.set()
            return active
        finally:
            self._lock.release()

    def abandon_stop(self) -> None:
        """The desktop could not launch the stop thread. Keep serving."""
        self._idle_stop_pending.clear()

    def stop(self, *, timeout: float = 5.0) -> None:
        """Signal the worker to exit, wait briefly, reclaim work_dirs.

        Before joining, flip every non-terminal job to ``cancelled=True`` /
        ``paused=False`` (exactly what :meth:`cancel` does). A PAUSED in-flight
        job otherwise leaves the worker parked forever inside the engine's
        ``while task.paused and not task.cancelled`` spin: that loop never
        inspects ``self._stop``, so without un-pausing + cancelling it the
        worker would not exit, ``join`` would time out, and the worker thread
        (pinning the open media handle + the ~3 GB model) would leak — blocking
        a clean in-process restart and the per-job work_dir deletion on Windows.

        After the join, every job the worker will never finish is marked
        CANCELLED and its work_dir reclaimed: a job still queued when
        ``_stop`` is set is never dequeued (``_drain`` exits without draining
        the queue), and a job whose engine ignored the cancel past ``timeout``
        would otherwise keep its media dir forever. An in-flight job the
        worker is still winding down is left alone — ``_run_one``/``_drain``
        set its status and clean up as soon as the engine returns. FINISHED
        jobs are untouched: their work_dir still backs ``output_path``
        downloads. ``_rmtree_quiet`` tolerates the open media handle a
        still-running engine may briefly hold on Windows.
        """
        with self._lock:
            self._stop.set()
            self.cancel_lan()
            self._queue.clear()
            self._ready.notify_all()
            for job in self._jobs.values():
                if job.status not in _TERMINAL:
                    job.cancelled = True
                    job.paused = False
        w = self._worker
        if w is not None:
            w.join(timeout=timeout)

        worker_alive = w is not None and w.is_alive()
        leftovers: list[Job] = []
        with self._lock:
            for job in self._jobs.values():
                if job.status in _TERMINAL:
                    continue
                if worker_alive and job.status != STATUS_QUEUED:
                    # Still in flight; _run_one/_drain will finish it.
                    continue
                job.cancelled = True
                job.paused = False
                self._set_status(job, STATUS_CANCELLED)
                leftovers.append(job)
        for job in leftovers:
            self._discard_dir(job.work_dir, job)

    # --- submission ----------------------------------------------------------

    def _new_job(self, kind: str, formats: list[str], language: str,
                 source: str, *, options: dict[str, Any] | None = None,
                 clip_start: float | None = None,
                 clip_end: float | None = None,
                 language2: str = "",
                 language_model: tuple[str, str] = ("", "")) -> Job:
        """Create + register a job, enforcing the total-jobs cap.

        Caller must hold ``self._lock``.
        """
        if self._idle_stop_pending.is_set():
            raise QueueFull("server is stopping; try again later")
        if self.stopped:
            raise QueueFull("server is shutting down")
        if len(self._queued_ids()) >= self._max_queued:
            raise QueueFull("too many queued jobs; try again later")
        # Evict the oldest terminal job(s) once we exceed the total cap so a
        # long-lived server doesn't grow unbounded.
        self._evict_locked()
        if len(self._jobs) >= self._max_jobs:
            raise QueueFull("server is at capacity; try again later")
        job_id = uuid.uuid4().hex
        work_dir = os.path.join(self._jobs_root, job_id)
        os.makedirs(work_dir, exist_ok=True)
        self._write_marker(work_dir)
        job = Job(
            job_id=job_id, kind=kind, formats=list(formats),
            language=language, language2=language2 if language else "",
            language_model=language_model[0], language_model_name=language_model[1],
            source=source, work_dir=work_dir,
            options=dict(options or {}),
            clip_start=clip_start, clip_end=clip_end,
        )
        self._jobs[job_id] = job
        self._order.append(job_id)
        return job

    def submit_upload(self, filename: str, data: bytes, formats: list[str],
                      language: str = "", *,
                      options: dict[str, Any] | None = None,
                      clip_start: float | None = None,
                      clip_end: float | None = None,
                      language2: str = "",
                      language_model: tuple[str, str] = ("", "")) -> str:
        """Register an upload job from already-read bytes; return job_id."""
        safe = _safe_filename(filename)
        with self._lock:
            job = self._new_job("upload", formats, language, safe,
                                options=options, clip_start=clip_start,
                                clip_end=clip_end, language2=language2,
                                language_model=language_model)
            media_path = os.path.join(job.work_dir, safe)
            try:
                with open(media_path, "wb") as f:
                    f.write(data)
            except OSError:
                # Disk full / unwritable dir: unregister the just-created
                # job instead of stranding a "queued" phantom. It was never
                # enqueued and only terminal jobs are evicted, so leaving it
                # would occupy a max_jobs slot (and show as queued in the
                # API) forever. Inline the discard() body: that helper takes
                # this same non-reentrant lock.
                self._jobs.pop(job.job_id, None)
                if job.job_id in self._order:
                    self._order.remove(job.job_id)
                self._discard_dir(job.work_dir, job)
                raise
            job.media_path = media_path
            self._queue.append(job.job_id)
            self._ready.notify()
            return job.job_id

    def submit_upload_stream(
        self, filename: str, formats: list[str], language: str = "", *,
        options: dict[str, Any] | None = None,
        clip_start: float | None = None,
        clip_end: float | None = None, clip_warning: str = "",
        language2: str = "",
        language_model: tuple[str, str] = ("", ""),
    ) -> tuple[str, str]:
        """Register an upload job and return ``(job_id, media_path)``.

        The handler writes the streamed bytes to ``media_path`` itself
        (so a large file never has to sit fully in RAM) and then calls
        :meth:`enqueue_upload` to start processing. This is the LIVE upload
        path the request handler uses — bytes never sit whole in RAM.
        """
        safe = _safe_filename(filename)
        with self._lock:
            job = self._new_job("upload", formats, language, safe,
                                options=options, clip_start=clip_start,
                                clip_end=clip_end, language2=language2,
                                language_model=language_model)
            if clip_warning:
                job.add_warning(clip_warning)
            job.media_path = os.path.join(job.work_dir, safe)
            return job.job_id, job.media_path

    def enqueue_upload(self, job_id: str) -> Job:
        """Queue a complete upload and give the caller a reference through eviction."""
        with self._lock:
            if self.stopped:
                raise QueueFull("server is shutting down")
            job = self._jobs.get(job_id)
            if job is None or job.cancelled:
                raise QueueFull("upload was cancelled")
            self._queue.append(job_id)
            self._ready.notify()
            return job

    def discard(self, job_id: str) -> None:
        """Remove a never-enqueued job + its dir (streamed upload failed).

        Used by the handler when a streamed upload aborts before it could be
        enqueued, so a half-written work dir doesn't linger.
        """
        with self._lock:
            job = self._jobs.pop(job_id, None)
            if job is None:
                return
            if job_id in self._order:
                self._order.remove(job_id)
        if job is not None:
            self._discard_dir(job.work_dir, job)

    def submit_local(self, path: str, root: str, formats: list[str],
                     language: str = "", *, options: dict[str, Any] | None = None,
                     clip_start: float | None = None,
                     clip_end: float | None = None,
                     language2: str = "",
                     language_model: tuple[str, str] = ("", "")) -> str:
        """Stage authorized local media without ever owning the original.

        There is no size cap: the file comes from a folder the owner granted,
        so only the free space of the job folder's drive limits it
        (:func:`require_staging_space`). ``language2`` (with ``language``) is
        the mixed-language pair, ``clip_start``/``clip_end`` the clip window,
        ``language_model`` the language model chosen at submission (ADR 0016),
        all carried exactly as for an upload or a link job.
        """
        from core.server.mcp_control import allowed_file
        from core.server.mcp_files import confined_open
        physical, grant = allowed_file(path, {"mcp_allowed_folders": [root]})
        with self._lock:
            job = self._new_job("upload", formats, language, physical.name, options=options,
                                clip_start=clip_start, clip_end=clip_end, language2=language2,
                                language_model=language_model)
            job.local_source, job.local_root = str(physical), str(grant)
            job.media_path = os.path.join(job.work_dir, _safe_filename(physical.name))
        try:
            with confined_open(physical.parent, grant, physical.name, "rb") as src:
                before = os.fstat(src.fileno())
                size = before.st_size
                require_staging_space(job.work_dir, size)
                sample = stream_digest(src)
                src.seek(0)
                with open(job.media_path, "xb") as dest:
                    copy_local_media(src, dest, size)
                if not _same_recording(before, sample, src):
                    raise ValueError("local media changed while it was being copied")
                job.local_recording, job.local_sample = before, sample
            self.enqueue_upload(job.job_id)
        except BaseException:
            self.discard(job.job_id)
            raise
        return job.job_id

    def submit_url(self, url: str, formats: list[str],
                   language: str = "", *,
                   options: dict[str, Any] | None = None,
                   clip_start: float | None = None,
                   clip_end: float | None = None, clip_warning: str = "",
                   language2: str = "",
                   language_model: tuple[str, str] = ("", "")) -> str:
        """Register a URL job; return job_id. Scheme is validated here."""
        try:
            distribution.require_feature("media_download")
        except (distribution.StoreBuildError, distribution.StoreFeatureUnavailable) as exc:
            raise ValueError(str(exc)) from exc
        if offline.is_offline():
            # Before is_safe_url, which looks the host name up.
            raise ValueError(offline.refused("a link job"))
        if not re.match(r"https?://[^/\s]", str(url or "").strip(), re.IGNORECASE):
            raise ValueError(
                "That is not a video link. Copy the full address (it starts with https://)."
            )
        if not is_safe_url(url, allow_private=False, restrict_ports=True):
            # is_safe_url also refuses loopback / link-local / cloud-metadata
            # hosts (SSRF guard); say so, instead of claiming a plain
            # http://127.0.0.1/... link is not http.
            raise ValueError(
                "This link cannot be used here. Use the address of a public web page. "
                "(Only http(s) URLs to a public host on port 80 or 443 are "
                "accepted; this computer's own, link-local and "
                "local-network addresses are refused unless the operator "
                "lists the network in server_allowed_private_networks.)"
            )
        with self._lock:
            job = self._new_job("url", formats, language, url,
                                options=options, clip_start=clip_start,
                                clip_end=clip_end, language2=language2,
                                language_model=language_model)
            if clip_warning:
                job.add_warning(clip_warning)
            job.media_path = ""  # filled in after the download
            self._queue.append(job.job_id)
            self._ready.notify()
            return job.job_id

    # --- queries -------------------------------------------------------------

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def output_path(self, job_id: str, fmt: str) -> str | None:
        """Absolute path of a finished job's output for ``fmt``, or None.

        Matches first on the stored format KEY (e.g. ``smtv_docx``), then
        falls back to the on-disk EXTENSION so a plain ``?fmt=docx`` also
        downloads an output stored under a registry key like ``smtv_docx``.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return _pick_output(job.outputs, fmt)

    def output_candidates(self, job: Job, fmt: str) -> list[str]:
        """Where to read ``job``'s ``fmt`` output, best first; empty if it has none.

        For a handler that already holds the Job: eviction from the table moves a
        finished job's files into ``outputs_root`` and deletes its folder, so the
        job's own path can vanish between a check and the read. A successfully
        published archive is the second choice.
        """
        with self._lock:
            path = _pick_output(job.outputs, fmt)
        if not path:
            return []
        found = [path]
        # A failed publication can leave an unrelated file under the
        # expected name. Only successful copies belong to this job.
        copy = job.archived_outputs.get(path)
        if copy and _relative_output_path(self._outputs_root, copy) is not None:
            found.append(copy)
        return found

    def list(self) -> list[dict[str, Any]]:
        """Snapshot of every job for ``GET /api/jobs``, newest first.

        Reads under the lock so a concurrent worker mutation can't tear a
        row. Returns the compact :meth:`Job.list_dict` shape.
        """
        with self._lock:
            jobs = [self._jobs[jid] for jid in self._order
                    if jid in self._jobs]
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return [j.list_dict() for j in jobs]

    def cancel(self, job_id: str) -> bool:
        """Flag a job for cooperative cancellation. Returns True if found."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job.status in _TERMINAL or job.settling:
                # Ending jobs are past the point where a cancel can apply:
                # the client must not see "cancelled" for a finished job.
                return False
            job.cancelled = True
            # A paused job must un-pause so the engine's segment loop can see
            # the cancel and exit instead of spinning on ``while task.paused``.
            job.paused = False
            if job.status == STATUS_QUEUED:
                # A streamed upload may still be staging. Its handler checks
                # cancellation again before enqueueing and retries cleanup.
                if job_id in self._queue:
                    self._queue.remove(job_id)
                self._set_status(job, STATUS_CANCELLED)
                self._discard_dir(job.work_dir, job)
            self._ready.notify()  # also wake a link paused after dispatch
            return True

    def pause(self, job_id: str) -> bool:
        """Flag a non-terminal job paused. Returns True if it was flippable.

        The owning :class:`_ServerTask` bridges ``paused`` to the job, so the
        engine's ``while task.paused`` loop stalls the live segment loop.
        A settling job is refused like a terminal one: the engine has already
        returned, so a "paused" answer would describe nothing — and the flag
        would otherwise stay set on the finished job for ever.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.settling or job.status in _TERMINAL:
                return False
            job.paused = True
            return True

    def resume(self, job_id: str) -> bool:
        """Clear a job's paused flag. Returns True if it was flippable.

        Refused while the job is settling, like :meth:`pause` and
        :meth:`cancel`: the run is already over.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.settling or job.status in _TERMINAL:
                return False
            job.paused = False
            self._ready.notify()
            return True

    @property
    def max_jobs(self) -> int:
        """Cap on jobs kept in memory (any state)."""
        return self._max_jobs

    @property
    def max_queued(self) -> int:
        """Cap on jobs waiting to start; one more is refused with QueueFull."""
        return self._max_queued

    def queue_counts(self) -> dict[str, int]:
        """Jobs by state: queued, running (downloading too) and finished (kept, in a terminal state)."""
        with self._lock:
            q = r = f = 0
            for job in self._jobs.values():
                if job.status == STATUS_QUEUED:
                    q += 1
                elif job.status in (STATUS_DOWNLOADING, STATUS_RUNNING):
                    r += 1
                elif job.status in _TERMINAL:
                    f += 1
            return {"queued": q, "running": r + int(self.lan_active()), "finished": f}

    def _queued_ids(self) -> list[str]:
        return [jid for jid, j in self._jobs.items()
                if j.status == STATUS_QUEUED]

    def _evict_locked(self) -> None:
        """Drop + clean up oldest terminal jobs once over the total cap.

        Caller holds ``self._lock``. Only terminal jobs are evicted so an
        in-flight job is never deleted out from under the worker.
        """
        while len(self._jobs) >= self._max_jobs:
            victim_id = next(
                (jid for jid in self._order
                 if jid in self._jobs and self._jobs[jid].status in _TERMINAL),
                None,
            )
            if victim_id is None:
                return  # nothing terminal to evict; the cap check will reject
            victim = self._jobs.pop(victim_id)
            self._order.remove(victim_id)
            if victim.shared_history and victim.archived_history_sources:
                # Once removed from the table, only existing readers can
                # hold the job. Keep their independent original through
                # concurrent History edits. Delayed GC just costs a copy.
                held = weakref.ref(victim)
                snapshot = replace(victim, shared_history={})
                del victim
                victim = held() or snapshot
            self._discard_dir(victim.work_dir, victim)

    # --- worker --------------------------------------------------------------

    def _next_queued(self) -> str | None:
        """The first waiting job that is not paused.

        A paused one keeps its place, cancellable, until it is resumed (a
        metered download must not start meanwhile); the jobs behind it run.
        """
        if self._lan is not None:
            return None
        for job_id in self._queue:
            job = self._jobs.get(job_id)
            if job is None or not job.paused:
                return job_id
        return None

    def _drain(self) -> None:
        while True:
            with self._ready:
                self._ready.wait_for(lambda: self.stopped or self._next_queued() is not None)
                if self.stopped:
                    return
                job_id = self._next_queued()
                assert job_id is not None
                self._queue.remove(job_id)
                job = self._jobs.get(job_id)
                if job is None or job.status != STATUS_QUEUED:
                    continue
                self._set_status(job, STATUS_DOWNLOADING if job.kind == "url" else STATUS_RUNNING)
            self._run_one(job)
            # Path B reclaim: a job that ended CANCELLED (cancelled mid-run)
            # or ERROR (engine raised) owns no downloadable output, so its
            # work_dir is dead weight. FINISHED work_dirs are deliberately
            # kept — ``output_path`` serves client downloads straight out of
            # them; ``_evict_locked`` reclaims those once the table fills. An
            # ERROR job that kept a partial subtitle file has it as an
            # output, so its folder stays too; ``_discard_dir`` also saves
            # any partial a cancelled job left before deleting.
            if job.status in (STATUS_CANCELLED, STATUS_ERROR) and not job.outputs:
                self._discard_dir(job.work_dir, job)
            del job  # Do not keep the previous result alive while idle.

    @keep_awake()
    def _run_one(self, job: Job) -> None:
        history_db = None
        history_id = None
        guard_created = False
        task: _ServerTask | None = None
        started = time.time()
        try:
            if job.kind == "url":
                self._set_status(job, STATUS_DOWNLOADING)
                # The sleep request may have blocked after dispatch. A
                # paused link must not start a transfer or hold the request.
                while not job.cancelled and job.paused:
                    set_job_paused(True)
                    with self._ready:
                        self._ready.wait_for(lambda: job.cancelled or not job.paused)
                    if not job.cancelled:
                        set_job_paused(False)
                if job.cancelled:
                    self._set_status(job, STATUS_CANCELLED)
                    return
                if self._download is None:
                    raise RuntimeError("URL downloads are not configured")
                # A job queued before Work offline was turned on.
                offline.require_online("downloading this link")
                if _accepts_limits(self._download):
                    job.media_path = self._download(
                        job.source, job.work_dir,
                        DownloadLimits(
                            cancelled=lambda: job.cancelled,
                            max_bytes=self._max_download_bytes,
                            timeout_s=self._download_timeout_s,
                            warn=job.add_warning))
                else:
                    job.media_path = self._download(job.source, job.work_dir)
            if job.cancelled:
                self._set_status(job, STATUS_CANCELLED)
                return
            if not job.media_path or not os.path.isfile(job.media_path):
                raise RuntimeError("no media file to transcribe")

            history_db, history_id = self._open_history(job)
            # Keep the on-disk copy for consumers that read the job folder.
            # The engine takes the same options directly from _ServerTask.
            self._write_override_file(job)
            # An empty keep file means uncertainty to current and older
            # readers. Persist it BEFORE the engine can produce irreplaceable
            # results, even if a later receipt cannot be created or written.
            with open(os.path.join(job.work_dir, _KEEP_FILE), "x",
                      encoding="utf-8") as guard:
                _strict_sync(guard)
            guard_created = True
            self._set_status(job, STATUS_RUNNING)
            task = _ServerTask(job)

            def _progress(p: int) -> None:
                job.progress = max(0, min(100, int(p)))

            try:
                self._transcribe(task, _progress, None, None)
            finally:
                if task.route_warning:
                    job.language_model_name = ""
                    job.set_warning(task.route_warning)
                # A provider may already have supplied labels even when the
                # optional local detector failed. Do not claim they are gone.
                if getattr(task, "vocal_render", "") == "raw":
                    from ..separator import _FAILED as separation_failed
                    task.add_warning(separation_failed)
                if task.speaker_labels_failed:
                    task.add_warning("Local speaker detection failed or was unavailable.")
                elif task.speaker_labels_missing:
                    task.add_warning("Speaker detection found no labels for the transcribed speech.")

            # Set before the status flips: a client polling for "finished"
            # (the OpenAI-compatible route) must never read the old value.
            job.detected_language = (
                getattr(task, "detected_language", "") or job.language)
            with self._lock:
                cancelled = job.cancelled
                job.settling = True  # from here a cancel() is refused
            job.outputs = self._collect_outputs(job, task)
            if cancelled:
                note = self._include_partial_output(job, task)
                self._settle(job, STATUS_CANCELLED, history_db, history_id,
                             time.time() - started, job.detected_language, error=note,
                             guard_created=guard_created)
            else:
                job.no_speech = task.no_speech
                job.progress = 100
                self._settle(job, STATUS_FINISHED, history_db, history_id,
                             time.time() - started, job.detected_language,
                             guard_created=guard_created)
        except DownloadCancelled:
            self._set_status(job, STATUS_CANCELLED)
        except Exception as e:  # noqa: BLE001
            logger.exception("job %s failed", job.job_id)
            # job.error reaches web clients and the webhook: no local paths
            # or command lines there. The local log and history keep it all.
            # A backend may itself fail to format the exception, especially
            # after allocation failure. Neither message may stop the single
            # queue worker before it can recover already written outputs.
            try:
                job.error = replace_lone_surrogates(public_error_text(e))
            except Exception:  # noqa: BLE001
                job.error = type(e).__name__
            try:
                history_error = replace_lone_surrogates(str(e))
            except Exception:  # noqa: BLE001
                history_error = type(e).__name__
            with self._lock:
                job.settling = True
            if task is not None:
                try:
                    job.outputs = self._collect_outputs(job, task)
                except Exception:  # noqa: BLE001 - the guard retains uncertainty
                    logger.exception("server: could not collect saved outputs of job %s", job.job_id)
            # A paid cloud run that died part-way left its finished text in
            # a partial subtitle file: offer it as the job's output.
            if note := self._include_partial_output(job, task):
                history_error = f"{history_error} {note}"
            self._settle(job, STATUS_ERROR, history_db, history_id,
                         time.time() - started, job.language, error=history_error,
                         guard_created=guard_created)
        # Offline checks and payload preparation can fail too. Notification
        # must never trigger a second settlement or stop the only worker.
        try:
            self._fire_webhook(job)
        except Exception:  # noqa: BLE001
            logger.exception("server: could not prepare notification for job %s", job.job_id)

    def _include_partial_output(self, job: Job, task: _ServerTask | None) -> str:
        """Offer the partial or return a recovery location for local History only."""
        written = getattr(task, "output_paths", None)
        if getattr(written, "partial_unsaved", False):
            job.partial_unsaved = True
            problem = "The server could not save the partial transcript. It kept the recording for retry."
            earlier = ""
            if task and (expected := task.raw_receipts.get(task._finished_copy)):
                from core._errors import kept_text_note

                try:
                    _verify_output(task._finished_copy, expected)
                except OSError:
                    pass
                else:
                    problem += " An earlier copy is in the server's transcript-recovery folder."
                    earlier = " " + kept_text_note(task._finished_copy)
            job.set_warning(problem)
            return replace_lone_surrogates(f"{problem} {job.work_dir}{earlier}")
        if task and (receipt := getattr(task, "published_checkpoint_id", "")):
            if saved_digest := task.checkpoint_digests.get(receipt):
                job.partial_checkpoint = (task.run_id, receipt, saved_digest)
        previous = getattr(written, "previous_recovery", "")
        if task and getattr(task, "_finished_copy", "") and (not job.outputs or previous):
            from core._errors import kept_text_note

            job.set_warning("The server kept a recovery copy. Check the server's transcript-recovery folder.")
            logger.warning("server: saved text for %s in %s", job.job_id, task._finished_copy)
            note = kept_text_note(task._finished_copy)
            if previous and previous != task._finished_copy:
                note += " " + kept_text_note(previous)
            return replace_lone_surrogates(note)
        # Only legacy producers need filename inference. The current engine
        # reports the actual path (possibly numbered), or no successful write.
        if isinstance(getattr(getattr(task, "output_paths", None), "by_format", None), dict):
            return ""
        partial = self._partial_file(job)
        if partial:
            key = os.path.normcase(os.path.abspath(partial))
            job.outputs = [(fmt, path) for fmt, path in job.outputs
                           if os.path.normcase(os.path.abspath(path)) != key]
            job.outputs.append((PARTIAL_OUTPUT_KEY, partial))
        return ""

    def _partial_file(self, job: Job) -> str:
        """Path of the ``<media>.partial.srt`` a failed cloud run kept, or ""."""
        if not job.media_path:
            return ""
        path = os.path.splitext(job.media_path)[0] + _PARTIAL_SUFFIX
        return path if os.path.isfile(path) else ""

    def _settle(self, job: Job, status: str, db: Any, rid: int | None,
                duration_s: float, language: str, error: str = "", *,
                guard_created: bool = False) -> None:
        """End a job: persist first, report second.

        Outputs are copied out of the temporary folder and the history row is
        written BEFORE the job reads as terminal (a client polling for
        "finished" may act on it at once, and a terminal job can be evicted),
        then the server-owned input media is removed unless the writer's
        receipt could not be verified. Never raises: the
        status is always set, whatever a step above did.
        """
        job.settling = True
        job.archived_history_sources = frozenset()
        try:
            kept = self._archive_outputs(job)
        except Exception:  # noqa: BLE001
            logger.exception("server: could not archive outputs of job %s",
                             job.job_id)
            kept = job.retained_paths()
        # Reopen the actual History target. It may be the working file on
        # a full disk, or an archive changed between staging and publication.
        if job.output_digests:
            verified: list[str] = []
            for original, path in zip(job.retained_paths(), kept):
                expected = job.output_digests.get(original)
                if original in job.unconfirmed_outputs:
                    continue
                if expected is not None:
                    try:
                        path = _verified_location(original, path, expected)
                    except OSError as exc:
                        # A sharing violation on an unarchived original is
                        # inconclusive. Keep the working path with its
                        # warning and check the digest again at download.
                        if path != original or isinstance(exc, (FileNotFoundError, _OutputChanged)):
                            job.unconfirmed_outputs.append(original)
                            job.archived_outputs.pop(original, None)
                            continue
                    else:
                        if (path != original and job.partial_checkpoint
                                and (PARTIAL_OUTPUT_KEY, original) in job.outputs):
                            try:
                                retire_archived_partial(job.media_path, *job.partial_checkpoint, expected)
                            except Exception:  # noqa: BLE001 - keep any uncertain progress
                                logger.warning("server: could not retire partial progress", exc_info=True)
                verified.append(path)
            kept = verified
            job.outputs = [(key, p) for key, p in job.outputs if p not in job.unconfirmed_outputs]
        # A path still inside the job folder is a copy that failed.
        unsaved = [p for p in kept if _relative_output_path(job.work_dir, p, resolve_links=False) is not None]
        uncertain = guard_created and (status != STATUS_FINISHED or bool(job.unconfirmed_outputs))
        if job.unconfirmed_outputs:
            problem = "The server could not verify a result. It kept the job folder for recovery. Try again."
            job.set_warning(problem)
            job.error = job.error or problem
            error = f"{error} {problem} {job.work_dir}".strip()
            status = STATUS_ERROR
        if unsaved:
            logger.error("server: %d result file(s) of job %s have no copy "
                         "outside the job folder", len(unsaved), job.job_id)
            if unsaved == [job.chapter_path]:
                job.set_warning("The server kept the chapter file in the job folder because it could not archive it.")
            else:
                job.set_warning(_UNSAVED_WARNING)
        if job.local_source and job.outputs:
            try:
                self._export_local_outputs(job)
            except (OSError, ValueError):
                logger.exception("server: local export failed for job %s", job.job_id)
                job.set_warning("Results retained by the server; saving beside the original failed.")
                if status == STATUS_FINISHED:
                    job.export_failed_after_completion = True
                    status = STATUS_ERROR
                    job.error = job.warning
        if job.needs_recovery():
            # Leave the original guard unresolved. Even on restart a
            # name-only retry must not archive a known replacement.
            logger.error("server: recover the recording and results from %s", job.work_dir)
        elif uncertain:
            self._write_keep_file(job, job.retained_paths() + job.unconfirmed_outputs, uncertain=True)
        elif unsaved:
            self._write_keep_file(job, unsaved)
        try:
            if db is not None and rid is not None:
                # Even a matching archive may be replaced by the viewer
                # between comparison and deletion. Keep an independent
                # original for readers holding this job through eviction.
                for original, path in zip(job.retained_paths(), kept):
                    # If publication failed, History exposes the working file itself.
                    digest = job.output_digests.get(original)
                    if digest is not None:
                        job.shared_history[path] = digest
                        continue
                    job.shared_history[path] = None
                    try:
                        with open(path, "rb") as stream:
                            job.shared_history[path] = hashlib.file_digest(stream, "sha256").digest()
                    except OSError:
                        logger.warning("server: cannot verify the original for History fallback")
            self._finish_history(db, rid, job, duration_s, language,
                                 error=error, status=status, output_paths=kept)
        except Exception:  # noqa: BLE001
            logger.exception("server: could not write history for job %s",
                             job.job_id)
        if guard_created and not unsaved and not uncertain:
            # All reported results have durable copies. A failed write leaves
            # the guard unreadable, conservatively retaining the whole folder.
            self._write_keep_file(job, [])
        # A confirmed working file is enough even when its copy failed.
        try:
            self._drop_input_media(job)
        except Exception:  # noqa: BLE001
            logger.exception("server: could not remove the media of job %s",
                             job.job_id)
        self._set_status(job, status)

    def _export_local_outputs(self, job: Job) -> None:
        """Export without replacing existing files or following output links."""
        from core.server.mcp import _ToolError
        from core.server.mcp_control import allowed_file
        from core.server.mcp_files import confined_open
        try:
            source, _root = allowed_file(job.local_source, {"mcp_allowed_folders": [job.local_root]})
        except _ToolError as exc:
            raise ValueError(str(exc)) from exc
        for index, (fmt, path) in enumerate(job.outputs):
            extension = _PARTIAL_SUFFIX if fmt == PARTIAL_OUTPUT_KEY else Path(path).suffix
            suffix = f".{job.job_id}.{index}{extension}"
            target = source.parent / _fit_filename(_cut_name(source.stem, 80), suffix)
            # Publish only after the copy is complete and synced.
            with open(path, "rb") as src, confined_open(source.parent, Path(job.local_root), target.name, "xb") as dest:
                shutil.copyfileobj(src, dest)
                dest.flush()
                os.fsync(dest.fileno())
                # Exiting the export context publishes the file. Recheck the
                # original name after copying and before that publication.
                if job.local_recording is not None:
                    with confined_open(source.parent, _root, source.name, "rb") as current:
                        if (str(source) != job.local_source
                                or not _same_recording(job.local_recording, job.local_sample, current)):
                            raise ValueError("local media changed since staging")

    def _drop_input_media(self, job: Job) -> None:
        """Delete the media the server itself stored for a finished job.

        An upload or a download lives in the job's own folder and can be up
        to several GB; without this it stays until cap eviction. A file
        anywhere else (a download function that returned some other path)
        is not the server's to delete. A file that cannot be removed (Windows
        keeps an open file) is logged and left for the folder's removal.
        """
        if not job.media_path or not job.work_dir or job.needs_recovery():
            return
        media = os.path.normcase(os.path.abspath(job.media_path))
        work = os.path.normcase(os.path.abspath(job.work_dir))
        root = os.path.normcase(os.path.abspath(self._jobs_root))
        if os.path.dirname(media) != work or os.path.dirname(work) != root:
            return
        if any(os.path.normcase(os.path.abspath(p)) == media
               for p in job.retained_paths() + job.unconfirmed_outputs):
            return
        for attempt in range(_MEDIA_REMOVE_ATTEMPTS):
            try:
                os.remove(job.media_path)
                return
            except FileNotFoundError:
                return
            except OSError as e:
                if attempt + 1 == _MEDIA_REMOVE_ATTEMPTS:
                    logger.warning(
                        "server: could not remove the media of job %s: %s",
                        job.job_id, e)
                else:
                    time.sleep(_MEDIA_REMOVE_DELAY_S)

    def _write_override_file(self, job: Job) -> None:
        """Drop the job's validated options into ``work_dir/.whisperproject.json``.

        Failure is nonfatal because the task also carries these settings.
        """
        if not job.options or not job.work_dir:
            return
        path = os.path.join(job.work_dir, PROJECT_FILE_NAME)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(job.options, f)
        except OSError as e:
            logger.warning("could not write override file for job %s: %s",
                           job.job_id, e)

    def _collect_outputs(self, job: Job, task: Any) -> list[tuple[str, str]]:
        """Map the files the engine wrote to their formats.

        The engine records every written path on ``task.output_paths`` (the
        authoritative list). We map each path's extension back to a requested
        format — far more reliable than re-globbing ``work_dir`` by mtime,
        which can mis-pick the ``.chapters.json`` / partial-checkpoint ``.json``
        a newer write left behind. Falls back to the legacy dir-scan only when
        the engine recorded nothing (e.g. an alt path that didn't set it).

        The requested ``job.formats`` are registry KEYS (e.g. ``smtv_docx``),
        but the engine writes their real on-disk EXTENSION (e.g. ``docx``).
        We map each requested key through ``core.transcriber._FMT_EXTENSIONS``
        and match the file by that extension, then surface it under the
        requested key so a ``?fmt=smtv_docx`` download resolves (a plain
        ``?fmt=docx`` also resolves via the extension fallback in
        ``output_path``). Without this map, smtv_docx files were written but
        never surfaced (job finished, outputs=[], ?fmt=smtv_docx -> 404).
        """
        written = getattr(task, "output_paths", None)
        identities = getattr(written, "by_format", None)
        if isinstance(written, list) and isinstance(identities, dict):
            # Producer metadata survives custom names, aliases and failed writers.
            # A real JSON transcript may itself be named *.chapters.json.
            job.chapter_path = next((
                p for p in written if isinstance(p, str) and p.endswith(".chapters.json")
                and p not in identities.values()
            ), "")
            requested = {key.lower() for key in job.formats}
            requested.add(PARTIAL_OUTPUT_KEY)
            confirmed: list[tuple[str, str]] = []
            job.unconfirmed_outputs = []
            digests = getattr(written, "digests", None)
            for key, path in identities.items():
                if key not in requested or not isinstance(path, str) or path not in written:
                    continue
                if isinstance(digests, dict) and isinstance(digests.get(path), bytes):
                    job.output_digests[path] = digests[path]
                if _reported_file(path):
                    confirmed.append((key, path))
                else:
                    job.unconfirmed_outputs.append(path)
            return confirmed
        if written:
            try:
                from core.transcriber import _FMT_EXTENSIONS
            except Exception:  # noqa: BLE001 - never let an import break collection
                _FMT_EXTENSIONS = {}
            out: list[tuple[str, str]] = []
            seen_keys: set[str] = set()
            # Build ext -> registry-key so the on-disk file maps back to the
            # key the caller asked for (e.g. "docx" -> "smtv_docx").
            ext_to_key: dict[str, str] = {}
            for key in job.formats:
                kl = key.lower()
                ext = _FMT_EXTENSIONS.get(kl, kl).lower()
                # First requested key for an extension wins; this keeps a
                # plain "docx" request distinct from "smtv_docx" when both
                # are asked for (different on-disk files anyway).
                ext_to_key.setdefault(ext, kl)
            for key in job.formats:
                kl = key.lower()
                # txt + express_scribe: the plain "name.txt" is the txt
                # output whatever the request order ("name.express_scribe.txt"
                # is matched by its stem below). smtv_docx keeps its rule.
                if (
                    _FMT_EXTENSIONS.get(kl, kl).lower() == kl
                    and ext_to_key.get(kl) != "smtv_docx"
                ):
                    ext_to_key[kl] = kl
            for p in written:
                if not p:
                    continue
                ext = os.path.splitext(p)[1].lstrip(".").lower()
                # Only surface formats the caller asked for, so the
                # auto-chapters ``.chapters.json`` sidecar is not offered as
                # the "json" download when json wasn't requested.
                key = ext_to_key.get(ext)
                # Two keys can share an extension (txt / express_scribe);
                # the engine then writes the second as "name.<key>.<ext>".
                stem_lower = os.path.splitext(os.path.basename(p))[0].lower()
                for k in job.formats:
                    kl = k.lower()
                    if (
                        stem_lower.endswith("." + kl)
                        and _FMT_EXTENSIONS.get(kl, kl).lower() == ext
                    ):
                        key = kl
                        break
                if key and key in seen_keys:
                    # Two requested keys share this extension (docx and
                    # smtv_docx): the engine writes them in request order, so
                    # the next file belongs to the next unseen key.
                    key = next(
                        (k.lower() for k in job.formats
                         if _FMT_EXTENSIONS.get(k.lower(), k.lower()).lower() == ext
                         and k.lower() not in seen_keys),
                        None)
                if key and key not in seen_keys and _reported_file(p):
                    out.append((key, p))
                    seen_keys.add(key)
            if out:
                return out
        return self._collect_outputs_by_scan(job)

    def _collect_outputs_by_scan(self, job: Job) -> list[tuple[str, str]]:
        """Legacy fallback: find outputs by globbing the per-job dir.

        Used only when the engine recorded no ``task.output_paths``. Match by
        extension against the requested formats; newest by mtime wins (the
        "(1)" re-run case). Ignore inputs and chapter sidecars.
        """
        out: list[tuple[str, str]] = []
        try:
            names = os.listdir(job.work_dir)
        except OSError:
            return out
        input_names = {
            os.path.normcase(os.path.basename(job.media_path)),
            os.path.normcase(PROJECT_FILE_NAME),
        }
        for fmt in job.formats:
            ext = f".{fmt.lower()}"
            matches = [n for n in names
                       if n.lower().endswith(ext) and os.path.normcase(n) not in input_names]
            if not matches:
                continue
            dated: list[tuple[float, str]] = []
            for n in matches:
                try:
                    path = os.path.join(job.work_dir, n)
                    if n.lower().endswith(".chapters.json") and not _is_transcript_with_chapter_suffix(path):
                        continue
                    dated.append((os.path.getmtime(path), n))
                except OSError:
                    continue  # vanished since the listing
            if not dated:
                continue
            dated.sort(reverse=True)
            out.append((fmt, os.path.join(job.work_dir, dated[0][1])))
        return out

    def _set_status(self, job: Job, status: str) -> None:
        job.status = status
        if status in _TERMINAL:
            job.finished_at = time.time()

    # --- outgoing webhook ----------------------------------------------------

    def _fire_webhook(self, job: Job) -> None:
        """POST a completion payload on a daemon thread (fire-and-forget).

        Only ``finished`` / ``error`` fire — a cancelled job is neither a
        success nor a failure. The send runs on its own daemon thread so a
        slow or hanging endpoint can never stall the single job worker or
        keep the process alive at exit. ``post_webhook`` applies the SSRF
        gate; any transport failure is logged and swallowed.
        """
        if not self._webhook_url:
            return
        if job.status not in (STATUS_FINISHED, STATUS_ERROR):
            return
        if offline.is_offline():
            logger.info("server: webhook not sent (offline mode is on)")
            offline.skipped("the server's webhook")
            return
        payload = webhook_payload(job)
        url = self._webhook_url
        sender = self._webhook_sender

        def _run() -> None:
            try:
                sender(url, payload)
            except Exception:  # noqa: BLE001 - never affect job processing
                # The webhook URL often embeds a secret: log its origin only.
                logger.exception("server: webhook POST to %s failed",
                                 redact_url(url))

        try:
            threading.Thread(
                target=_run, name="server-webhook", daemon=True).start()
        except Exception:  # noqa: BLE001 - the job is already settled
            # Out of OS threads: the notification is lost, but this must not
            # reach _run_one, whose error handler would settle the finished
            # job as failed and fire again, killing the single worker.
            logger.exception("server: could not start the webhook thread for %s",
                             redact_url(url))

    # --- history (optional, never fatal) -------------------------------------

    def _open_history(self, job: Job) -> tuple[Any, int | None]:
        if not self._record_history:
            return None, None
        try:
            from core.history import HistoryDB
            db = HistoryDB()
            options: dict[str, Any] = {
                "server_job_kind": job.kind,
                "output_formats": list(job.formats),
            }
            if job.language2:
                options["languages"] = [job.language, job.language2]
            if job.clip_start is not None:
                options["clip_start"] = job.clip_start
            if job.clip_end is not None:
                options["clip_end"] = job.clip_end
            rid = db.insert_transcription(
                job.media_path or job.source, model="", language=job.language,
                run_options=options,
            )
            return db, rid
        except Exception as e:  # noqa: BLE001
            logger.warning("history.db unavailable for job %s: %s",
                           job.job_id, e)
            return None, None

    def _archive_outputs(self, job: Job) -> list[str]:
        """Copy a job's outputs out of its temporary directory; return paths.

        The history row must not point into ``<jobs_root>/<id>``, which cap
        eviction and the start-up purge delete. A copy that fails keeps the
        original path (the row is then only as durable as before).
        """
        dest_dir = os.path.join(self._outputs_root, job.job_id[:12])
        paths: list[str] = []
        for src in job.retained_paths():
            try:
                relative = _relative_output_path(job.work_dir, src) or os.path.basename(src)
                dest = os.path.join(dest_dir, *relative.split("/"))
                if _relative_output_path(self._outputs_root, dest) is None:
                    raise OSError("Output archive path escapes its directory")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                _copy_output_atomic(src, dest, expected=job.output_digests.get(src), exclusive=(
                    src in job.archived_outputs or os.path.lexists(os.path.join(job.work_dir, _JOB_DIR_MARKER))))
                job.archived_outputs[src] = dest
                paths.append(dest)
            except OSError as e:
                if isinstance(e, _OutputChanged):
                    job.unconfirmed_outputs.append(src)
                logger.warning("server: could not keep output %s of job %s: %s",
                               os.path.basename(src), job.job_id, e)
                paths.append(src)
        return paths

    def _finish_history(self, db: Any, rid: int | None, job: Job,
                        duration_s: float, language: str,
                        error: str = "", *, status: str | None = None,
                        output_paths: list[str] | None = None) -> None:
        """Close the job's history row (``status`` is the one it is about to
        get: the job's own status is set only after this returns)."""
        if db is None or rid is None:
            return
        status_map = {
            STATUS_FINISHED: "finished",
            STATUS_ERROR: "error",
            STATUS_CANCELLED: "cancelled",
        }
        try:
            kept = output_paths if output_paths is not None else self._archive_outputs(job)
            written = db.finish_transcription(
                rid, status_map.get(status or job.status, "error"),
                output_paths=kept[:len(job.outputs)],
                duration_seconds=duration_s, language=language, error=error,
            )
            if (written is True and status == STATUS_FINISHED and output_paths
                    and len(output_paths) == len(job.retained_paths())
                    and all(_relative_output_path(self._outputs_root, path) is not None
                            and _relative_output_path(job.work_dir, path, resolve_links=False) is None
                            for path in output_paths)):
                job.archived_history_sources = frozenset(job.retained_paths())
        except Exception as e:  # noqa: BLE001
            logger.warning("could not finish history row for job %s: %s",
                           job.job_id, e)
        finally:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass


class QueueFull(Exception):
    """Raised when the server is at its job/queue cap (HTTP 503)."""


# --- pure helpers (unit-testable) --------------------------------------------

# Windows reserved DEVICE names. A file named after one of these (with or
# without an extension) is not a real file: opening it talks to the device,
# so e.g. ``NUL.wav`` discards every byte written and the job later dies with
# a misleading "no media file" error. Compared case-insensitively against the
# extension-stripped stem.
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
    # Windows also reserves COM and LPT with a superscript 1, 2 or 3.
    | {f"{dev}{chr(code)}" for dev in ("COM", "LPT") for code in (0xB9, 0xB2, 0xB3)}
)

# Length caps for a saved upload name (see _safe_filename). The per-job dir
# is about 100 characters on Windows; outputs append their own suffixes.
_MAX_UPLOAD_STEM = 100
_MAX_UPLOAD_EXT = 16

# An absolute path inside an error text: a Windows drive path, a UNC path or
# a POSIX path with at least one directory. A directory name may hold inner
# spaces ("John Smith") but may not start or end with one, and the last
# component holds none, so the match stops before ordinary prose ("copy
# /tmp/a to /tmp/b" is two paths). A POSIX path must not follow a word
# character, ":" or "/" (URL paths).
_ABS_PATH_RE = re.compile(
    r"(?<![\w])[A-Za-z]:[\\/]+"
    r"(?:[^\\/\s'\"<>|:*?](?:[^\\/\r\n'\"<>|:*?]*[^\\/\s'\"<>|:*?])?[\\/]+)*"
    r"[^\\/\s'\"<>|:*?]*"
    r"|(?<![\w\\])\\{2,}[^\\/\s'\"<>|]+(?:\\+[^\\/\s'\"<>|]+)+"
    r"|(?<![\w.:/~\\-])/"
    r"(?:[^/\s'\"<>|](?:[^/\r\n'\"<>|]*[^/\s'\"<>|])?/)+[^/\s'\"<>|:]*"
)

# Longest error text redact_paths() looks at (the public text is cut to 500
# characters afterwards anyway); keeps the regex work small on any input.
_MAX_ERROR_SCAN = 2000


def _last_path_part(path: str) -> str:
    parts = [p for p in re.split(r"[\\/]+", path) if p]
    last = parts[-1] if parts else ""
    return "<path>" if not last or last.endswith(":") else last


def redact_paths(text: str) -> str:
    """Shorten every absolute path in ``text`` to its last component.

    Error texts reach web clients and the webhook; the full path would show
    the host's user name and folder layout. The file name alone stays, since
    it is what the client sent or asked for. Only the first
    :data:`_MAX_ERROR_SCAN` characters are kept.
    """
    return _ABS_PATH_RE.sub(_shorten_path, text[:_MAX_ERROR_SCAN])


def _shorten_path(match: re.Match[str]) -> str:
    """The last part of one found path; relative text is left as it was.

    A vowel sign or accent is not ``\\w``, so the pattern alone reads the
    "/" after such a word as the start of a POSIX path.
    """
    found, text, at = match.group(0), match.string, match.start()
    if found.startswith("/"):
        while at and (text[at - 1] in "\u200c\u200d"
                      or unicodedata.category(text[at - 1]).startswith("M")):
            at -= 1
        if at < match.start() and at and text[at - 1].isalnum():
            return found
    return _last_path_part(found)


def _last_error_line(output: Any) -> str:
    """The most telling line of a helper program's stderr (or "")."""
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    if not isinstance(output, str):
        return ""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.upper().startswith("ERROR")]
    line = (errors or lines or [""])[-1]
    return line[:300]


def public_error_text(exc: BaseException) -> str:
    """A job's failure as shown to web clients: no paths, no command lines.

    A failed helper program (yt-dlp) reports its name, exit code and last
    error line instead of the full command; an ``OSError`` reports its
    reason and the file's name instead of its path. The local log and the
    history keep the full text.
    """
    if isinstance(exc, subprocess.CalledProcessError):
        cmd = exc.cmd
        program = cmd[0] if isinstance(cmd, (list, tuple)) and cmd else cmd
        name = _last_path_part(str(program or "")).replace("<path>", "")
        text = f"{name or 'a helper program'} failed (exit code {exc.returncode})"
        detail = _last_error_line(exc.stderr)
        if detail:
            text += f": {detail}"
    elif isinstance(exc, OSError) and exc.strerror:
        text = str(exc.strerror)
        if exc.filename:
            text += f": {_last_path_part(str(exc.filename))}"
    else:
        text = str(exc) or type(exc).__name__
    return redact_paths(redact_urls_in_text(text[:_MAX_ERROR_SCAN]))[:500]


_URL_IN_TEXT_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)


def strip_url_secrets(url: str) -> str:
    """``url`` without user info, query string and fragment.

    Signed or token links carry their secret in those parts; the job list,
    the webhook and error texts show ``scheme://host[:port]/path`` only.
    A text that is not a URL is returned unchanged.
    """
    try:
        split = urllib.parse.urlsplit(str(url or "").strip())
        host = split.hostname or ""
        port = split.port
    except ValueError:
        return "<invalid URL>"
    if split.scheme not in ("http", "https") or not host:
        return str(url or "")
    if ":" in host:
        host = f"[{host}]"
    return f"{split.scheme}://{host}{f':{port}' if port else ''}{split.path}"


def redact_urls_in_text(text: str) -> str:
    """Apply :func:`strip_url_secrets` to every http(s) URL inside ``text``."""
    from core.logging_setup import redact_urls

    return redact_urls(text)


def redact_url(url: str) -> str:
    """``scheme://host[:port]/...`` of ``url`` for a log line.

    A webhook URL often carries its secret in the path, the query or the
    user info, so only the origin is logged.
    """
    try:
        split = urllib.parse.urlsplit(str(url or "").strip())
        host = split.hostname or ""
        port = split.port
    except ValueError:
        return "<invalid URL>"
    if not split.scheme or not host:
        return "<invalid URL>"
    if ":" in host:
        host = f"[{host}]"
    return f"{split.scheme}://{host}{f':{port}' if port else ''}/..."


def _fit_filename(stem: str, suffix: str, limit: int = 255) -> str:
    """Keep the complete suffix within a UTF-8 component budget."""
    room = limit - len(suffix.encode("utf-8"))
    if room < 1:
        raise ValueError("filename suffix is too long")
    fits = len(stem.encode("utf-8")[:room].decode("utf-8", "ignore"))
    return _cut_name(stem, fits) + suffix


def _cut_name(text: str, end: int) -> str:
    """``text[:end]``, moved back so a letter is not parted from its marks."""
    if end >= len(text):
        return text
    at = end
    while at > 0 and unicodedata.category(text[at]).startswith("M"):
        at -= 1
    # A name that is one letter and endless marks is cut where it was asked.
    return text[:at].rstrip("\u200c\u200d") or text[:end]


def _is_name_mark(c: str) -> bool:
    """A combining mark that is part of a word (not an emoji variation selector)."""
    return unicodedata.category(c) in ("Mn", "Mc") and not "\ufe00" <= c <= "\ufe0f"


def _safe_filename(name: str) -> str:
    """Reduce an uploaded filename to a safe basename.

    Strips any directory components and rejects traversal so the media
    can only ever land inside the per-job dir. Falls back to a generic
    name when the input is empty or all-suspect.

    Also renames a Windows reserved DEVICE name (CON, PRN, AUX, NUL,
    COM1-9, LPT1-9 — with or without an extension) by prefixing an
    underscore, so the upload becomes an ordinary file instead of being
    routed to the device (which would silently discard the bytes).

    The name is capped (stem :data:`_MAX_UPLOAD_STEM` characters, extension
    :data:`_MAX_UPLOAD_EXT`) so the media and its outputs fit Windows' path
    limits under the per-job dir; a 300-character name used to fail the
    upload. Trailing dots and spaces go too: Windows drops them silently, so
    the file on disk would not match the recorded name.
    """
    name = unicodedata.normalize("NFC", name or "")
    # A client may send its whole Windows path ("C:\\Users\\me\\clip.wav"); on
    # POSIX ``os.path.basename`` does not split at a backslash, so the
    # separators would just be stripped below and the folders glued to the name.
    base = os.path.basename(name.replace("\\", "/")).strip()
    # Drop anything that isn't a tame filename character; keep dots,
    # dashes, underscores, spaces, and alphanumerics. Vowel signs (Hindi,
    # Thai, Arabic) and the joiners Persian and Indic words are spelled with
    # are not "alphanumeric" but are part of the word.
    def tame(text: str) -> str:
        return "".join(
            c for c in text
            if c.isalnum() or c in (".", "-", "_", " ", "\u200c", "\u200d") or _is_name_mark(c)
        ).strip(" \u200c\u200d")

    cleaned = tame(base)
    # A stem of emoji or symbols only would leave just "mp3": keep the type.
    raw_stem, raw_ext = os.path.splitext(base)
    if raw_ext and not tame(raw_stem).strip(". "):
        cleaned = f"upload-{uuid.uuid4().hex[:8]}{tame(raw_ext)}"
    # Spaces again after the dots, so ". a.wav" does not keep a leading
    # space (and a second pass changes nothing).
    cleaned = cleaned.lstrip(". ") or ""
    stem, ext = os.path.splitext(cleaned)
    if len(ext) > _MAX_UPLOAD_EXT or " " in ext:
        # Not a real extension ("notes.from the meeting"): keep it whole.
        stem, ext = cleaned, ""
    # Leave room for the device-name prefix and generated output suffixes.
    cleaned = _fit_filename(_cut_name(stem, _MAX_UPLOAD_STEM), ext, 200).rstrip(" .")
    if not cleaned:
        return f"upload-{uuid.uuid4().hex[:8]}.bin"
    # Reserved-name guard: if the part before the FIRST dot is a reserved
    # device name, prefix an underscore so it becomes a real file. Windows
    # treats "Con.Air.1997.mp4" and "CON .txt" as the device too.
    if cleaned.split(".", 1)[0].rstrip(" ").upper() in _WIN_RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned


def _parse_legacy_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Parse ``inet_aton``-style legacy numeric IPv4 forms.

    :mod:`ipaddress` only accepts the dotted-decimal form, but the stacks
    that actually fetch a URL (libc resolvers, yt-dlp, ffmpeg, browsers)
    historically also accept a single decimal/hex integer
    (``2130706433`` == ``127.0.0.1``), octal parts (``0177.0.0.1``), hex
    parts (``0x7f.0.0.1``), and short forms (``127.1``). Without this, such
    a literal sails past the :func:`ipaddress` check below and — on a host
    whose own ``getaddrinfo`` also rejects the form — falls through the
    fail-open DNS path as "allowed", even though the fetch layer may still
    interpret it as loopback. Returns the address, or ``None`` when ``host``
    is not a numeric form at all (ordinary DNS names always land here).
    """
    if not host or len(host) > 64:
        return None
    if host.startswith(".") or host.endswith(".") or ".." in host:
        return None
    parts = host.split(".")
    if len(parts) > 4:
        return None
    nums: list[int] = []
    for part in parts:
        if not part or len(part) > 18:
            return None
        try:
            if part[:2].lower() == "0x":
                digits = part[2:]
                if not digits or any(
                    c not in "0123456789abcdefABCDEF" for c in digits
                ):
                    return None
                nums.append(int(digits, 16))
            elif len(part) > 1 and part.startswith("0"):
                # Leading-zero means octal to inet_aton — and "08"/"09" are
                # simply invalid there (not decimal 8/9).
                if any(c not in "01234567" for c in part):
                    return None
                nums.append(int(part, 8))
            elif part.isascii() and part.isdigit():
                nums.append(int(part, 10))
            else:
                return None
        except ValueError:
            return None
    # inet_aton range rules: every part but the last must fit in one byte;
    # the last part fills all remaining bytes (e.g. "127.1" -> 127.0.0.1).
    width = (1,) * (len(nums) - 1) + (5 - len(nums),)
    value = 0
    for num, size in zip(nums, width):
        if num >= 1 << (8 * size):
            return None
        value = (value << (8 * size)) | num
    try:
        return ipaddress.IPv4Address(value)
    except ValueError:
        return None


def is_safe_url(url: str, *, allow_private: bool = True,
                restrict_ports: bool = False) -> bool:
    """True iff ``url`` is an http(s) URL with a host that is not an obvious
    internal / cloud-metadata target.

    Rejects ``file://``, ``ftp://``, bare paths, and anything without a
    network location (the scheme gate). On top of that it applies a MINIMAL
    SSRF guard: a host that is — or resolves to — a loopback, link-local
    (including the ``169.254.169.254`` cloud-metadata address), unspecified,
    or otherwise reserved / multicast address is rejected, so a client who can
    reach ``POST /api/jobs`` cannot make the server fetch its own loopback
    services or the cloud instance-metadata endpoint.

    ``allow_private=False`` also refuses private LAN ranges (10.x, 172.16-31.x,
    192.168.x, 100.64/10): server link jobs pass it, because their download
    goes through a proxy that refuses those at connect time anyway.

    ``restrict_ports=True`` also refuses an explicit port other than the
    download proxy's (80 and 443), which link jobs pass because the proxy
    would refuse it anyway.

    By default NOT blocked: ordinary RFC-1918 private ranges (10.x,
    172.16-31.x, 192.168.x). This server is documented to run on a trusted
    LAN where fetching from a private media server is a legitimate use, so
    blocking those would break the normal case. DNS resolution is best-effort:
    a name that fails to resolve is allowed through (yt-dlp will surface the
    real fetch error) rather than rejected, but a name that DOES resolve to a
    dangerous address is rejected. yt-dlp still follows its own redirects, so
    this gate is a first line of defence, not a complete fix (server link
    jobs add a connect-time proxy, :mod:`core.server.dlproxy`) — keep URL
    jobs on a trusted network. The static page carries the same warning.
    """
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except (ValueError, AttributeError):
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.netloc:
        return False
    try:
        host = parsed.hostname or ""
    except ValueError:
        return False
    if not host:
        return False
    if restrict_ports:
        try:
            port = parsed.port
        except ValueError:
            return False
        if port is not None and port not in dlproxy.ALLOWED_PORTS:
            return False

    # Loopback (127.0.0.0/8, ::1), link-local (169.254/16 incl. the
    # cloud-metadata IP, fe80::/10), unspecified, multicast and reserved
    # addresses are refused; private RFC-1918 ranges are allowed unless the
    # caller passes ``allow_private=False`` (see netguard.address_blocked).
    def _addr_blocked(
        ip: "ipaddress.IPv4Address | ipaddress.IPv6Address",
    ) -> bool:
        return address_blocked(ip, allow_private=allow_private)

    # A literal-IP host: decide directly, no DNS. Besides strict
    # dotted-decimal, also catch legacy inet_aton numeric forms (a fetch
    # stack may treat "2130706433" as 127.0.0.1 even where getaddrinfo
    # does not — see _parse_legacy_ipv4).
    literal = host.strip("[]")
    try:
        ip = ipaddress.ip_address(literal)
    except ValueError:
        ip = None
    if ip is None:
        legacy = _parse_legacy_ipv4(literal)
        if legacy is not None:
            return not _addr_blocked(legacy)
    if ip is not None:
        return not _addr_blocked(ip)

    # A name: resolve best-effort and reject only on a confirmed dangerous
    # address. A resolution failure is allowed through (the fetch layer will
    # report the real error) so transient DNS issues don't block normal URLs.
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return True
    for info in infos:
        sockaddr = info[4]
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if _addr_blocked(resolved):
            return False
    return True


def _rmtree_quiet(path: str) -> None:
    if not path:
        return
    try:
        shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _read_text(path: str) -> str:
    """A small text file's content ("" if unreadable as UTF-8)."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read(4096)
    except UnicodeDecodeError:
        return ""


def _process_start_time(pid: int) -> float:
    """Start time (epoch seconds) of process ``pid``; 0.0 when unknown."""
    try:
        import psutil  # type: ignore[import-not-found] # noqa: PLC0415
        return float(psutil.Process(pid).create_time())
    except Exception:  # noqa: BLE001 - unknown is a valid answer
        return 0.0


def _parse_marker(text: str) -> tuple[int, str, float] | None:
    """``(pid, instance, start time)`` of a marker, or None if it is damaged.

    Strict on purpose: a marker is a file in a shared folder, so anything that
    is not exactly a small JSON object with a plausible process id means
    "unknown owner" (the safe side), never an exception.
    """
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            return None
        pid = data["pid"]
        instance = data["instance"]
        started = data.get("started") or 0
        if (isinstance(pid, bool) or not isinstance(pid, int)
                or not 0 < pid < 2 ** 31 or not isinstance(instance, str)
                or isinstance(started, bool)
                or not isinstance(started, (int, float))):
            return None
        started = float(started)
        return pid, instance, (started if math.isfinite(started) else 0.0)
    except Exception:  # noqa: BLE001 - any damage means "unknown"
        return None


def _read_keep_list(path: str) -> list[str] | None:
    """Legacy basenames or versioned relative paths; None means uncertainty.

    None (missing content, cut short, not UTF-8, not a list, over the size
    limit) must be treated as "protect everything": a truncated list is not
    an empty one. Legacy list entries that are not plain names are ignored;
    versioned receipts require every relative path to be valid.
    """
    record = _read_keep_record(path)
    return record[0] if record is not None and not record[1] else None


def _read_keep_record(path: str) -> tuple[list[str], bool] | None:
    """Read known paths while preserving v2's whole-folder uncertainty."""
    try:
        with open(path, "rb") as f:
            raw = f.read(_KEEP_LIST_MAX_BYTES + 1)
        if len(raw) > _KEEP_LIST_MAX_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
        return None
    if isinstance(data, dict):
        if (type(data.get("version")) is not int or data["version"] not in (1, 2)
                or not isinstance(data.get("paths"), list)
                or (data["version"] == 2 and data.get("uncertain") is not True)):
            return None
        result: list[str] = []
        for name in data["paths"]:
            if not isinstance(name, str) or not name or "\0" in name or os.path.isabs(name) or os.path.splitdrive(name)[0]:
                return None
            parts = name.replace(os.sep, "/").split("/")
            if any(part in ("", ".", "..") for part in parts) or os.path.normcase(parts[-1]) in (os.path.normcase(_JOB_DIR_MARKER), os.path.normcase(_KEEP_FILE)):
                return None
            result.append("/".join(parts))
        return result, data["version"] == 2
    if not isinstance(data, list):
        return None
    return ([n for n in data
            if isinstance(n, str) and n and os.path.basename(n) == n
            and n not in (".", "..", _JOB_DIR_MARKER, _KEEP_FILE)], False)


def _marker_owner_state(text: str) -> str:
    """Who owns a job folder, from its marker: "live", "gone" or "unknown".

    "unknown" is a marker without a readable owner (an older build's empty
    file). "gone" needs proof: the owning process no longer exists (or its
    process id now belongs to a newer process), or it is this process and
    that server is stopped or was dropped. Anything undecidable (no psutil, a
    process that cannot be inspected) counts as "live": a folder is kept
    rather than guessed away.
    """
    parsed = _parse_marker(text)
    if parsed is None:
        return "unknown"
    pid, instance, started = parsed
    if pid == os.getpid():
        owner = _MANAGERS.get(instance)
        return "live" if owner is not None and not owner.stopped else "gone"
    try:
        import psutil  # type: ignore[import-not-found] # noqa: PLC0415
    except ImportError:
        return "live"
    try:
        current = float(psutil.Process(pid).create_time())
    except psutil.NoSuchProcess:
        return "gone"
    except Exception:  # noqa: BLE001 - cannot inspect: never guess
        return "live"
    if started and abs(current - started) > _START_TIME_TOLERANCE_S:
        return "gone"  # the process id was reused by a newer process
    return "live"


# --- outgoing webhooks -------------------------------------------------------

_WEBHOOK_TIMEOUT_S = 10.0
DEFAULT_WEBHOOK_HEADER = "X-Whisper-Webhook-Secret"
# RFC 9110 "token" characters: what an HTTP header name may be made of.
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
# Headers the POST sets itself (or that frame the message): a secret header
# must never replace one of them.
_RESERVED_HEADERS = frozenset({
    "content-type", "content-length", "host", "user-agent", "connection",
    "transfer-encoding", "expect", "upgrade",
})
_WEBHOOK_MAX_RESPONSE_BYTES = 64 * 1024


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse to follow redirects for webhook POSTs.

    The SSRF gate validates the configured URL, not wherever a 30x points
    next, so following a redirect could bounce a public URL into a loopback /
    metadata address. Returning ``None`` makes urllib treat the redirect as
    an unhandled error instead of fetching the new location.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def webhook_payload(job: Job) -> dict[str, Any]:
    """The JSON body POSTed when a job finishes (success or failure).

    Pure: no I/O, so it is unit-testable. Outputs are reported by basename
    only — the webhook consumer does not need (and should not receive) the
    host's internal file paths. ``warnings`` is the same redacted list
    ``GET /api/jobs/<id>`` shows (empty when there is nothing to say; like
    ``error``, the key is always present). ``delivery_id`` is the one
    non-deterministic field: a new random id on every call (one call per POST).
    """
    return {
        "event": ("job.finished" if job.status == STATUS_FINISHED
                  else "job.error"),
        # One fresh id per delivery, so a receiver can drop a duplicate.
        "delivery_id": uuid.uuid4().hex,
        "job_id": job.job_id,
        "status": job.status,
        "source": job.public_source(),
        "language": job.detected_language or job.language,
        "formats": list(job.formats),
        "outputs": [{"fmt": fmt, "name": os.path.basename(p)}
                    for fmt, p in job.outputs],
        "error": job.error,
        "warnings": job.public_warnings(),
        "created_at": job.created_at,
        "finished_at": job.finished_at,
    }


def webhook_secret_header_ok(name: str, secret: str) -> bool:
    """True when ``name: secret`` can go out as a plain HTTP header.

    The name must be a header token and not one the POST sets itself; the
    secret must be printable Latin-1 without control characters (a line
    break would split the header).
    """
    if not webhook_header_name_valid(name):
        return False
    return webhook_secret_valid(secret)


def webhook_header_name_valid(name: str) -> bool:
    """True when ``name`` is a plain header token the POST does not set itself
    (not ``Content-Type``, ``Host`` ...)."""
    return bool(_HEADER_NAME_RE.match(name)) and (
        name.lower() not in _RESERVED_HEADERS)


def webhook_url_is_plain_http(url: str | None) -> bool:
    """True when ``url`` starts with ``http://`` (the secret would travel
    unencrypted)."""
    return (url or "").strip().lower().startswith("http://")


def post_webhook(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = _WEBHOOK_TIMEOUT_S,
    secret: str = "",
    header_name: str = "",
) -> None:
    """POST ``payload`` as JSON to ``url``, gated by the SSRF guard.

    A non-empty ``secret`` is sent as the ``header_name`` header (default
    ``X-Whisper-Webhook-Secret``) so the receiver can tell the call is ours.
    The secret is never logged. A secret or header name that is not valid
    in an HTTP header is refused before any connection is made, with a log
    line that does not repeat it (http.client's own error would).

    Reuses :func:`is_safe_url` — the same loopback / link-local /
    cloud-metadata / reserved-address refusal the inbound URL-job path
    applies — so a webhook cannot be pointed at the host's own loopback
    services or the cloud instance-metadata endpoint. Redirects are not
    followed (see :class:`_NoRedirectHandler`). The address the host name
    resolves to is checked again at connect time, on the addresses actually
    connected to (see :mod:`core.server.netguard`), so a name that answered
    harmlessly to the first check and points at a loopback / link-local
    address a moment later (DNS rebinding) is still refused. Private LAN
    addresses stay allowed: a receiver on the local network is a normal use.
    An unsafe URL is logged and skipped; transport errors propagate to the
    caller, which in production is the fire-and-forget sender that logs and
    drops them.
    """
    if not is_safe_url(url):
        logger.warning("server: refusing webhook POST to unsafe URL %s",
                       redact_url(url))
        return
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": f"WhisperTranscriberSuite/{__version__}",
    }
    if secret:
        name = header_name or DEFAULT_WEBHOOK_HEADER
        if not webhook_secret_header_ok(name, secret):
            logger.warning(
                "server: webhook not sent: the webhook secret or header "
                "name cannot be used in an HTTP header")
            return
        headers[name] = secret
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST", headers=headers)
    # An empty ProxyHandler replaces the default one that reads HTTP(S)_PROXY:
    # through a proxy the check would only see the proxy's address, and the
    # proxy would resolve the real target itself.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirectHandler,
        GuardedHTTPHandler, GuardedHTTPSHandler)
    with opener.open(request, timeout=timeout) as response:
        # Bounded read so a hostile endpoint can't stream forever.
        response.read(_WEBHOOK_MAX_RESPONSE_BYTES)

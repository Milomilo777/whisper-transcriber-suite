"""Transcription worker lifecycle.

Each worker is a long-lived subprocess of ``python -m core.worker`` (or
``<exe> --worker`` when frozen). The service owns spawning, restarting, and
draining stdout into the App's queue.
"""
from __future__ import annotations

import errno
import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass
from queue import Empty
from typing import TYPE_CHECKING, Any, Literal

from app import desktop_alert
from app.domain.log_line import LogLine, about_file, for_details, for_person
from app.domain.task_outputs import is_sidecar_json, pick_transcript_json, task_transcript_json
from core import distribution, task_settings
from core._errors import OPEN_KEPT_TEXT, OUT_OF_MEMORY_NOTE, START_MEMORY_MESSAGES, kept_text_note
from core._proc import WORKER_STOP_EXIT_CODE, new_session_kwargs, python_command
from core._proc import stop_transcription_tree as kill_process_tree
from core.history import WaitingJobUnavailable
from core.speed_meter import apply_final_speed, apply_live_speed, reset_speed
from core.task import (
    NO_SPEECH_NOTE, TranscriptionTask, input_identities, relocate_task, source_growing, source_unchanged,
    task_output_stem, task_run_options,
)
from core.media_audio import audio_ordinal
from core.paths import SOURCE_CHANGED, SOURCE_GROWING, same_existing_file
from core.translate_task import TRANSLATED_SUFFIX

from app.i18n import N_, _, display, ngettext, plain, translate
from app.offline_text import shown_error

if TYPE_CHECKING:
    import tkinter as tk

    from app.app import App
    from app.dialogs.model_loading import ModelLoadingDialog


logger = logging.getLogger(__name__)


def _apply_done_metadata(task: Any, event: dict[str, Any]) -> None:
    """Optional worker numbers must not prevent either completion path."""
    hint = event.get("empty_hint")
    task.empty_hint = ""
    if (event.get("task_id") and event["task_id"] == getattr(task, "task_id", "")
            and event.get("no_speech") is True and not event.get("cancelled")
            and not getattr(task, "cancelled", False) and not getattr(task, "resume", False)
            and not getattr(task, "missing_parts", 0)
            and hint in ("silent_audio", "no_speech_detected", "no_text")):
        task.empty_hint = hint
    task.speaker_labels_failed = bool(event.get("speaker_labels_failed"))
    task.transcript_stamp = event.get("transcript_stamp")
    if event.get("pdf_parts") != len(getattr(task, "_pdf_parts", [])):
        task._pdf_parts = []
    task._export_proof = event.get("output_receipt")
    task.speaker_labels_missing = bool(event.get("speaker_labels_missing"))
    counts = event.get("speaker_shortfall")
    task.speaker_shortfall = (tuple(counts) if isinstance(counts, (tuple, list)) and len(counts) == 2
                              and all(isinstance(n, int) for n in counts) else None)
    track = audio_ordinal(event.get("audio_track"))
    if track is not None:
        task.audio_track = track
    try:
        count = int(event.get("word_count") or 0)
        # History binds counts as signed 64-bit SQLite integers.
        task.word_count = count if 0 <= count < (1 << 63) else 0
    except (TypeError, ValueError, OverflowError):
        task.word_count = 0
    try:
        duration = float(event.get("audio_duration") or 0.0)
        task.audio_duration = duration if math.isfinite(duration) and duration >= 0.0 else 0.0
    except (TypeError, ValueError, OverflowError):
        task.audio_duration = 0.0
    try:
        apply_final_speed(task, event)
    except Exception:  # noqa: BLE001 - optional metadata cannot withhold saved work
        logger.exception("Could not remember final speed; finishing saved task")


def _finished_note(task: Any) -> str:
    missing = getattr(task, "missing_parts", 0)
    gaps = f" The downloaded recording lacks {missing} part(s)." if missing else ""
    if getattr(task, "no_speech", False):
        return NO_SPEECH_NOTE + gaps
    note = (str(getattr(task, "recovery_note", "") or "") + gaps).strip()
    if getattr(task, "speaker_labels_failed", False) or getattr(task, "speaker_labels_missing", False):
        return (note + " Transcript saved without speaker labels.").strip()
    return note


def _remember_failure_clue(
    task: Any, worker: dict[str, Any], *, event: dict[str, Any] | None = None,
    site: str | None = None, exit_code: Any = 0, pid: int | None = None,
) -> None:
    """Record only closed codes; a telemetry failure must never break task handling."""
    try:
        from core.failure_clue import parent_clue, sanitise_clue
        observed_event = {**worker.get("run_context", {}), **(event or {})}
        if site and site.startswith("parent."):
            clue = parent_clue(site, device=worker.get("device", "unknown"),
                               exit_code=exit_code, pid=pid, event=observed_event)
        else:
            data = observed_event
            if site:
                data["failure_site"] = site
            if site != "worker.model" and data.get("device") in (None, ""):
                data["device"] = worker.get("device") or "unknown"
            clue = sanitise_clue(data)
        task.failure_clue = clue
    except Exception:  # noqa: BLE001
        logger.debug("Could not remember failure clue", exc_info=True)
    try:
        raw = (event or {}).get("diag")
        if raw:
            from core import diagnostic
            record = diagnostic.sanitise(raw)
            if record["cls"]:
                task.failure_diag = record
    except Exception:  # noqa: BLE001 - a report must never break task handling
        logger.debug("Could not remember the diagnostic record", exc_info=True)

# Worker events that carry no result: a copy arriving after its worker left app.workers is
# expected (see _poll_once) and is only logged at debug level.
_LATE_EVENTS = frozenset({"heartbeat", "worker_exit"})

#: How many consecutive 500-ms dispatch ticks a task's history insert may
#: fail before the task runs without a history row (see dispatch_waiting).
#: Transient SQLite locks (antivirus scanning history.db) clear in seconds,
#: so ~30 s of sustained failure means a genuinely broken DB/disk. The
#: transcript does not need the row, so the job must not wait for it.
_MAX_HISTORY_INSERT_ATTEMPTS = 60


def output_formats_for(
    task: Any, configured: Any, *, project: dict[str, Any] | None = None,
) -> list[str]:
    """Resolve the desktop selection, folder override and required subtitles.

    Pass the project read during preflight, or {} on the UI thread to
    defer that read to the background check or dispatch thread.
    """
    formats = (
        distribution.filter_output_formats(list(getattr(task, "output_formats", None) or []))
        or distribution.filter_output_formats(list(configured or []))
        or ["srt", "json"]
    )
    if (getattr(task, "file_path", None) and not getattr(task, "comparison_source", None)
            and not getattr(task, "preserve_existing_run", False)
            and not getattr(task, "retry_output_id", "")):
        if project is None:
            from core.config import load_project_overrides
            project = load_project_overrides(task.file_path)
        selected = project.get("output_formats")
        if isinstance(selected, list):
            # A shared folder may select ordinary indexed writers, never
            # enable a special fixed-name export that can replace a file.
            from core.writers import WRITERS
            allowed = WRITERS.keys() | {"docx", "pdf"}
            formats = list(dict.fromkeys(
                fmt for fmt in selected if isinstance(fmt, str) and fmt in allowed
            )) or formats
    if (
        getattr(getattr(task, "source_download", None), "make_subbed_video", False)
        and "srt" not in formats
    ):
        formats.append("srt")
    return formats


# History note for a job stopped because its transcription process stopped
# responding (no progress or heartbeat for too long) and was restarted.
HUNG_WORKER_NOTE = "Stopped because the transcription stopped responding; try the file again"

# Longest worker message kept as a failure reason (a traceback tail can be long).
_REASON_MAX_CHARS = 300
_WORKER_LINE_MAX_CHARS = 1 << 20

# Python's multiprocessing resource tracker (a child of the worker) prints this
# when the worker was killed before it could release a semaphore. It says
# nothing the user can act on, so it goes to the app log, not the window.
# Matches both lines of the warning (the message and the quoted source line).
_BENIGN_WORKER_NOISE = ("resource_tracker: There appear to be",)


_FOLDER_ANSWER_S = 2.0
_silent_folders: dict[str, threading.Thread] = {}


def _folders_answer(task: Any) -> bool:
    """False when the folder of the recording or of its files does not answer, as on a dead network share.

    Asked before the Tk thread reads there: such a read returns only when the share does.
    """
    from core._threads import safe_thread

    def look(folder: str) -> None:
        try:
            with os.scandir(folder) as entries:
                next(entries, None)
        except OSError:
            pass  # an answer too; the caller meets the same error

    paths = [getattr(task, "file_path", None), *(getattr(task, "output_paths", None) or ())]
    for folder in dict.fromkeys(os.path.dirname(os.path.abspath(p)) for p in paths if isinstance(p, str) and p):
        thread = _silent_folders.pop(folder, None)
        if thread is None or not thread.is_alive():
            thread = safe_thread(look, args=(folder,), name="folder-answer")
            thread.join(_FOLDER_ANSWER_S)
        if thread.is_alive():
            _silent_folders[folder] = thread
            logger.warning("A folder does not answer; its files are not checked")
            return False
    return True


def is_benign_worker_noise(message: object) -> bool:
    text = str(message or "")
    return any(marker in text for marker in _BENIGN_WORKER_NOISE)


def _short_message(message: object) -> str:
    """``message`` on one line, cut to ``_REASON_MAX_CHARS``."""
    text = " ".join(str(message or "").split())
    if len(text) > _REASON_MAX_CHARS:
        text = text[: _REASON_MAX_CHARS - 1] + "…"
    return text


def _worker_memory_note(text: object) -> bool:
    # The worker keeps the original OS or thread error in parentheses for diagnostics.
    return isinstance(text, str) and (text == OUT_OF_MEMORY_NOTE or text.startswith(OUT_OF_MEMORY_NOTE + " ("))


def failure_reason(file_path: str, message: object) -> str:
    """Why a job failed, in plain words, for the line under its Queue row.

    A file without a media extension is named as unreadable (the worker's own
    message is decoder jargon); anything else keeps the worker's message.
    """
    from core.watcher import is_media_file

    text = _short_message(message)
    if _worker_memory_note(text):
        return OUT_OF_MEMORY_NOTE
    if message == _("File not found: check the path, or click Browse files..."):
        return str(message)
    disk = rf"\[(?:Errno (?:{errno.ENOSPC}|{errno.EDQUOT})|WinError (?:112|39))\]"
    if re.match(r"(?:All output writers failed; last error: \w+: |Some output writers failed: \w+: )?" + disk, text):
        detail, kept, path = str(message).rpartition(" Recovery data: ")
        if detail.endswith(OPEN_KEPT_TEXT):
            kept = " " + OPEN_KEPT_TEXT + kept
        return _("Not enough free disk space for this text.") + (kept + path if kept else "")
    if text in ("The selected file changed. Choose it again.", SOURCE_CHANGED,
                "The selected recording changed. Choose it again.",
                "The recording changed during audio preparation. Start a new transcription.",
                "The recording changed during transcription."):
        return _("The selected file changed. Choose it again.")
    if text == SOURCE_GROWING:
        return _("This file is not complete yet. Try again later.")
    if text == "The repaired audio changed. Repair the recording again.":
        return _("The repaired audio changed. Repair the recording again.")
    name = os.path.basename(file_path or "")
    denied = f"[Errno 13] Permission denied: {file_path!r}"
    if name and sys.platform == "darwin" and str(message) in (
            denied, f"[Errno 1] Operation not permitted: {file_path!r}"):
        return (_("{name} could not be read as audio or video.", name=name) + " "
                + _("Allow access in System Settings, Privacy & Security, Files and Folders."))
    if name and str(message) == denied:
        return _("{name} could not be read as audio or video.", name=name)
    if name and not is_media_file(file_path):
        return _("{name} could not be read as audio or video.", name=name)
    if text == "The smaller model changed. Choose Retry with a smaller model again.":
        return _("The smaller model changed. Choose Retry with a smaller model again.")
    if text == "A part of the app is missing or blocked, perhaps by an antivirus. Install the app again.":
        return _("A part of the app is missing or blocked, perhaps by an antivirus. Install the app again.")
    if text == "Saved progress belongs to a different or unknown run.":
        return _("Saved progress belongs to a different or unknown run.")
    return _("Transcription failed: {message}", message=shown_error(text)) if text else ""


def copy_lock_notice(path: str) -> str:
    if sys.platform == "win32":
        # A copy can reserve its final size and deny readers until the last write.
        from _winapi import CloseHandle, CreateFile, FILE_GENERIC_READ
        try:
            CloseHandle(CreateFile(path, FILE_GENERIC_READ, 7, 0, 3, 0, 0))
        except OSError as exc:
            if getattr(exc, "winerror", None) in (32, 33):
                return _("This file is in use. Wait for copying to finish and try again.")
    return ""


def changed_source_text(task: Any) -> str:
    """For a chosen recording that is not the same any more, or not there: its drive was unplugged."""
    if not os.path.isfile(task.file_path):
        return _("File not found: check the path, or click Browse files...")
    if notice := copy_lock_notice(task.file_path):
        return notice
    return failure_reason(task.file_path, SOURCE_GROWING if source_growing(task) else SOURCE_CHANGED)


# Engines that send the audio to a web service (core.backends): they report no device.
CLOUD_BACKENDS = frozenset({"cloud_stt", "google_cloud_stt", "scribe"})


def speech_server_refusal(task: TranscriptionTask, config: dict[str, Any]) -> str:
    from core.backends.lan_speech import refusal

    return refusal(task, {**config, **(task.task_settings or {})})


def _task_loader(task: Any) -> tuple[str, bool]:
    return getattr(task, "sample_model", ""), bool(getattr(task, "lan_host", ""))


def _worker_loader(worker: dict[str, Any]) -> tuple[str, bool]:
    return worker.get("sample_model") or "", bool(worker.get("lan_worker"))

# Closed failure codes indicating the worker ran out of RAM or GPU VRAM.
MEMORY_FAILURE_CODES = frozenset({
    "worker_os_memory_exhausted",
    "ct2_bad_alloc",
    "ct2_cpu_oom",
    "blas_alloc_failed",
    "ort_bad_alloc",
    "numpy_alloc_failed",
    "cuda_out_of_memory",
})


def _memory_clue(clue: Mapping[str, Any]) -> bool:
    code = clue.get("observed_code")
    if clue.get("exception_family") == "MemoryError" or (isinstance(code, str) and code in MEMORY_FAILURE_CODES):
        return True
    message = clue.get("message")
    return clue.get("event") == "startup_error" and (
        _worker_memory_note(message) or message in START_MEMORY_MESSAGES
    )


def is_memory_failure(task: Any) -> bool:
    """True when ``task`` failed due to running out of memory (RAM or VRAM)."""
    if getattr(task, "status", "") != "error":
        return False
    clue = getattr(task, "failure_clue", None)
    if isinstance(clue, Mapping) and _memory_clue(clue):
        return True
    return getattr(task, "error_reason", "") == OUT_OF_MEMORY_NOTE


@dataclass(frozen=True)
class SmallerModelRetryPlan:
    """Plan for retrying a memory-failed job with a smaller Whisper model."""

    backend: str
    smaller_model: str
    model_name: str


def plan_smaller_model_retry(
    task: TranscriptionTask, config: dict[str, Any],
) -> SmallerModelRetryPlan | None:
    """Choose a smaller model using the engine and model that actually failed."""
    from core.backends.availability import normalise_engine
    from core.hardware import smaller_model_for
    from core.model_manager import catalog_resolve_entry, model_downloaded

    backend = normalise_engine(config.get("transcribe_backend"))
    if (
        not is_memory_failure(task)
        or backend not in ("faster_whisper", "mlx_whisper")
        or backend != getattr(task, "failed_backend", "")
    ):
        return None
    # Use the size of the model rather than free host RAM: a CUDA failure
    # may have exhausted VRAM while plenty of host RAM is still available.
    translating = getattr(task, "whisper_task", "") == "translate"
    smaller = smaller_model_for(getattr(task, "failed_model", ""), translate=translating)
    # Follow the same size and language ladder, keeping the original fallback.
    candidate = smaller
    while candidate and not model_downloaded(config, candidate):
        candidate = smaller_model_for(candidate, translate=translating)
    smaller = candidate or smaller
    entry = catalog_resolve_entry(config, smaller) if smaller else None
    if smaller is None or entry is None:
        return None
    return SmallerModelRetryPlan(backend, smaller, entry["name"])


def prepare_smaller_model_retry_task(
    failed_task: TranscriptionTask, plan: SmallerModelRetryPlan,
) -> TranscriptionTask:
    """Build a fresh task with its own output stem and a worker-side checkpoint guard."""
    from uuid import uuid4

    # Copy the live selection directly. The History round trip would write
    # and re-read the marks sidecar on the UI thread, even for ordinary jobs.
    new_task = relocate_task(failed_task, failed_task.file_path)
    new_task.preserve_existing_run = failed_task.preserve_existing_run
    new_task.comparison_source = failed_task.comparison_source
    new_task.source_identity = failed_task.source_identity
    new_task.source_digest = failed_task.source_digest
    new_task.source_sample = getattr(failed_task, "source_sample", "")
    new_task.repair_name = failed_task.repair_name
    new_task.repair_identity = failed_task.repair_identity
    new_task.repair_digest = failed_task.repair_digest
    new_task.missing_parts = getattr(failed_task, "missing_parts", 0)
    new_task.download_id = getattr(failed_task, "download_id", 0)
    new_task.live_marks = list(failed_task.live_marks)
    new_task.open_when_done = failed_task.open_when_done
    new_task.retry_output_id = uuid4().hex[:12]
    new_task.retry_model = (plan.backend, plan.model_name)
    new_task.retry_checkpoint_id = (
        failed_task.resume_checkpoint_id or failed_task.resume_from_checkpoint
    )
    new_task.retry_checkpoint_owner = failed_task.run_id
    return new_task


def drop_download_request(app: Any, download_id: int) -> None:
    db = getattr(app, "history", None)
    if download_id and db is not None and hasattr(db, "set_transcript_pending"):
        try:
            db.set_transcript_pending(download_id, False)
        except Exception:
            logger.exception("Could not retire the download request")


def _user_cancelled(task: Any) -> bool:
    """True when the user cancelled this task (App.cancel sets both fields).

    A failure that follows such a Cancel must not turn it into an error.
    """
    return bool(getattr(task, "cancelled", False)) and getattr(task, "status", None) in ("cancelling", "cancelled")


def _mark_stopped_early(task: Any) -> None:
    """Give a job ended by a worker teardown a reason when it has none yet."""
    if not getattr(task, "error_reason", ""):
        task.error_reason = _("The transcription stopped before it finished; try the file again.")


def keep_unused_resume(task: Any) -> None:
    """A Resume that ended before any worker took it has used nothing of what it was to
    continue: its row offers Resume again (the row it replaced is gone from the list)."""
    if getattr(task, "resume", False) and not getattr(task, "resume_checkpoint_id", ""):
        task.resume_checkpoint_id = getattr(task, "resume_from_checkpoint", "")
        task.resume_legacy_digest = getattr(task, "resume_offer_token", "")
        if task.status == "cancelled":
            _restore_resume_draft(task)


def _missing_recording(task: Any, event: Mapping[str, Any]) -> bool:
    if _resume_source_missing(task):
        return True
    if event.get("observed_code") != "file_not_found":
        return False
    site = event.get("failure_site")
    # Language detection can lose either the recording or the model.
    return site in ("worker.prepare", "worker.decode") or (
        site == "worker.language" and not os.path.isfile(task.file_path))


def _resume_source_missing(task: Any) -> bool:
    """True for a Resume whose recording cannot be reached now (a moved file, an unplugged drive)."""
    return bool(getattr(task, "resume", False)) and not os.path.isfile(task.file_path)


def bring_back_replaced(app: Any, task: Any, *, beside: bool = False) -> bool:
    """Put the row that ``task`` replaced back in its place (``beside=True``: above it) when
    ``task`` ends before any worker took it: only that row can resume its saved progress."""
    old, task.replaced_task = getattr(task, "replaced_task", None), None
    if old is None or task not in app.queue or old in app.queue:
        return False
    # A borrowed waiting row belongs to the predecessor again.
    if getattr(old, "waiting_history_id", 0) and old.waiting_history_id == task.waiting_history_id:
        task.waiting_history_id = task.history_id = 0
    place = app.queue.index(task)
    app.queue[place:place if beside else place + 1] = [old]
    return True


def _restore_resume_draft(task: Any) -> None:
    """Keep the previous reader's lines if Resume failed before extending them."""
    saved = getattr(task, "resume_draft", None)
    if saved is None:
        return
    task.resume_draft = None
    progress, cues = saved
    if task.status in ("error", "cancelled"):
        task.progress = max(task.progress, progress)
        if len(getattr(task, "draft_cues", ())) > len(cues):
            return
        task.draft_cues = cues


def _adopt_waiting_row(task: Any) -> bool:
    """Use the queued row to settle a dispatched job that could not record its start."""
    if not getattr(task, "history_id", 0) and getattr(task, "waiting_history_id", 0):
        task.history_id, task.waiting_history_id = task.waiting_history_id, 0
        return True
    return False


def _end_unstarted(app: Any, task: Any) -> None:
    """What a job that failed while it waited leaves behind: its own Resume, or the row it replaced."""
    keep_unused_resume(task)
    _restore_resume_draft(task)
    if not getattr(task, "resume", False):
        bring_back_replaced(app, task, beside=True)
    if (row_id := getattr(task, "waiting_history_id", 0)) and app.history is not None:
        try:
            app.history.finish_transcription(
                row_id, status="error", error=getattr(task, "error_reason", ""), waiting_path=task.file_path,
            )
            task.waiting_history_id = task.history_id = 0
        except Exception:
            logger.warning("Could not retire rejected waiting job", exc_info=True)
    if getattr(task, "source_download", None) is not None:
        app._release_waiting_download(task)


def _processor_error(task: Any, code: object) -> str:
    if task.failed_backend == "whisper_cpp" and code in (-4, 132, 0xC000001D, -1073741795):
        return _("whisper.cpp cannot run on this processor. Use Faster-Whisper.")
    return ""


def _exit_reason(event: dict[str, Any], *, starting: bool = False) -> str:
    code = event.get("return_code")
    label = str(code)
    if type(code) is int:
        if sys.platform == "win32" and -(1 << 31) <= code <= 0xFFFFFFFF:
            status = code & 0xFFFFFFFF
            if 0x80000000 <= status < 0xE0000000:
                label = f"{code}, 0x{status:08X}"
            if status in (0xC0000135, 0xC0000139, 0xC0000142):
                return _("The engine could not start ({code}). Repair the installation and try again.", code=label)
            if status == 0xC0000005 and event.get("_gpu_loading"):
                return _("The engine stopped while loading ({code}). Try the CPU.", code=label)
        elif sys.platform != "win32" and code < 0:
            import signal
            try:
                name = signal.Signals(-code).name
            except ValueError:
                pass
            else:
                return _("The engine stopped ({signal}, {number}). Try again.", signal=name, number=-code)
    if starting and label == str(code):
        return _("The transcription engine or model could not start; try the file again.")
    return _("The transcription stopped unexpectedly (exit code {code}); try the file again.", code=label)


def _startup_failure(worker: dict[str, Any], event: dict[str, Any]) -> tuple[bool, str]:
    processor = ""
    if worker.get("spawn_backend") == "whisper_cpp":
        from core.backends.whisper_cpp import PROCESSOR_ERROR
        if event.get("message") == PROCESSOR_ERROR:
            event["return_code"] = 0xC000001D
            processor = _("whisper.cpp cannot run on this processor. Use Faster-Whisper.")
    memory = _memory_clue(event)
    task = worker.get("task")
    if (memory or processor) and getattr(task, "status", "") == "running":
        mark_load_failed(task, {"worker": worker, "event": event})
    elif task is not None:
        _remember_failure_clue(task, worker, event=event, site="worker.model")
    return memory, processor


def mark_load_failed(task: Any, failure: dict[str, Any]) -> None:
    """End ``task`` as failed: the worker of :attr:`TranscriptionService.load_failure` died while
    it loaded the model."""
    worker, event = failure["worker"], failure["event"]
    task.status = "error"
    task.end_time = time.time()
    task.failed_model = str(worker.get("model_name") or "")
    task.failed_backend = str(worker.get("spawn_backend") or "")
    died = event.get("event") == "worker_exit"
    _remember_failure_clue(task, worker, event=event, exit_code=event.get("return_code", 0),
                           site="parent.worker_exit" if died else "worker.model")
    task.error_reason = _processor_error(task, event.get("return_code")) or (
        _exit_reason(event, starting=True) if died else _("The transcription engine or model could not start; try the file again.")
    )
    if is_memory_failure(task) or _memory_clue(event):
        task.error_reason = OUT_OF_MEMORY_NOTE
    keep_unused_resume(task)


def _name_kept_text(task: Any) -> None:
    """Say where the finished text of a failed job is, when no checkpoint offers it."""
    path = getattr(task, "kept_text", "")
    if getattr(task, "status", None) not in ("error", "cancelled") or not path or not os.path.isfile(path):
        return
    for field in ("error_reason", "recovery_note"):
        text = str(getattr(task, field, "") or "")
        if path not in text:
            setattr(task, field, f"{text} {kept_text_note(path)}".strip())


APP_STOP_NOTE = "The app stopped the transcription worker."


# Extraction scans app only. Keep this message identical to core.task.RESUME_REFUSED.
_RESUME_REFUSED = N_("The saved checkpoint could not be resumed with these settings. "
                     "Choose Re-run to start again.")


def display_resume_refusal(reason: str) -> str:
    """The worker reason may already have a translated failure prefix. Keep history intact."""
    if _RESUME_REFUSED in reason:
        return reason.replace(_RESUME_REFUSED, translate(_RESUME_REFUSED))
    if _RESUME_REFUSED in (logical := plain(reason)):  # Linux: shaped, so its full stop has moved
        return display(logical.replace(_RESUME_REFUSED, plain(translate(_RESUME_REFUSED))), logical=True)
    return reason


def _lan_update(app: Any, worker: dict[str, Any], event: dict[str, Any]) -> None:
    from core import lan_pair

    task = worker["task"]
    if not task.lan_host or task.cancelled or task.lan_epoch != vars(app).get("_lan_epoch", 0):
        return
    old = vars(app).get("_lan_code", "")
    try:
        model = lan_pair._model(event["lan_model"])
        worker["model_name"] = task.lan_model = model
        updated = lan_pair.refresh_target(old, event["lan_address"], model)
    except (KeyError, TypeError, ValueError, OSError):
        app.log(for_person(_("Could not save your choice."), problem=True))
        return
    if updated:
        for row in app.queue:
            if row.status == "waiting" and row.lan_epoch == task.lan_epoch and row.lan_code == old:
                row.lan_code, row.lan_model = updated.code, updated.model
        app._lan_refresh(updated)


def _failed_line(task: Any, log_text: str) -> LogLine:
    """The log line of a job that failed: its file and the reason its Queue row gives."""
    reason = str(getattr(task, "error_reason", "") or "")
    shown = display_resume_refusal(translate(reason)) if reason else _("Failed.")
    if getattr(task, "lan_host", ""):
        from core.backends.lan_speech import safe_reason
        task.error_reason = safe_reason(reason)
        return for_person(task.error_reason, problem=True)
    line = for_person(
        about_file(str(getattr(task, "file_path", "") or ""), shown),
        detail=log_text, problem=True, path=str(getattr(task, "file_path", "") or ""))
    line.shown = display_resume_refusal(line.shown)
    return line


def _mark_stopped_by_app(task: Any) -> None:
    task.status = "cancelled"
    task.cancelled = True
    task.recovery_note = APP_STOP_NOTE


def _respell(path: str, form: Literal["NFC", "NFD"] | None) -> str:
    """*path* with only its file name put in Unicode *form* (the folder is kept exactly)."""
    if form is None:
        return path
    folder, name = os.path.split(path)
    return os.path.join(folder, unicodedata.normalize(form, name))


def _path_exists(path: str) -> bool:
    return os.path.exists(path)


def _same_file(a: str, b: str) -> bool:
    """True when both paths are the same physical file (stat identity); False on any error."""
    try:
        return same_existing_file(a, b)
    except OSError:
        return False


def _may_alias(a: str, b: str) -> bool:
    """A possible competing writer must veto recovery even with unknown IDs."""
    try:
        return os.path.samefile(a, b)
    except FileNotFoundError:
        return False


def _same_set(first: list[str], second: list[str]) -> bool:
    """True when two output sets are the same physical files (one volume, two spellings)."""
    for a, b in zip(first, second):
        a_there, b_there = _path_exists(a), _path_exists(b)
        if a_there != b_there or (a_there and not _same_file(a, b)):
            return False
    return True


def _writer_input_stems(output_stem: str) -> list[tuple[str, str]]:
    """Invert one writer suffix/index step, without stripping literal input names recursively."""
    bases = [(output_stem, "")]
    match = re.search(r" \(([1-9][0-9]{0,4})\)$", output_stem)
    if match and int(match.group(1)) <= 10000:
        bases.append((output_stem[:match.start()], match.group(0)))
    candidates: list[tuple[str, str]] = []
    for base, index in bases:
        candidates.append((base, base + index))
        if base.casefold().endswith(TRANSLATED_SUFFIX.casefold()):
            origin = base[:-len(TRANSLATED_SUFFIX)]
            candidates.append((origin, origin + TRANSLATED_SUFFIX + index))
    return candidates


def _existing_output_indices(paths: list[str], source: str | None) -> tuple[list[int], set[int]]:
    """Recognised writer indices, including sets beyond a deleted earlier set."""
    from core.watcher import is_media_file

    folders: dict[str, list[tuple[re.Pattern[str], str]]] = {}
    stem_patterns: set[str] = set()
    for path in paths:
        folder, name = os.path.split(path)
        stem, ext = os.path.splitext(unicodedata.normalize("NFC", os.path.normcase(name)))
        stem_pattern = re.escape(stem) + r"(?: \(([1-9][0-9]{0,4})\))?"
        stem_patterns.add(stem_pattern)
        # Ancestors can own a literal numbered/translated input's unindexed outputs.
        # This is only a scan prefilter; ownership is checked per candidate below.
        stem_patterns.update(re.escape(origin) for origin, _ in _writer_input_stems(stem))
        pattern = re.compile(
            stem_pattern + re.escape(ext), re.IGNORECASE,
        )
        folders.setdefault(folder or ".", []).append((pattern, path))
    if source:
        name = unicodedata.normalize("NFC", os.path.normcase(os.path.basename(source)))
        stem_patterns.add(re.escape(os.path.splitext(name)[0]))
    neighbour_patterns = [re.compile(pattern, re.IGNORECASE) for pattern in stem_patterns]
    indices: set[int] = set()
    neighbours: dict[tuple[str, str], list[str]] = {}
    def stem_key(stem_path: str) -> tuple[str, str]:
        # Only a lookup prefilter: native file identity decides case aliases below.
        folder, name = os.path.split(os.path.abspath(stem_path))
        return unicodedata.normalize("NFC", folder).casefold(), unicodedata.normalize("NFC", name).casefold()
    source_key = os.path.abspath(source) if source else None
    source_ext = os.path.splitext(source)[1].lower() if source else None
    for folder, patterns in folders.items():
        with os.scandir(folder) as entries:
            for entry in entries:
                name = unicodedata.normalize("NFC", os.path.normcase(entry.name))
                for pattern, expected_path in patterns:
                    match = pattern.fullmatch(name)
                    if match:
                        index = int(match.group(1) or 0)
                        if index <= 10000:  # Same final index the writer can claim.
                            candidate = _indexed_path(expected_path, index)
                            if os.path.basename(candidate) != entry.name:
                                try:
                                    if not same_existing_file(candidate, entry.path):
                                        continue
                                except FileNotFoundError:
                                    continue
                            indices.add(index)
                if (source
                        and (is_media_file(entry.name) or os.path.splitext(entry.name)[1].lower() == source_ext)
                        and any(pattern.fullmatch(os.path.splitext(name)[0]) for pattern in neighbour_patterns)):
                    if (os.path.abspath(entry.path) != source_key
                            and entry.is_file() and not _same_file(entry.path, source)):
                        key = stem_key(os.path.splitext(entry.path)[0])
                        neighbours.setdefault(key, []).append(entry.path)
    def has_neighbour(stem_path: str) -> bool:
        for other in neighbours.get(stem_key(stem_path), []):
            if os.path.abspath(os.path.splitext(other)[0]) == os.path.abspath(stem_path):
                return True
            if _may_alias(stem_path + os.path.splitext(other)[1], other):
                return True
        return False
    common = {os.path.splitext(p)[0] for p in paths}
    if source:
        common.add(os.path.splitext(source)[0])
    if any(has_neighbour(stem) for stem in common):
        return sorted(indices), set(indices)
    conflicts: set[int] = set()
    for index in indices:
        for path in paths:
            candidate = _indexed_path(path, index)
            stem, ext = os.path.splitext(candidate)
            for origin, rendered in _writer_input_stems(stem):
                if has_neighbour(origin) and (
                    rendered == stem or _may_alias(rendered + ext, candidate)
                ):
                    conflicts.add(index)
                    break
            if index in conflicts:
                break
    return sorted(indices), conflicts


def _newest_output_set(
    paths: list[str], source: str | None = None, *, not_before: float | None = None,
    previous_outputs: tuple[str, ...] = (),
) -> list[str]:
    """Identify a recoverable output set from the expected filename plan.

    The writer keeps earlier files and uses one shared index across formats.
    It reuses deleted index slots, so index order alone does not identify a run.

    NTFS and ext4 keep NFC and NFD file names apart. Only the file name is re-spelled
    (the folder is never changed) and ONE spelling is used for every format. An alternate
    spelling is used only when no DISTINCT source file with that spelling sits next to
    *source* (it would own those outputs). Spellings that are the same physical files
    (macOS) count once. If two different spellings both have files the set is
    ambiguous: an empty list is returned so the caller records a failure rather than a
    wrong transcript. The legacy fallback returns *paths* unchanged when none
    of the plain names exists.
    With a run timestamp, all recognised indices are considered, including gaps.
    Files seen before dispatch cannot identify a fresh set. Exactly one remaining
    set may have recent activity. A partial or ambiguous fresh set must not fall
    back to a different run's complete files. Without a timestamp, the legacy
    contiguous-index fallback is retained.
    """
    if not_before is not None and (
        not math.isfinite(not_before)
        or len({os.path.normcase(p) for p in paths}) != len(paths)
    ):
        return []
    not_after = time.time() + 2.0 if not_before is not None else None
    forms: list[Literal["NFC", "NFD"] | None] = [None, "NFC", "NFD"]
    spellings: list[list[str]] = []
    for form in forms:
        if form is not None and source is not None:
            alt_source = _respell(source, form)
            if alt_source != source and _path_exists(alt_source)                     and not _same_file(alt_source, source):
                continue  # a different source file owns that spelling
        spelled = [_respell(p, form) for p in paths]
        if spelled not in spellings:
            spellings.append(spelled)
    found: list[tuple[int, list[str]]] = []
    for spelled in spellings:
        if not_before is not None:
            indices, conflicts = _existing_output_indices(spelled, source)
            fresh: tuple[int, list[str]] | None = None
            for index in indices:
                candidate = [_indexed_path(p, index) for p in spelled]
                if any(path == old or _may_alias(path, old)
                       for path in candidate for old in previous_outputs):
                    continue
                active = False
                for path in candidate:
                    try:
                        stamp = os.path.getmtime(path)
                        if not math.isfinite(stamp) or (not_after is not None and stamp > not_after):
                            return []
                        if stamp >= not_before:
                            active = True
                    except FileNotFoundError:
                        continue
                if active:
                    if index in conflicts:
                        return []  # Another input can own this same output namespace.
                    if fresh is not None:
                        return []  # No reported paths identify which run owns these files.
                    fresh = (index + 1, candidate)
            if fresh is not None:
                if not all(os.path.isfile(p) for p in fresh[1]):
                    return []
                chosen = fresh
            elif indices:
                return []
            else:
                continue
            if not any(i == chosen[0] and _same_set(chosen[1], other) for i, other in found):
                found.append(chosen)
            continue
        index = 0
        while index < 10000 and any(_path_exists(_indexed_path(p, index)) for p in spelled):
            index += 1
        if index:
            newest = [_indexed_path(p, index - 1) for p in spelled]
            if not any(i == index and _same_set(newest, other) for i, other in found):
                found.append((index, newest))
    if not found:
        return paths if not_before is None else []
    if len(found) > 1:
        return []
    return found[0][1]


def _indexed_path(path: str, index: int) -> str:
    """``video.srt`` -> ``video (N).srt`` for ``index`` >= 1 (``core.transcriber`` naming)."""
    if index <= 0:
        return path
    root, ext = os.path.splitext(path)
    return f"{root} ({index}){ext}"


def _reported_language(task: Any) -> str:
    """Return the detected language, clearing it if no speech was found."""
    lang = getattr(task, "detected_language", "") or ""
    if getattr(task, "no_speech", False):
        lang = ""
    return str(lang)


def task_correlation_id(t: Any) -> str:
    """Return the worker-protocol correlation id for a transcription task.

    The id rides BOTH the ``transcribe`` command and every later
    cancel/pause/resume for that task, so the worker applies a control to
    exactly the task it belongs to — never to whichever task happens to be
    in flight (the bug where a control written ahead of its transcribe was
    silently swallowed).

    Reuses the task's own existing identity first:

    - an already-assigned ``task_id`` is returned unchanged, so the
      transcribe-command builder and the control-command builder always
      agree even though they may run on different threads;
    - otherwise the history-DB row id (``history_id``, assigned before
      dispatch) becomes ``"h<id>"``;
    - with no history row (``history_id`` is 0/absent — e.g. the history DB
      is unavailable), a per-task ``"u<uuid4>"`` fallback is generated,
      because ``"h0"`` would not be unique across tasks.

    Never raises. The cache relies on the task being a mutable object (every
    real transcription task is); if assignment somehow fails, callers that
    build both commands for one task on the same thread still agree, and the
    only effect elsewhere is an extra unmatched-control ack from the worker,
    never a misapplied control.
    """
    existing = str(getattr(t, "task_id", "") or "")
    if existing:
        return existing
    try:
        history_id = int(getattr(t, "history_id", 0) or 0)
    except (TypeError, ValueError):
        history_id = 0
    # id(t) rather than uuid.uuid4(): this fallback must be deterministic
    # per task even when the caching assignment below fails (a frozen/
    # tuple-like task object, the exact case the except anticipates) --
    # a fresh random uuid on every call meant transcribe_command and a
    # later send_control for the SAME such task silently generated two
    # DIFFERENT ids, so the worker could never match the control to its
    # transcribe. id(t) is stable for the object's entire lifetime, and
    # the object is guaranteed alive (referenced by the caller/worker
    # dict) for the whole window this id needs to stay consistent.
    cid = f"h{history_id}" if history_id > 0 else f"u{id(t):x}"
    try:
        t.task_id = cid
    except Exception:  # noqa: BLE001 - frozen/tuple-like task objects
        pass
    return cid


def _dispatch_lines(command: dict[str, Any]) -> str:
    """Keep each pipe record below the worker cap, under one write lock."""
    settings = command.get("settings")
    if (not isinstance(settings, dict) or not isinstance(rules := settings.get("corrections"), str)
            or len(rules) <= 65536):
        return json.dumps(command) + "\n"
    # Even a supplementary character takes at most 12 JSON escape bytes.
    chunks = [json.dumps(rules[i:i + 65536]) for i in range(0, len(rules), 65536)]
    header = {**command, "settings": {**settings, "corrections": ""}, "correction_chunks": len(chunks)}
    return "\n".join([json.dumps(header), *chunks]) + "\n"


def transcribe_command(t: Any) -> dict[str, Any]:
    """Build the JSON command dispatched to a transcription worker.

    Pure + module-level so a test can assert that every field the worker
    needs (language / resume / clip bounds) actually crosses the process
    boundary. A field dropped here is invisible to helper-only tests and to
    the worker-side test — which is exactly how past "the value never
    reached the worker" bugs shipped.
    """
    download = getattr(t, "source_download", None)
    # A site or track hint can force decoding without an explicit language choice.
    implicit = (not getattr(download, "transcribe_language", None) if download is not None
                else bool(getattr(t, "implicit_language", False) or getattr(t, "download_id", 0)))
    return {
        "action": "transcribe",
        **({"lan_code": code, "lan_model": t.lan_model, "lan_host": t.lan_host} if (code := getattr(t, "lan_code", "")) else {}),
        **({"implicit_language": True} if implicit else {}),
        "file_path": t.file_path,
        **input_identities(t),
        "audio_track": getattr(t, "audio_track", None),
        **({"separate_channels": True} if getattr(t, "separate_channels", False) else {}),
        "repair_name": getattr(t, "repair_name", None),
        "language": getattr(t, "language", None),
        **({"live_marks": list(marks)} if (marks := getattr(t, "live_marks", None)) else {}),
        # Mixed-language audio: the two languages (None = one language).
        "languages": list(t.languages) if getattr(t, "languages", None) else None,
        # Resume-from-cancellation flag (App.resume_task / crash-resume).
        "resume": bool(getattr(t, "resume", False)),
        **({"resume_from_checkpoint": checkpoint} if (checkpoint := getattr(t, "resume_from_checkpoint", "")) else {}),
        **({"resume_offer_token": token} if (token := getattr(t, "resume_offer_token", "")) else {}),
        **({"preserve_existing_run": True} if getattr(t, "preserve_existing_run", False) else {}),
        # Time-slice (Transcribe-tab range); the worker has its own task
        # object, so the bounds must cross the process boundary.
        "clip_start": getattr(t, "clip_start", None),
        "clip_end": getattr(t, "clip_end", None),
        # Whisper task: "translate" = English text straight from the speech.
        "whisper_task": getattr(t, "whisper_task", "transcribe"),
        # Output formats: the long-lived worker's config snapshot is frozen
        # at spawn time, so the user's saved docx/pdf/etc. selection must be
        # sent per task or it's silently ignored (the docx-never-written bug).
        "output_formats": getattr(t, "output_formats", None),
        # Per-task options snapshot (core.task_settings): the worker's own
        # config is frozen at spawn, so every option the user can change
        # afterwards (speaker labels, VAD, word timestamps, chapters, ...)
        # must ride the command or it is silently ignored.
        "settings": getattr(t, "task_settings", None),
        # Correlation id (add-only protocol field): the worker echoes it on
        # the task's events and matches later cancel/pause/resume commands
        # against it. Optional for old workers — they ignore the extra key.
        "task_id": task_correlation_id(t),
        "run_id": getattr(t, "run_id", ""),
        **({"retry_output_id": retry_id} if (retry_id := getattr(t, "retry_output_id", "")) else {}),
        **({
            "retry_model": list(retry_model),
            "retry_checkpoint_id": t.retry_checkpoint_id,
            "retry_checkpoint_owner": t.retry_checkpoint_owner,
        } if (retry_model := getattr(t, "retry_model", None)) else {}),
    }


def _short_recording(task: Any) -> bool:
    from pathlib import Path
    from core.history import _on_windows_share

    seconds = getattr(task, "media_seconds", None)
    if not isinstance(seconds, (int, float)) or not 0 < seconds <= 30:
        return False
    if any(getattr(task, key, None) for key in (
            "separate_channels", "sample_model", "source_download", "download_id", "lan_host", "resume", "cancelled")):
        return False
    try:
        return not str(task.file_path).startswith(("//", "\\\\")) and not _on_windows_share(Path(task.file_path))
    except (OSError, ValueError):
        return False  # A drive check must never stop the worker event timer.


def _dispatchable_sources(waiting: list[Any], occupied: list[Any]) -> list[Any]:
    """One worker per path while checkpoints are keyed by the source."""
    busy = {
        os.path.normcase(os.path.abspath(t.file_path)) for t in occupied
    }
    identities = {fid for t in occupied if (fid := getattr(t, "queue_file_id", None))}
    ready = []
    for task in waiting:
        key = os.path.normcase(os.path.abspath(task.file_path))
        identity = getattr(task, "queue_file_id", None)
        if key not in busy and (not identity or identity not in identities):
            busy.add(key)
            if identity:
                identities.add(identity)
            ready.append(task)
    return ready


# How long the headless ensure_worker_ready path (crash-resume, watched
# folder) will wait for a freshly-spawned worker to emit its ``ready``
# event before giving up and aborting the enqueue. Generous — a cold
# faster-whisper load on CPU is ~10–15 s; on slow disks loading a
# 3 GB model can stretch past 60 s, especially on slow Mac
# environments (like virtual machines).
HEADLESS_READY_TIMEOUT_S: float = 1200.0 if sys.platform == "darwin" else 120.0

# Safety cap for the non-blocking wait in ``App._when_worker_ready``: past
# HEADLESS_READY_TIMEOUT_S the wait goes on while a worker process is still
# alive (a large model on a CPU can need minutes) and ends here at the latest.
HEADLESS_LOAD_CAP_S: float = max(900.0, 2 * HEADLESS_READY_TIMEOUT_S)


#: Pauses (s) between attempts to write the finished row while the history
#: database is locked by another connection (kept short: finish_task runs on
#: the Tk thread).
_HISTORY_LOCK_RETRY_DELAYS: tuple[float, ...] = (0.1, 0.25, 0.5)


def _retry_on_lock(fn: Any) -> Any:
    """Call ``fn()``; retry a few times on a transient "database is locked".

    Any other error, and a lock that outlasts the retries, propagates to
    the caller (which logs it loudly).
    """
    import sqlite3
    import time as _time
    from core.history import _is_transient_lock_error
    for delay in (*_HISTORY_LOCK_RETRY_DELAYS, None):
        try:
            return fn()
        except sqlite3.Error as e:
            if delay is None or not _is_transient_lock_error(e):
                raise
            logger.warning("history.db is locked while finishing a task (%s); retrying", e)
            _time.sleep(delay)


def _executable_stamp() -> tuple[int, int, int, int] | None:
    try:
        st = os.stat(sys.executable)
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


class TranscriptionService:
    def __init__(self, app: "App") -> None:
        self.app = app
        self._mac_executable = None
        self._app_moved = False
        if sys.platform == "darwin" and getattr(sys, "frozen", False):
            self._mac_executable = _executable_stamp()
            # The GUI must also finish receiving the result without reopening the bundle.
            from app.domain import draft_text, queue_estimate  # noqa: F401
            from core import convert, finish_hooks, output_receipt, stats  # noqa: F401
        # Set by ensure_worker_ready while the modal is up; cleared
        # in poll() once a ``ready`` event is observed for the
        # awaited worker. Used to route ready events back to the
        # right dialog instance via the App's main-thread queue.
        self._pending_load_worker_id: int | None = None
        self._pending_load_dialog: "ModelLoadingDialog | None" = None
        self._pending_load_event: threading.Event | None = None
        # Every caller waiting in ensure_worker_ready, newest last: the
        # headless pump and the modal both run queued callbacks, so a second
        # caller can start waiting on the same loading worker. The three
        # fields above mirror the newest waiter.
        self._load_waiters: list[dict[str, Any]] = []
        # The worker and its last event when the last ensure_worker_ready() with a
        # dialog ended because the worker died; None after a Cancel.
        self.load_failure: dict[str, Any] | None = None
        # Retired workers whose process a helper thread is still stopping
        # (retire_worker runs on the Tk thread; stop_all still covers them).
        self._retiring: list[dict[str, Any]] = []
        # id(task) -> consecutive history-insert failures in dispatch_waiting;
        # see _MAX_HISTORY_INSERT_ATTEMPTS. Pruned to the current waiting set
        # each tick, so it cannot outlive the tasks it counts.
        self._history_insert_failures: dict[int, int] = {}
        self._history_unwritable = False  # Past the cap: later jobs need not wait again.
        # The CPU warning's "is there an unusable NVIDIA GPU?" check runs
        # once per session, on a daemon thread (see _maybe_warn_cpu).
        self._gpu_check_thread: threading.Thread | None = None
        # Single-owner guard for the poll() after()-chain. Without it every
        # start_worker() + every poll() re-arm started an independent
        # self-perpetuating 100 ms chain, so over a long session the number
        # of concurrent poll loops grew without bound (Audit P2-1).
        self._poll_scheduled: bool = False
        # Debounce for the alt-engine startup-error dialog: the worker
        # auto-restart path retries a few times in quick succession, and
        # each failed attempt emits its own startup_error — without this
        # the user got one stacked dialog per attempt.
        self._engine_error_dialog_at: float = 0.0
        # monotonic time until which no EXTRA worker is spawned while another
        # one is alive: set when a second worker failed to start, so a waiting
        # queue does not respawn a failing worker in a tight loop.
        self._spawn_hold_until: float = 0.0
        self._failed_starts = 0  # rounds in a row, with no healthy worker beside them
        self._failed_lan_starts = 0
        self._missing_model_notice = False
        self._round_tokens: set[object] = set()  # workers still loading at the last counted failure
        # Show at most one pre-load advisory per batch, even with multiple workers.
        self._low_memory_warned_batch: bool = False

    def _short_queue_allowed(self) -> bool:
        from core.hardware import available_ram_mb

        app = self.app
        return (not getattr(app, "_exit_waiting", False) and not getattr(app, "_closing", False)
                and getattr(app, "live_session", None) is None and getattr(app, "_live_startup", None) is None
                and app.app_config.get("transcribe_backend") == "faster_whisper"
                and (available_ram_mb() or 0) >= 2048)

    def _ensure_poll_scheduled(self) -> None:
        """Schedule poll() at most once; coalesces all callers."""
        if self._poll_scheduled:
            return
        # Keep a single timer. Only shorten it while a short queue job is active.
        queue = getattr(self.app, "queue", None)
        quick = isinstance(queue, list) and len(queue) > 1 and any(
            w.get("spawn_backend") == "faster_whisper" and getattr(w.get("task"), "status", "") == "running"
            and _short_recording(w["task"])
            for w in self.app.workers) and self._short_queue_allowed()
        self._poll_scheduled = True
        self.app.after(25 if quick else 100, self.poll)

    def _release_pending_load(self, worker: dict[str, Any], *, success: bool) -> None:
        """Release an ensure_worker_ready() waiter for ``worker``, if it is the
        one being awaited.

        Called from the ready / startup_error / worker_exit branches. On
        ``ready`` (success=True) it closes the modal with success; when the
        awaited worker dies first (startup_error / worker_exit) it cancels the
        modal (success stays False) so wait_window returns and
        ensure_worker_ready returns False instead of hanging forever with a
        spinning bar (Audit P1 — modal never closed on a failed load).
        """
        worker_id = worker.get("id")
        released: list[tuple[threading.Event | None, Any]] = []
        if (
            self._pending_load_worker_id is not None
            and worker_id == self._pending_load_worker_id
        ):
            released.append((self._pending_load_event, self._pending_load_dialog))
            # Clear first so a later event for the same worker can't double-fire.
            self._pending_load_worker_id = None
            self._pending_load_dialog = None
            self._pending_load_event = None
        # Every caller waiting on this worker wakes, not only the newest.
        for waiter in [w for w in self._load_waiters if w["worker_id"] == worker_id]:
            self._load_waiters.remove(waiter)
            if not any(waiter["event"] is ev for ev, _dlg in released):
                released.append((waiter["event"], waiter["dialog"]))
        for pending_event, pending_dialog in released:
            if pending_event is not None:
                pending_event.set()
            if pending_dialog is not None:
                self.app.post_to_main(
                    pending_dialog.mark_success_and_close if success else pending_dialog.cancel
                )

    def _note_load_failure(self, worker: dict[str, Any], event: dict[str, Any]) -> None:
        """Tell the callers that wait for ``worker`` that it died: their dialog closes as on a Cancel."""
        status = getattr(self.app, "status_var", None)
        if (status is not None and callable(getattr(status, "get", None))
                and status.get() == _("Loading model worker {number}...", number=worker.get("id"))):
            status.set(_("Model setup failed"))
        for waiter in self._load_waiters:
            if waiter["worker_id"] == worker.get("id"):
                waiter["failure"] = {"worker": dict(worker), "event": event}

    def _add_load_waiter(
        self, worker_id: int, event: threading.Event, dialog: "ModelLoadingDialog | None",
    ) -> dict[str, Any]:
        waiter: dict[str, Any] = {"worker_id": worker_id, "event": event, "dialog": dialog}
        self._load_waiters.append(waiter)
        self._pending_load_worker_id = worker_id
        self._pending_load_event = event
        self._pending_load_dialog = dialog
        return waiter

    def _remove_load_waiter(self, waiter: dict[str, Any]) -> None:
        if waiter in self._load_waiters:
            self._load_waiters.remove(waiter)
        if self._pending_load_event is waiter["event"]:
            newest = self._load_waiters[-1] if self._load_waiters else None
            self._pending_load_worker_id = newest["worker_id"] if newest else None
            self._pending_load_event = newest["event"] if newest else None
            self._pending_load_dialog = newest["dialog"] if newest else None

    def _others_wait_for(self, worker_id: int) -> bool:
        return any(w["worker_id"] == worker_id for w in self._load_waiters)

    # Queries -----------------------------------------------------------------
    def active_workers(self) -> list[dict[str, Any]]:
        return [w for w in self.app.workers if w["process"] and w["process"].poll() is None]

    def ready_workers(self) -> list[dict[str, Any]]:
        """Workers available to callers waiting for a local model."""
        return [w for w in self.active_workers() if w["ready"] and not w.get("lan_worker")]

    def loading_workers(self) -> list[dict[str, Any]]:
        return [
            w for w in self.active_workers()
            if not w["ready"] and not w.get("lan_worker") and w.get("shutdown_process") is not w["process"]
            and not w.get("transport_failed")
        ]

    def model_load_pending(self) -> bool:
        """Include scheduled restarts when an asynchronous caller can keep waiting."""
        return bool(self.loading_workers()) or any(
            w.get("restart_ticket") is not None
            or (w.get("process") is not None and w.get("restart_after_exit") is w["process"])
            for w in self.app.workers if not w.get("lan_worker")
        )

    def idle_workers(self) -> list[dict[str, Any]]:
        return [w for w in self.active_workers() if w["ready"] and w["task"] is None]

    def worker_limit(self) -> int:
        """How many jobs may run at once: the user's own ``parallel_workers``, or for 0
        (automatic) one on a CPU and up to two on a GPU. Two jobs on a CPU
        each load the model and share the cores, so both crawl (deep review, 2026-10-21);
        until a worker has said which device it got, one is started."""
        configured = int(getattr(self.app, "parallel_workers", 0) or 0)
        if configured > 0:
            return configured
        # A cloud engine waits on the network, not the cores: two at once, as before.
        backend = str((getattr(self.app, "app_config", None) or {}).get("transcribe_backend") or "")
        if backend.strip().lower() in CLOUD_BACKENDS:
            return 2
        gpu = [w for w in self.ready_workers() if str(w.get("device") or "").lower() == "cuda"]
        # A second loaded copy has already consumed the headroom that
        # admitted it. Its own hint is for when it is the only GPU worker.
        return 2 if gpu and (len(gpu) > 1 or not gpu[0].get("single_gpu_worker")) else 1

    def update_model_state(self) -> None:
        ready = self.ready_workers()
        ready_count = len(ready)
        self.app.worker_ready = any(not w.get("sample_model") for w in ready)
        self.app.model_ready = self.app.worker_ready
        self.app.model_loading = not ready and (
            not any(w.get("lan_worker") for w in self.app.workers) or self.model_load_pending()
        )
        if ready_count and not any(w.get("task") for w in ready):
            self.app.status_var.set(
                ngettext("Model ready ({n} worker)", "Model ready ({n} workers)", ready_count)
            )
        self._refresh_device_badge()

    def _refresh_device_badge(self, *, warn: bool = True) -> None:
        """Drive the GPU/CPU device badge + one-time CPU warning (R3).

        Reads the effective device of the ready workers (newest wins) and
        sets ``app.device_badge_var`` / ``device_badge_kind`` so the UI shows
        a green GPU badge, an amber CPU badge, or an amber downgrade badge.
        Defers the actual Tk text/colour update to the App (which owns the
        widgets) via ``app.apply_device_badge`` when present. ``warn=False``
        updates the badge only, never the one-time dialog (see
        ``_handle_worker_warning``).
        """
        app = self.app
        ready = self.ready_workers()
        if not ready:
            return
        # Prefer a worker that reported real device info; among those, a
        # downgraded one is the most important to surface.
        informed = [w for w in ready if w.get("device")]
        chosen = None
        for w in informed:
            if w.get("downgraded"):
                chosen = w
                break
        if chosen is None and informed:
            chosen = informed[-1]
        if chosen is None:
            return

        device = str(chosen.get("device") or "").lower()
        downgraded = bool(chosen.get("downgraded"))

        if device == "cuda":
            kind = "gpu"
            text = _("GPU")
        elif device == "mlx":
            kind = "gpu"
            text = _("GPU")
        elif device != "cpu":
            kind = "unknown"
            text = device.upper()
        # The texts leave the compute type ("int8_float32") to the hover text: on screen
        # it was jargon to most users (screenshot review, 2026-10-21).
        elif downgraded:
            kind = "cpu_downgraded"
            text = _("GPU unavailable, using CPU (slower)")
        else:
            # Plain "CPU" in grey (App.apply_device_badge): "(slower)" in amber read as a
            # warning on every CPU-only computer, where nothing can be fixed (deep review,
            # 2026-10-21). The hover text and the one-time warning still say it is slower.
            kind = "cpu"
            text = _("CPU")

        apply = getattr(app, "apply_device_badge", None)
        if callable(apply):
            apply(text, kind, chosen)

        # One-time CPU warning: only when on CPU AND either a real downgrade
        # happened OR a GPU tier was detected-but-unusable. Never nag on a
        # genuine CPU-only box (nothing the user can act on).
        if device == "cpu" and warn:
            self._maybe_warn_cpu(downgraded, chosen)

    def _handle_worker_warning(self, worker: dict[str, Any], event: dict[str, Any]) -> None:
        """Handle the worker's additive ``warning`` event (see ``core/worker.py``).

        ``gpu_fallback_cpu`` repeats what ``ready`` said about a load that fell back to the CPU,
        and is the only signal when a CUDA decode failure moves a running worker to the CPU
        later. Either way the badge must say CPU, so the worker's device fields follow the event
        (idempotent) and the badge is refreshed WITHOUT the one-time dialog: a dialog in the
        middle of an unattended batch has nobody to answer it. A fallback that is new to this
        window also gets the existing explanation, with its next step, in the log. Any other
        ``code`` (a newer worker) is only logged.
        """
        code = str(event.get("code") or "")
        if code != "gpu_fallback_cpu":
            logger.info("Worker %s warning %r: %s", worker.get("id"), code, event.get("message", ""))
            return
        already_shown = (str(worker.get("device") or "").lower() == "cpu"
                         and bool(worker.get("downgraded")))
        worker["device"] = str(event.get("device") or "cpu")
        worker["compute_type"] = str(event.get("compute_type") or worker.get("compute_type") or "")
        worker["requested_device"] = str(
            event.get("requested_device") or worker.get("requested_device") or "")
        worker["downgraded"] = True
        worker["fallback_reason"] = str(event.get("reason") or "")
        logger.warning("Worker %s runs on the CPU although %s was requested: %s",
                       worker.get("id"), worker["requested_device"] or "a GPU", event.get("reason", ""))
        if not already_shown:
            warn = getattr(self.app, "warn_cpu_once", None)
            if callable(warn):
                warn(True, dialog=False)
        self._refresh_device_badge(warn=False)

    def _maybe_warn_cpu(self, downgraded: bool, worker: dict[str, Any]) -> None:
        """Show the one-time CPU warning the first time it's warranted.

        Gated by the ``cpu_warning_shown`` config flag so it never repeats.
        Only fires when the situation is actionable: a CUDA->CPU downgrade
        happened, or a GPU tier was detected on the host but is unusable. A
        plain CPU-only machine with no GPU at all is left alone.
        """
        app = self.app
        if app.app_config.get("cpu_warning_shown"):
            return
        if downgraded:
            self._show_cpu_warning(True, worker.get("fallback_reason", ""))
            return
        # Is there an NVIDIA GPU on this host that cannot be used? (The old
        # check looked for a CUDA tier in probe_tiers(), but the probe only
        # lists CUDA when it IS usable, so this never fired.) cuda_status()
        # loads the CUDA libraries -- seconds on a first run -- so it runs
        # once per session on a daemon thread, never on the Tk thread (a
        # CPU-only box never sets the flag and would re-check every time
        # the badge refreshes). A main-thread poll picks up the answer.
        if self._gpu_check_thread is not None:
            return
        result: dict[str, bool] = {}

        def _check() -> None:
            try:
                from core import hardware as _hw
                status = _hw.isolated_cuda_status()
                result["unusable"] = status.gpu_present and not status.usable
            except Exception:  # noqa: BLE001
                result["unusable"] = False

        thread = threading.Thread(target=_check, name="cpu-warning-gpu-check", daemon=True)
        self._gpu_check_thread = thread
        thread.start()

        def _poll() -> None:
            if thread.is_alive():
                app.after(250, _poll)
                return
            if result.get("unusable") and not app.app_config.get("cpu_warning_shown"):
                self._show_cpu_warning(False)

        app.after(250, _poll)

    def _show_low_memory_warning(self, worker: dict[str, Any], event: dict[str, Any]) -> None:
        app = self.app
        if (self._low_memory_warned_batch or getattr(app, "_closing", False)
                or worker.get("stale") or worker.get("shutdown_process")):
            return
        model, smaller = event.get("model"), event.get("smaller")
        if not isinstance(model, str) or not isinstance(smaller, str) or not model or not smaller:
            return
        show = getattr(app, "show_low_memory_warning", None)
        if callable(show):
            show(model, smaller)
            self._low_memory_warned_batch = True

    def _show_cpu_warning(self, downgraded: bool, reason: str = "") -> None:
        app = self.app
        warn = getattr(app, "warn_cpu_once", None)
        if callable(warn):
            if reason:
                warn(downgraded, reason=reason)
            else:
                warn(downgraded)
        app.app_config["cpu_warning_shown"] = True
        try:
            from core.config import save_config
            save_config(app.app_config)
        except Exception:  # noqa: BLE001
            logger.exception("Could not persist cpu_warning_shown flag")

    # Lifecycle ---------------------------------------------------------------
    def start_standby(self) -> None:
        """DEPRECATED: kept only for callers / tests that still poke it.

        Historically the App spawned a "standby" worker at launch so
        the first transcribe was instant. That cost ~1.5 GB of idle
        RAM and a CPU spike during startup even for users who never
        clicked Transcribe. v1.0.3 moves the load to first-transcribe
        via :meth:`ensure_worker_ready` so the trade-off is explicit.

        New code should NOT call this. It's preserved (a) so any
        third-party test still calling it doesn't blow up, and
        (b) so a future maintainer can rip it out in one obvious
        commit once the rest of the codebase is confirmed clean.
        """
        if not self.active_workers():
            self.start_worker(temporary=False)
        self.update_model_state()

    def ensure_worker_ready(
        self,
        parent_widget: "tk.Tk | tk.Toplevel",
        headless: bool = False,
    ) -> bool:
        """Make sure at least one worker is alive AND ready before dispatch.

        Replaces the v1.0.2 "preload at startup" behaviour. The
        worker is now spawned lazily on the first transcribe request.

        Parameters
        ----------
        parent_widget:
            Tk widget to parent the modal to (typically ``self.app``).
            Ignored when ``headless=True``.
        headless:
            False (default) — interactive path. If no ready worker
            exists, spawn one + show :class:`ModelLoadingDialog` and
            wait for either a ``ready`` event (return True) or the
            user clicking Cancel (kill the worker, return False).

            True — automation path (crash-resume, watched-folder).
            Same spawn behaviour but WITHOUT a modal. Wait
            synchronously up to :data:`HEADLESS_READY_TIMEOUT_S`
            for the ready event; on timeout, return False so the
            caller can abort the enqueue cleanly.

        Returns
        -------
        bool
            True when at least one worker is ready to receive a
            transcribe command. False when the user cancelled
            (interactive), the worker died (:attr:`load_failure` says
            so) or the wait timed out (headless).
        """
        self.load_failure = None
        # A sample worker is private to its clip, including while it loads.
        def main_ready() -> bool:
            return any(_worker_loader(w) == ("", False) for w in self.ready_workers())

        if main_ready():
            return True

        # A worker that is still loading (started by the watched folder,
        # crash resume, auto-transcribe after a download or the queue) is
        # awaited instead of spawning a second one beside it: two models in
        # RAM, and the extra worker was never retired. Such an adopted
        # worker belongs to whoever started it, so a cancel or timeout
        # here leaves it running.
        loading = [w for w in self.loading_workers() if _worker_loader(w) == ("", False)]
        if loading:
            new_id = loading[0]["id"]
            spawned = False
        else:
            # Spawn a fresh worker. start_worker bumps next_worker_id
            # internally; capture the id we just created so the event
            # loop can route the ready event back to us specifically.
            before_ids = {w["id"] for w in self.app.workers}
            self.start_worker(temporary=False)
            after_ids = {w["id"] for w in self.app.workers}
            new_ids = after_ids - before_ids
            if not new_ids:
                # start_worker is a no-op when an alive worker already
                # exists for the supplied dict — but we passed
                # worker=None, so this shouldn't happen. Defend anyway.
                return main_ready()
            new_id = next(iter(new_ids))
            spawned = True

        # Coordinate with poll(): when it sees the ready event for
        # `new_id`, it should set this Event AND (interactive only)
        # destroy the dialog.
        ready_event = threading.Event()
        waiter = self._add_load_waiter(new_id, ready_event, None)
        if not spawned and main_ready():
            # The adopted worker went ready before the slot was set.
            self._remove_load_waiter(waiter)
            return True

        if headless:
            # Background path — no UI. Off the Tk main thread a plain
            # blocking wait is fine (poll() keeps running on the main
            # thread and will set the event). ON the main thread it
            # deadlocks: the ONLY thing that can set the event is
            # poll(), itself scheduled via app.after(), which cannot
            # fire while this thread is blocked inside wait() — so a
            # pure wait() always burns the full HEADLESS_READY_TIMEOUT_S
            # then tears down the just-became-ready worker.
            import time as _time

            on_main = threading.current_thread() is threading.main_thread()
            deadline = _time.monotonic() + HEADLESS_READY_TIMEOUT_S
            ok = False
            try:
                while True:
                    remaining = deadline - _time.monotonic()
                    if remaining <= 0:
                        break
                    # Any ready worker will do, whoever's waiter it released.
                    # The event also fires when the awaited worker dies
                    # first, which is no ready worker.
                    if ready_event.wait(timeout=min(0.1 if on_main else 0.5, remaining)):
                        ok = main_ready()
                        break
                    if main_ready():
                        ok = True
                        break
                    if getattr(self.app, "_closing", False):
                        # The window is closing: poll() no longer runs, so no
                        # ready event can arrive (W2).
                        break
                    if on_main:
                        # Pump the Tk event loop in small slices so the
                        # after()-scheduled poll() still runs and can
                        # observe the worker's ready/startup_error/exit.
                        # Tolerate fakes without update(); off-thread
                        # callers never pump (Tk is main-thread-only).
                        try:
                            update = getattr(self.app, "update", None)
                            if callable(update):
                                update()
                        except Exception:  # noqa: BLE001 - pump best-effort
                            logger.debug(
                                "headless ready-pump update() failed",
                                exc_info=True,
                            )
            finally:
                self._remove_load_waiter(waiter)
            if not ok:
                logger.warning(
                    "ensure_worker_ready (headless): worker %s did not "
                    "become ready within %.0fs; aborting enqueue.",
                    new_id, HEADLESS_READY_TIMEOUT_S,
                )
                # Tear the dud worker down so we don't leak it (only one
                # spawned here; an adopted worker belongs to its starter,
                # and one another caller still waits for stays).
                self._retire_unwanted_worker(new_id, spawned)
                return False
            return True

        # Interactive path — show the modal and pump the Tk loop
        # until either the ready event arrives (poll() destroys the
        # dialog) or the user clicks Cancel.
        from app.dialogs.model_loading import ModelLoadingDialog

        try:
            dialog = ModelLoadingDialog(parent_widget)
            waiter["dialog"] = dialog
            if self._pending_load_event is ready_event:
                self._pending_load_dialog = dialog
            if ready_event.is_set():
                # Released (ready, or the worker died) before the dialog was
                # attached to the waiter, so nothing would ever close it.
                if main_ready():
                    dialog.mark_success_and_close()
                else:
                    dialog.cancel()
            else:
                self.app.wait_window(dialog)
        finally:
            self._remove_load_waiter(waiter)

        if dialog.success:
            return True
        self.load_failure = waiter.get("failure")
        if self.load_failure is not None:
            logger.warning("ensure_worker_ready: worker %s died while it loaded the model", new_id)
            return main_ready()

        # User cancelled — kill the just-spawned worker (an adopted one
        # keeps loading for whoever started it).
        if not spawned:
            logger.info("ensure_worker_ready: user cancelled the wait for worker %s", new_id)
            return False
        logger.info(
            "ensure_worker_ready: user cancelled; tearing down worker %s",
            new_id,
        )
        self._retire_unwanted_worker(new_id, spawned)
        return False

    def _retire_unwanted_worker(self, worker_id: int, spawned: bool) -> None:
        """Retire the worker this caller spawned and gave up on, unless it is
        ready (another caller may already use it) or another caller still
        waits for it."""
        if not spawned or self._others_wait_for(worker_id):
            return
        for w in list(self.app.workers):
            if w["id"] == worker_id:
                if not w.get("ready"):
                    self.retire_worker(w)
                break

    def _hold_moved_app(self) -> bool:
        if not self._app_moved and self._mac_executable is not None and _executable_stamp() != self._mac_executable:
            self._app_moved = True
            self.app.log(for_person(_("The app was moved or updated. Reopen it to continue."), problem=True))
        return self._app_moved

    def start_worker(self, worker: dict[str, Any] | None = None, temporary: bool = False, *,
                     sample_model: str = "", lan_worker: bool = False) -> None:
        if self._hold_moved_app():
            return
        app = self.app
        if worker is not None:
            process = worker.get("process")
            if (worker not in app.workers or worker.get("task") is not None
                    or (process is not None and process.poll() is None)):
                return

        if worker is None:
            import uuid as _uuid
            worker = {
                "id": app.next_worker_id,
                "process": None,
                "ready": False,
                "task": None,
                "temporary": temporary,
                "sample_model": sample_model,
                "lan_worker": lan_worker,
                # R3: effective device reported by the worker's "ready"
                # event. Defaults cover an OLD worker that omits the fields.
                "device": "",
                "compute_type": "",
                "requested_device": "",
                "downgraded": False,
                # Audit A4: per-worker UUID echoed back in every event
                # so PID recycling can't misroute an old event onto a
                # new worker.
                "token": _uuid.uuid4().hex,
                # Audit D8: monitored by poll(); updated on every event
                # the worker emits. If it lags by > LIVENESS_TIMEOUT_S
                # the worker is declared wedged and restarted.
                "last_event_at": 0.0,
            }
            app.next_worker_id += 1
            app.workers.append(worker)
        else:
            worker["temporary"] = temporary
            # Fresh token on every restart so stale events from the
            # dead instance can't survive.
            import uuid as _uuid
            worker["token"] = _uuid.uuid4().hex
            worker["last_event_at"] = 0.0
            worker.pop("dead_since", None)
            worker.pop("exit_synthesized", None)

        worker.pop("stale", None)
        worker.pop("loaded", None)
        worker.pop("stderr_clue", None)
        worker.pop("killed_for_memory", None)
        worker.pop("shutdown_process", None)
        worker.pop("stop_target", None)
        worker.pop("restart_after_exit", None)
        worker.pop("restart_ticket", None)
        worker.pop("pending_cancel_send", None)
        worker.pop("transport_failed", None)
        self._close_send_target(worker)
        worker.pop("send_target", None)
        # Dispatch, control and shutdown share this lock for one process only.
        worker["stdin_lock"] = threading.Lock()
        # What this process is about to load, for labels: the config can change
        # while the worker lives on.
        if worker.get("lan_worker"):
            worker.update(spawn_backend="faster_whisper", model_name=vars(app).get("_lan_model", ""),
                          spawn_nvidia_model_id="")
        else:
            worker.update(self._engine_snapshot())
        worker["spawn_model_choice"] = str(app.app_config.get("model_choice") or "")
        app.model_loading = True
        worker["ready"] = False
        self._clear_stall(worker)
        worker.pop("work", None)
        worker["task"] = None
        app.status_var.set(_("Speech server") if worker.get("lan_worker") else
                           _("Loading model worker {number}...", number=worker["id"]))

        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--worker"]
        else:
            cmd = [*python_command(), "-u", "-m", "core.worker"]
        from core.hardware import transcription_worker_env

        env = transcription_worker_env()
        env.pop("WTS_LAN_WORKER", None)
        env["WHISPER_WORKER_TOKEN"] = worker["token"]
        if worker.get("lan_worker"):
            env["WTS_LAN_WORKER"] = "1"
            env.pop(task_settings.SELECTION_ENV, None)
        else:
            env[task_settings.SELECTION_ENV] = task_settings.model_selection(getattr(app, "app_config", {}) or {})
        if slug := worker.get("sample_model"):
            from core import live_model
            target = live_model.live_model_config(app.app_config, slug)
            if target:
                env[live_model.LIVE_MODEL_ENV] = slug
                worker["model_name"] = target["model"]["name"]
                worker["sample_selection"] = task_settings.model_selection(target)
        from tempfile import TemporaryDirectory

        from core import output_receipt, worker_exit

        env.pop(worker_exit.EXIT_FILE_ENV, None)
        exit_dir = None
        try:
            exit_dir = TemporaryDirectory(prefix="wts-worker-", ignore_cleanup_errors=True)
            env[worker_exit.EXIT_FILE_ENV] = os.path.join(exit_dir.name, "exit.json")
        except OSError:
            logger.debug("Could not create worker exit breadcrumb directory", exc_info=True)
        kwargs: dict[str, Any] = {
            "cwd": os.path.dirname(os.path.abspath(app.entry_file)),
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        # Isolate the worker so stop_worker can kill its whole tree later
        # (CREATE_NO_WINDOW on Windows; start_new_session on POSIX so the
        # worker leads a killable process group).
        kwargs.update(new_session_kwargs())
        memory = worker_exit.MemoryWatch()
        memory.sample()

        try:
            process = subprocess.Popen(cmd, **kwargs)
        except Exception:
            if exit_dir is not None:
                exit_dir.cleanup()
            # The worker never existed: leave no dead dict behind (it was
            # appended above, before the spawn).
            worker["process"] = None
            worker["ready"] = False
            if worker in app.workers:
                app.workers.remove(worker)
            self.update_model_state()
            raise
        worker["process"] = process
        worker["memory_watch"] = memory
        # Seed liveness timestamp at spawn so the watchdog grace
        # period covers initial model load.
        import time as _time
        worker["last_event_at"] = _time.monotonic()
        # Capture the token THIS process was spawned with. restart_worker()
        # rewrites worker["token"] in place while this reader thread may
        # still be draining the old process's pipe; reading
        # worker.get("token") at exit time would stamp the dead process's
        # synthetic worker_exit with the NEW token, routing it onto the
        # freshly-restarted worker (clearing its live process handle /
        # its task). The token is a spawn-time constant, so snapshot it
        # like the process object itself.
        spawn_token = worker["token"]
        from core.failure_clue import STDERR_TAIL_LINES

        stderr_tail: deque[str] = deque(maxlen=STDERR_TAIL_LINES)
        structured: dict[str, str] = {}
        aborted = False
        gpu_loading = False
        exit_clue: dict[str, str] = {}
        cpp_worker = worker.get("spawn_backend") == "whisper_cpp"
        illegal_instruction = False
        breadcrumb: dict[str, str] | None = None
        publication: tuple[str, list[str]] | None = None
        digests: dict[str, str] = {}
        exit_lock = threading.Lock()

        def collect_exit_clue() -> dict[str, Any]:
            # Normally the reader sees EOF. The watchdog may beat it when a
            # grandchild inherited stdout. Either can collect the same record.
            nonlocal breadcrumb, publication
            with exit_lock:
                if breadcrumb is None:
                    breadcrumb = {}
                    if exit_dir is not None:
                        from pathlib import Path

                        try:
                            marker = Path(exit_dir.name) / "exit.json"
                            breadcrumb = worker_exit.read(marker)
                            run = getattr(worker.get("task"), "run_id", "")
                            if run and worker.get("token") == spawn_token:
                                publication = run, output_receipt.verified(
                                    marker, run, worker["task"].file_path, digests=digests,
                                )
                        except Exception:
                            logger.debug("Could not read worker exit breadcrumb", exc_info=True)
                        try:
                            exit_dir.cleanup()
                        except Exception:
                            logger.debug("Could not clean up worker exit breadcrumb", exc_info=True)
                try:
                    run_id = getattr(worker.get("task"), "run_id", None) if worker.get("token") == spawn_token else None
                    result: dict[str, Any] = dict(worker_exit.combine(breadcrumb, exit_clue, run_id))
                    if gpu_loading:
                        result["_gpu_loading"] = True
                    if publication and publication[0] == run_id and publication[1]:
                        result["_publication"] = publication
                        result["output_digests"] = digests
                    return result
                except Exception:
                    return exit_clue

        worker["collect_exit_clue"] = collect_exit_clue

        def reader() -> None:
            # worker_exit is queued in ``finally``: it is what finishes a
            # running task and releases an ensure_worker_ready() wait, so no
            # line, however malformed, may end this thread without it.
            try:
                for line in process.stdout:  # type: ignore[union-attr]
                    try:
                        _queue_worker_line(line)
                    except Exception:  # noqa: BLE001 - keep draining the pipe
                        logger.exception(
                            "Could not handle a line from worker %s", worker["id"])
            finally:
                return_code = process.wait()
                if return_code == 3 and illegal_instruction:
                    return_code = 0xC000001D
                app.worker_events.put(
                    {"event": "worker_exit", "return_code": return_code,
                     "_pid": process.pid, "_worker_id": worker["id"],
                     "_token": spawn_token, **collect_exit_clue(),
                     "_killed_for_memory": memory.explains(return_code)}
                )

        def _queue_worker_line(line: str) -> None:
            nonlocal exit_clue, illegal_instruction, structured, gpu_loading, aborted
            stderr_line = line.rstrip("\r\n")
            complete_line = line.endswith(("\r", "\n"))
            line = line.strip()
            try:
                parsed = json.loads(line) if len(line) <= _WORKER_LINE_MAX_CHARS else None
            except (ValueError, RecursionError):
                parsed = None
            if not isinstance(parsed, dict) or not isinstance(parsed.get("event"), str):
                # stderr is already merged into stdout. Keep a small local
                # tail; only its closed classification enters an exit event.
                from core.failure_clue import stderr_clue

                # One extra character marks a truncated line for the classifier.
                if cpp_worker and complete_line and stderr_line == "Windows fatal exception: code 0xc000001d":
                    illegal_instruction = True
                stderr_tail.append(stderr_line[:2049])
                clue = stderr_clue(list(stderr_tail)) if complete_line else {}
                observed = clue.get("observed_code")
                if observed == "worker_native_abort":
                    aborted = True
                    exit_clue = structured or clue
                elif observed not in (None, "none") or clue.get("exception_family") not in (None, "other"):
                    aborted = False
                    structured = exit_clue = clue
                elif not aborted:
                    exit_clue = clue
            else:
                # The worker lived past that text, so it did not cause a later exit.
                illegal_instruction = False
                stderr_tail.clear()
                exit_clue = {}
                structured = {}
                aborted = False
                # Only the CUDA loader sends this protocol log. A later log
                # (including CPU fallback) or ready event ends that evidence.
                if parsed["event"] != "heartbeat":
                    gpu_loading = (parsed["event"] == "log" and
                                   parsed.get("message") == "Checking the GPU with a short warm-up pass...")
            if worker.get("token") == spawn_token:
                worker["stderr_clue"] = exit_clue
            if not line:
                return
            # Valid JSON that is not an object (a stray print of a number or
            # a list) is a log line too.
            event: dict[str, Any] = (
                parsed if isinstance(parsed, dict) else {
                    "event": "log", "message": line[:_WORKER_LINE_MAX_CHARS], "raw": True}
            )
            event["_pid"] = process.pid
            event["_worker_id"] = worker["id"]
            if event.get("event") == "heartbeat":
                memory.sample()
            # Check network files on this reader thread, preserving stream
            # order (in particular, done must precede a subsequent exit).
            event.pop("_publication", None)
            if event.get("event") == "done" and isinstance(event.get("outputs"), list):
                event["_available"] = output_receipt.available(event["outputs"], bool(event.get("no_speech")))
            # Token is set by the worker if WHISPER_WORKER_TOKEN
            # was honoured (audit A4). Parent-side routing uses
            # it when present, falls back to PID otherwise.
            app.worker_events.put(event)

        from core._threads import safe_thread
        safe_thread(reader, name=f"worker-{worker['id']}-reader")
        self._ensure_poll_scheduled()

    def stop_worker(self, worker: dict[str, Any]) -> None:
        """Audit D5: structured three-step shutdown.

        1. Send {"action": "shutdown"} on stdin (in a daemon thread so
           a full pipe never blocks the Tk main thread — audit A1).
        2. Wait up to 5 s for the worker to exit on its own.
        3. terminate() — graceful Windows-level signal.
        4. If still alive after another 2 s, kill() it.

        Each step is logged so a wedged worker is debuggable from
        the log alone.
        """
        self._stop_workers([worker])

    def _engine_snapshot(self) -> dict[str, str]:
        """The engine and model a worker spawned now will load (from the config)."""
        from core.backends import availability as _eng
        cfg = self.app.app_config
        model = cfg.get("model") or {}
        engine = _eng.normalise_engine(cfg.get("transcribe_backend"))
        return {
            "spawn_backend": engine,
            "model_name": "scribe_v2" if engine == "scribe" else str(
                (model.get("name") if isinstance(model, dict) else "")
                or cfg.get("whisper_model")
                or ""
            ),
            "spawn_nvidia_model_id": str(cfg.get("nvidia_asr_model_id") or "").strip(),
        }

    def restart_when_idle(self) -> int:
        """Mark every live worker stale: each is replaced once it is idle.

        A worker loads its model and engine once, at spawn, so a saved model or
        engine change only reaches it when it is replaced. stop_all() does that
        at once but hard-stops a running job; this is the gentle form for the
        "let the running job finish" answer. A busy worker keeps its job; the
        first dispatch tick after it is idle retires it (before any new job is
        handed over) and a fresh worker loads the saved model. Returns how many
        workers were marked.
        """
        self._low_memory_warned_batch = False
        marked = 0
        for worker in self.active_workers():
            worker["stale"] = True
            marked += 1
        return marked

    def _retire_stale_idle_workers(self) -> None:
        """Replace every idle worker marked by :meth:`restart_when_idle`."""
        for worker in self.idle_workers():
            if worker.get("stale") and worker in self.app.workers:
                logger.info("Worker %s is stale (model or engine changed); replacing it",
                            worker.get("id", "?"))
                self.retire_worker(worker)

    def stop_all(self, cancel_running: bool = False) -> None:
        """Stop every worker.

        Ask a busy worker to checkpoint by cancelling before shutdown.
        App exit (cancel_running=True) gives that checkpoint more time.
        """
        self._low_memory_warned_batch = False
        for worker in list(self.app.workers):
            worker.pop("restart_after_exit", None)
            if worker.pop("restart_ticket", None) is not None and worker.get("process") is None:
                self.retire_worker(worker)
        workers = self.active_workers() + list(self._retiring)
        wanted = self._engine_snapshot()
        for worker in workers:
            task = worker.get("task")
            if task is None or getattr(task, "status", None) in ("finished", "cancelling", "cancelled", "error"):
                continue
            task._telemetry_stop_reason = (
                "app_closed" if cancel_running
                else "model_changed" if any(key in worker and worker[key] != value for key, value in wanted.items())
                else "other"
            )
        if cancel_running:
            self._stop_workers(workers, cancel_running=True)
        else:
            self._stop_workers(workers)

    # stop_worker()'s step 2 and step 4 waits (seconds).
    STOP_GRACE_S: float = 5.0
    STOP_TERMINATE_S: float = 2.0
    #: The step-2 wait on an app exit that sent a cancel: the window is already hidden, and a
    #: job in its last diarisation / alignment step can still finish or checkpoint.
    EXIT_CANCEL_GRACE_S: float = 15.0

    def _stop_workers(
        self, workers: list[dict[str, Any]], cancel_running: bool = False
    ) -> None:
        """stop_worker()'s steps for several workers at once.

        Each step has one deadline shared by every worker, so N busy workers
        block the Tk thread for at most one grace + one terminate wait, not
        N of each (exit and the model/engine switch used to freeze the
        window 7 s per busy worker).
        """
        live: list[tuple[dict[str, Any], Any]] = []
        already_stopping: list[tuple[dict[str, Any], Any]] = []
        for worker in workers:
            process = worker.get("process")
            if process and process.poll() is None:
                if "cancel_message" in worker:
                    target = worker
                elif worker.get("shutdown_process") is process:
                    target = worker["stop_target"]
                else:
                    target = self._stop_target(worker, process)
                with target["stop_lock"]:
                    if not target.get("stop_started"):
                        target["stop_started"] = True
                        live.append((target, process))
                    elif cancel_running:
                        already_stopping.append((target, process))
        if not live:
            if already_stopping:
                self._wait_for_exit(already_stopping, self.EXIT_CANCEL_GRACE_S)
            return
        shutdown_msg = json.dumps({"action": "shutdown"}) + "\n"
        grace = self.STOP_GRACE_S
        for worker, _process in live:
            cancel_msg = worker["cancel_message"]
            before = [cancel_msg] if cancel_msg else []
            if cancel_msg and cancel_running:
                grace = max(grace, self.EXIT_CANCEL_GRACE_S)
            self._send_shutdown_async(worker, shutdown_msg, before)

        stragglers = self._wait_for_exit(live, grace)
        for worker, process in stragglers:
            logger.info("stop_worker: worker %s ignored shutdown; terminating",
                        worker.get("id", "?"))
            # Tree-terminate, not just process.terminate(): the worker may be
            # blocked inside a grandchild (ffmpeg/ffprobe/demucs) that
            # TerminateProcess would orphan on Windows. _proc walks the whole
            # tree (taskkill /T on Windows, killpg on POSIX).
            self._signal_worker_tree(worker, process, force=False)
        stragglers = self._wait_for_exit(stragglers, self.STOP_TERMINATE_S)
        for worker, process in stragglers:
            logger.warning(
                "stop_worker: worker %s ignored terminate(); killing",
                worker.get("id", "?"),
            )
            self._signal_worker_tree(worker, process, force=True)
        if already_stopping:
            self._wait_for_exit(already_stopping, self.EXIT_CANCEL_GRACE_S)

    @staticmethod
    def _signal_worker_tree(worker: dict[str, Any], process: Any, *, force: bool) -> None:
        previous = worker.get("tree_signal")
        worker["tree_signal"] = "pending"
        try:
            if kill_process_tree(process, force=force):
                worker["tree_signal"] = "sent"
        finally:
            if worker["tree_signal"] == "pending":
                worker["tree_signal"] = previous

    def _stop_target(self, worker: dict[str, Any], process: Any) -> dict[str, Any]:
        """Capture one process on the Tk thread before permitting a helper to stop it."""
        self._close_send_target(worker)
        target = {
            "id": worker.get("id", "?"),
            "process": process,
            "stdin_lock": worker.get("stdin_lock"),
            "cancel_message": self._cancel_message_for_running(worker),
            "stop_lock": threading.Lock(),
        }
        worker["shutdown_process"] = process
        worker["stop_target"] = target
        worker["ready"] = False
        return target

    @staticmethod
    def _cancel_message_for_running(worker: dict[str, Any]) -> str:
        """The cancel line for the task this worker is running ("" if none)."""
        task = worker.get("task")
        if task is None or getattr(task, "status", None) in ("finished", "cancelled", "error"):
            return ""
        return json.dumps({"action": "cancel", "task_id": task_correlation_id(task)}) + "\n"

    def settle_done_on_exit(self, wait_s: float = 2.0) -> int:
        """After :meth:`stop_all` on an app exit: finish the rows of jobs that completed.

        The exit marks the running rows ``interrupted`` and stops the workers; one
        that finishes inside that window has written its output files and sent
        ``done``, but nobody polls events any more, so the row would stay
        ``interrupted`` and the next launch would offer to transcribe the file again.
        This reads the ``done`` events the stopped workers left (waiting at most
        ``wait_s`` for their pipes to end) and finishes those rows.

        Only a ``done`` whose outputs are all non-empty files counts. A run cancelled
        by the exit also ends with ``done`` but lists no outputs and keeps its
        checkpoint, so it stays ``interrupted`` for the resume offer. Returns the
        number of rows finished; never raises.
        """
        app = self.app
        history = getattr(app, "history", None)
        if history is None:
            return 0
        # Quit can beat the scheduled retry after a locked cancellation. The worker
        # has already detached, so its exit event cannot retire the queued row.
        for task in getattr(app, "queue", ()):
            if getattr(task, "status", "") == "cancelled" and getattr(task, "waiting_history_id", 0):
                app._dismiss_waiting_resume(task)
        by_worker: dict[Any, Any] = {}
        for worker in list(app.workers):
            task = worker.get("task")
            # Cancel changes the UI immediately. An attached worker can
            # already have sent its complete result before that click.
            if (task is not None and (getattr(task, "history_id", 0) or getattr(task, "waiting_history_id", 0))
                    and getattr(task, "status", None) not in ("finished", "error")):
                by_worker[worker.get("id")] = (worker, task)
        if not by_worker:
            return 0
        import time as _time
        done: dict[Any, dict[str, Any]] = {}
        waiting = set(by_worker)
        deadline = _time.monotonic() + wait_s
        while waiting:
            left = deadline - _time.monotonic()
            if left <= 0:
                break
            try:
                event = app.worker_events.get(timeout=min(left, 0.2))
            except Empty:
                continue
            wid = event.get("_worker_id")
            if wid not in by_worker:
                continue
            kind = event.get("event")
            worker, current = by_worker[wid]
            if (event.get("_token") or event.get("_pid")) and self.worker_for_event(event) is not worker:
                continue
            if kind == "language_detected" and wid not in done and not self._is_stale_task_event(worker, event):
                current.detected_language = event.get("language", "")
            if kind in ("done", "error", "cancel_saved") and not self._is_stale_task_event(worker, event):
                # A late failure can carry exports too. Prefer the definitive
                # completion if both replies were waiting for the last poll.
                if kind == "done" or (wid not in done and event.get("outputs")):
                    done[wid] = event
            elif kind == "worker_exit":
                proof = event.get("_publication")
                if wid not in done and proof and proof[0] == getattr(current, "run_id", "") and proof[1]:
                    done[wid] = {"outputs": proof[1], "output_receipt": (proof[0], event.get("output_digests"))}
                waiting.discard(wid)
        settled = 0
        reported = False
        for wid, (worker, task) in by_worker.items():
            event = done.get(wid, {})
            try:
                if self._settle_one_done(history, task, event):
                    settled += 1
                    continue
                if getattr(task, "status", None) in ("cancelled", "cancelling"):
                    outputs = event.get("outputs")
                    if not isinstance(outputs, list):
                        outputs = getattr(task, "output_paths", None) or []
                    paths = [p for p in outputs if isinstance(p, str)]
                    if not task.history_id and getattr(task, "waiting_history_id", 0):
                        history.cancel_waiting_transcription(task.waiting_history_id, output_paths=paths)
                    else:
                        history.mark_transcription_cancelled_after_exit(int(task.history_id), paths)
                elif isinstance(event.get("outputs"), list) and event["outputs"]:
                    history.record_interrupted_outputs(
                        int(task.history_id), [p for p in event["outputs"] if isinstance(p, str)],
                    )
                reported |= self._report_exit_cancel(worker, task, event)
            except Exception:  # noqa: BLE001 - the exit must go on
                logger.exception("Could not record the finished job %r on exit",
                                 getattr(task, "file_path", "?"))
        if reported:
            from core import stats as _stats

            _stats.wait_for_posts(self.EXIT_STATS_WAIT_S)
        return settled

    #: How long an app exit waits for the usage-statistics rows of the jobs it stopped.
    EXIT_STATS_WAIT_S: float = 2.0

    def _report_exit_cancel(self, worker: dict[str, Any], task: Any, event: dict[str, Any]) -> bool:
        """Send the ``cancelled`` usage row of a job this exit stopped; True when one was started."""
        status = getattr(task, "status", None)
        run_key = getattr(task, "start_time", None)
        if status in ("finished", "error") or getattr(task, "_failure_stats_posted_for", object()) == run_key:
            return False
        from core.failure_clue import outcome_clue

        task._failure_stats_posted_for = run_key
        if event.get("event") == "done":
            task.failure_clue = outcome_clue(event)
        if status not in ("cancelled", "cancelling"):  # the exit stopped it, not the person's own Cancel
            task.recovery_note = APP_STOP_NOTE
        return self._post_usage_stats(task, 0, 0.0, worker, status="cancelled")

    def _salvage_error_with_outputs(
        self, worker: dict[str, Any], failed: Any, event: dict[str, Any], message: Any
    ) -> bool:
        """Finish a task as a success when its worker reports an ``error``
        after the output files were already written.

        The worker lists the files in the event's ``outputs``; when that set is
        complete (the same check the ``worker_exit`` salvage uses) the
        transcript is done and the late failure is only logged. Returns True
        when the task was finished here.
        """
        outs = event.get("outputs")
        if event.get("recovery_only") is True:
            return False
        if not (isinstance(outs, list) and outs) or getattr(failed, "status", None) not in ("running", "paused"):
            return False
        previous = getattr(failed, "output_paths", None)
        failed.output_paths = [str(p) for p in outs]
        if not self._are_outputs_complete(failed):
            failed.output_paths = previous
            return False
        # A partial set (an error during the export steps) is not a delivered
        # result: only when every format this run was dispatched to write is
        # among the files may it be reported finished — the same rule the
        # Cancel path applies (test_cancel_with_only_some_formats_written_
        # stays_cancelled). A no-speech run writes empty files on purpose, and
        # a task without a stamped format list (an older dispatcher) keeps the
        # existence-only check above.
        if (
            not getattr(failed, "no_speech", False)
            and getattr(failed, "output_formats", None) is not None
            and not self._written_outputs_cover_formats(failed)
        ):
            failed.output_paths = previous
            return False
        failed.status = "finished"
        failed._export_proof = event.get("output_receipt")
        failed.recovery_note = (
            f"Worker reported an error after writing all outputs: {_short_message(message)}"
        )
        logger.warning(
            "Worker error for task %s after complete outputs: salvaging as success (%s)",
            event.get("task_id", "?"), message,
        )
        self.app.log(for_details(f"{message} (the output files are complete and were kept)"))
        self.finish_task(worker, keep_status=False)
        return True

    @staticmethod
    def _adopt_owned_checkpoint(task: Any) -> None:
        """Offer Resume for a job whose worker died without reporting its checkpoint.

        Only the worker's error event names the receipt of its last periodic checkpoint;
        after a hard kill there is no event. The run id the app sent is written into every
        checkpoint of that run, so a resumable checkpoint carrying it is this job's own.
        The receipt then travels like a worker-reported one: the row's Resume uses it and
        the failed history row keeps it for the launch offer. Another run's checkpoint is
        taken only if explicitly selected for Resume and still verified on disk.
        Validation reads the header and body without changing either. A lookup
        failure leaves the row as an ordinary error with Re-run.
        """
        try:
            from core._checkpoint import (
                load_legacy_progress, load_owned_checkpoint, load_selected_checkpoint, resume_checkpoint_id,
            )

            if not _folders_answer(task):
                return  # the checkpoint stays on disk for the next-launch offer
            data = load_owned_checkpoint(task.file_path, getattr(task, "run_id", ""))
            if data is None and getattr(task, "resume", False):
                predecessor = (getattr(task, "resume_from_checkpoint", "")
                               or getattr(task, "resume_offer_token", ""))
                if isinstance(predecessor, str) and len(predecessor) == 64 and not getattr(task, "resume_from_checkpoint", ""):
                    data = load_legacy_progress(task.file_path, predecessor)
                    if data is not None:
                        task.resume_legacy_digest = predecessor
                else:
                    data = load_selected_checkpoint(task.file_path, predecessor)
            if data is None:
                if _resume_source_missing(task):
                    keep_unused_resume(task)  # the saved part is good again once the recording is back
                return
            task.resume_checkpoint_id = resume_checkpoint_id(data.get("resume_id"))
            if data.get("backend") == "faster_whisper" and not data.get("transcription_completed"):
                task.partial_model = data.get("model_name") or ""
            # The worker may have picked the default track itself; the resume must ask for the same one.
            track = audio_ordinal(data.get("audio_track"))
            if track is not None:
                task.audio_track = track
        except Exception:  # noqa: BLE001 - the checkpoint stays on disk for the next-launch offer
            logger.warning("Could not look up the checkpoint of a dead worker", exc_info=True)

    @staticmethod
    def _accept_exit_publication(task: Any, event: dict[str, Any]) -> bool:
        """Only a verified publication for this run can supersede Pause or Cancel."""
        proof = event.get("_publication")
        if (getattr(task, "status", None) not in ("running", "paused", "cancelling", "cancelled")
                or not proof or not proof[0] or proof[0] != getattr(task, "run_id", "") or not proof[1]):
            return False
        task.output_paths = proof[1]
        task._export_proof = proof[0], event.get("output_digests")
        return True

    def _recover_exit_outputs(self, task: Any, event: dict[str, Any]) -> bool:
        task._found_outputs = []
        if self._accept_exit_publication(task, event):
            return True
        if getattr(task, "status", None) != "running":
            return False
        if getattr(task, "output_paths", None) or (
            getattr(self.app, "history", None) is not None and getattr(task, "history_id", 0)
        ):
            return self._are_outputs_complete(task)
        if getattr(task, "run_id", ""):
            # Without History, offer candidates without claiming delivery.
            self._check_outputs(task, candidates_only=True)
        return False

    def _are_outputs_complete(self, task: Any) -> bool:
        """Returns True if the output files expected for this task exist on disk.

        Only a salvage check for a worker that exited without "done": whatever goes wrong
        here must fall back to the normal error path, never break the worker_exit handling
        (an exception left the task "running" until the dead-worker deadline).
        """
        return self._check_outputs(task, candidates_only=False)

    def _check_outputs(self, task: Any, *, candidates_only: bool) -> bool:
        try:
            if not _folders_answer(task):
                return False
            return self._outputs_complete_unchecked(task, candidates_only=candidates_only)
        except Exception:  # noqa: BLE001 - fail-safe: the caller then records the error as before
            logger.warning("Output check after a worker exit failed; recording the run as failed",
                           exc_info=True)
            return False

    def _outputs_complete_unchecked(self, task: Any, *, candidates_only: bool = False) -> bool:
        # Mirror the fallback logic in finish_task to derive expected paths
        # if the worker crashed before sending the 'done' event (and output_paths).
        written = getattr(task, "output_paths", None)
        if written is not None and not written and getattr(task, "no_speech", False):
            return True  # compatibility with older workers that skipped empty exports
        derived = not written
        start_time = getattr(task, "start_time", 0.0)
        previous = getattr(task, "_pre_dispatch_outputs", None)
        not_before = start_time or None
        if not_before is not None and (previous is not None or not derived):
            not_before -= 2.0  # Allow coarse or skewed filesystem clocks with ownership evidence.
        if written:
            paths = list(written)
        else:
            paths = self._default_output_paths(task)
            if not paths:
                return False
            if getattr(task, "preserve_existing_run", False) and not getattr(task, "retry_output_id", ""):
                # A relocated run shares the replacement's stem. A recent
                # export at that stem can belong to the earlier run.
                return False
            paths = _newest_output_set(
                paths, task.file_path, not_before=not_before, previous_outputs=previous or (),
            )

        no_speech = bool(getattr(task, "no_speech", False))
        if not paths:
            return False

        try:
            for p in paths:
                try:
                    if not (os.path.getsize(p) > 0 or no_speech):
                        return False
                    if not_before is not None and os.path.getmtime(p) < not_before:
                        return False
                except OSError:
                    return False  # a missing file: the set is not complete
            if derived:
                from core.paths import output_claim_path

                # An exclusive copy can be visible before the last byte.
                # A crash during publication leaves its reservation intact.
                for path in paths:
                    try:
                        os.lstat(output_claim_path(path))
                    except FileNotFoundError:
                        continue
                    return False
                history = getattr(self.app, "history", None)
                row_id = getattr(task, "history_id", 0)
                check = getattr(history, "can_infer_outputs", None)
                if row_id and callable(check) and not check(row_id, paths, previous or ()):
                    return False
                if candidates_only or (row_id and getattr(task, "run_id", "")):
                    # Neither timestamps nor an empty pre-dispatch snapshot
                    # identify the writer. Keep the candidate out of outputs.
                    task._found_outputs = paths
                    return False
                # finish_task's own fallback derives names from the CONFIG formats only; hand it
                # the files this task really wrote so history records all of them.
                task.output_paths = paths
            return True
        except OSError:
            return False

    def _default_output_paths(self, task: Any) -> list[str]:
        file_path = getattr(task, "file_path", None)
        settings = getattr(task, "task_settings", None)
        retry_id = getattr(task, "retry_output_id", "")
        if not file_path or (not retry_id and isinstance(settings, dict) and (
            settings.get("output_filename_template") or "{base}.{ext}"
        ) != "{base}.{ext}"):
            return []  # Custom names require the worker's authoritative paths.
        base = task_output_stem(file_path, retry_id)
        if getattr(task, "whisper_task", "") == "translate":
            base += TRANSLATED_SUFFIX
        formats = getattr(task, "output_formats", None)
        if formats is None:
            formats = self.app.app_config.get("output_formats") or ["srt", "json"]
        from core.writers import extension_for

        if "smtv_docx" in formats:
            # The writer supplies a language-dependent name for this format.
            # Only the reported paths can identify the complete set.
            return []
        return [f"{base}.{extension_for(str(fmt))}" for fmt in formats]

    def _snapshot_previous_outputs(self, task: Any) -> tuple[str, ...] | None:
        """Capture names we must exclude from mtime-based crash recovery."""
        paths = self._default_output_paths(task)
        if not paths:
            return None
        folder, name = os.path.split(paths[0])
        stem = unicodedata.normalize("NFC", os.path.splitext(name)[0])
        extensions = "|".join(sorted({re.escape(os.path.splitext(path)[1]) for path in paths}))
        pattern = re.compile(rf"{re.escape(stem)}(?: \([1-9][0-9]{{0,4}}\))?(?:{extensions})", re.IGNORECASE)
        try:
            with os.scandir(folder or ".") as entries:
                return tuple(os.path.join(folder, entry.name) for entry in entries
                             if pattern.fullmatch(unicodedata.normalize("NFC", entry.name)))
        except (OSError, ValueError):
            # Keep dispatch usable when listing this directory is denied.
            return None

    def _settle_one_done(self, history: Any, task: Any, event: dict[str, Any]) -> bool:
        if event.get("recovery_only") is True:
            return False
        outputs = event.get("outputs")
        no_speech = bool(event.get("no_speech"))
        if not isinstance(outputs, list) or (not outputs and not no_speech):
            return False  # cancelled by the exit (or no files): the checkpoint is the record
        paths = [str(p) for p in outputs]
        if not no_speech and (
            getattr(task, "output_formats", None) is not None or event.get("cancelled") is True
            or event.get("event") == "error"
            or getattr(task, "status", None) in ("cancelling", "cancelled")
        ) and not self._written_outputs_cover_formats(task, paths):
            return False
        # No-speech exports may be zero bytes. Older workers also sent an
        # empty list; every listed file must still exist either way.
        try:
            complete = all(os.path.getsize(p) > 0 or no_speech for p in paths)
        except OSError:
            complete = False
        if not complete:
            return False
        task.output_paths = paths
        waiting_id = getattr(task, "waiting_history_id", 0) if not task.history_id else 0
        _apply_done_metadata(task, event)
        task.no_speech = no_speech
        word_count, _duration = self._derive_transcript_stats(task)
        import time as _time
        started = getattr(task, "start_time", None)
        elapsed = (_time.time() - started) if started else 0.0
        # The same facts finish_task records: the language detected while the
        # job ran (its row started with "" for Auto), speed, device and model.
        fields = dict(
            output_paths=paths, duration_seconds=elapsed, word_count=word_count,
            error=_finished_note(task),
            language=_reported_language(task),
            speed_x=float(getattr(task, "speed_x", 0.0) or 0.0),
            device=str(getattr(task, "speed_device", "") or ""),
            model=str(getattr(task, "speed_model", "") or ""),
            audio_track=audio_ordinal(getattr(task, "audio_track", None)),
        )
        if waiting_id:
            fields["waiting_path"] = task.file_path
        row_id = waiting_id or task.history_id
        try:
            ok = bool(history.mark_transcription_finished_after_exit(int(row_id), **fields))
        except Exception:
            from core import output_receipt

            history.defer_finish(row_id, receipt=output_receipt.retain(task), **fields)
            raise
        if ok:
            _adopt_waiting_row(task)
            original = getattr(task, "comparison_source", None)
            if original:
                try:
                    result = task_transcript_json(task, must_exist=True)
                    if result and not _same_file(original, result):
                        history.record_transcript_comparison(original, result)
                except Exception:
                    logger.exception("Could not link the completed comparison on exit")
            logger.info("Job finished while the app was closing; recorded as finished: %s",
                        getattr(task, "file_path", "?"))
        return ok

    def _send_shutdown_async(
        self, worker: dict[str, Any], message: str, before: list[str] | None = None
    ) -> None:
        """Write the shutdown line (after any ``before`` lines) off the Tk thread.

        One thread writes them in order, so a cancel can never trail the
        shutdown. A failed write is logged and does not stop the next line.
        """
        worker_id = worker.get("id", "?")
        target = {
            "id": worker_id, "process": worker.get("process"),
            "stdin_lock": worker.get("stdin_lock"),
        }

        def _async_shutdown() -> None:
            for line in [*(before or []), message]:
                try:
                    self._locked_stdin_write(target, line)
                except Exception:
                    logger.debug(
                        "stop_worker: stdin write failed for worker %s",
                        worker_id, exc_info=True,
                    )
        threading.Thread(
            target=_async_shutdown, name=f"shutdown-w{worker_id}", daemon=True,
        ).start()

    @staticmethod
    def _wait_for_exit(
        live: list[tuple[dict[str, Any], Any]], budget_s: float,
    ) -> list[tuple[dict[str, Any], Any]]:
        """Wait until ``budget_s`` from now; return the workers still running."""
        import time as _time
        deadline = _time.monotonic() + budget_s
        left: list[tuple[dict[str, Any], Any]] = []
        for worker, process in live:
            try:
                process.wait(timeout=max(0.0, deadline - _time.monotonic()))
            except subprocess.TimeoutExpired:
                left.append((worker, process))
        return left

    def restart_worker(self, worker: dict[str, Any]) -> None:
        live = worker.get("task")
        process = worker.get("process")
        if live is not None and process is not None and getattr(live, "status", None) not in (
            "finished", "error", "cancelled",
        ):
            # Keep the task routable until its queued terminal event or the
            # process exit. Either may establish a real result or failure.
            worker["restart_after_exit"] = process
            self.stop_worker(worker)
            return
        if live is not None:
            # Never silently drop a live task: every in-file call site
            # happens to call this only when the slot is already empty,
            # but a future caller must not be able to orphan a task with
            # zero cleanup by accident. Preserve an already-terminal
            # status (finish_task keeps it under keep_status=True).
            try:
                if getattr(live, "status", None) not in (
                    "finished", "error", "cancelled",
                ):
                    live.status = "error"
                    _mark_stopped_early(live)
                self.finish_task(worker, keep_status=True)
            except Exception:  # noqa: BLE001 - teardown must not raise
                logger.exception(
                    "Failed to finish task on worker %s during restart",
                    worker.get("id", "?"),
                )
            # finish_task() retires (and un-registers) a temporary worker
            # when no waiting task is left — restarting such a removed
            # worker would orphan it (see the poll() watchdog guard), so
            # do not schedule a restart for it.
            if worker not in self.app.workers:
                return
        self.stop_worker(worker)
        self._schedule_worker_restart(worker)

    def _schedule_worker_restart(self, worker: dict[str, Any]) -> None:
        worker["process"] = None
        worker["ready"] = False
        self._clear_stall(worker)
        worker.pop("work", None)
        worker["task"] = None
        self.app.model_loading = True
        ticket = worker["restart_ticket"] = object()

        def restart() -> None:
            if (worker in self.app.workers and worker.get("restart_ticket") is ticket
                    and not getattr(self.app, "_closing", False)):
                self.start_worker(worker, temporary=worker.get("temporary", False))

        self.app.after(300, restart)

    def retire_worker(self, worker: dict[str, Any]) -> None:
        worker.pop("restart_after_exit", None)
        worker.pop("restart_ticket", None)
        self._release_pending_load(worker, success=False)
        live = worker.get("task")
        process = worker.get("process")
        if live is not None and process is not None and getattr(live, "status", None) not in (
            "finished", "error", "cancelled",
        ):
            worker["ready"] = False
            if process.poll() is None and worker.get("shutdown_process") is not process:
                self._stop_target(worker, process)
                self._stop_in_background(worker, process, keep_tracked=True)
            return
        if live is not None:
            # Checkpoint verification and history can block on disk. Start
            # stopping an expired Cancel before either, without waiting for exit.
            if (_user_cancelled(live) and process is not None and process.poll() is None
                    and worker.get("shutdown_process") is not process):
                self._stop_target(worker, process)
                self._stop_in_background(worker, process, keep_tracked=True)
            # Same guarantee as restart_worker: dropping worker["task"]
            # directly would leave a terminal status unset and a history
            # row open. finish_task (keep_status=True) closes both while
            # preserving an already-terminal status.
            try:
                if getattr(live, "status", None) not in (
                    "finished", "error", "cancelled",
                ):
                    live.status = "error"
                    _mark_stopped_early(live)
                self.finish_task(worker, keep_status=True)
            except Exception:  # noqa: BLE001 - teardown must not raise
                logger.exception(
                    "Failed to finish task on worker %s during retire",
                    worker.get("id", "?"),
                )
            # finish_task() may already have retired (removed) a
            # temporary worker with nothing waiting; its retire already
            # stopped the process and refreshed state, so there is
            # nothing left to do.
            if worker not in self.app.workers:
                return
        process = worker.get("process")
        worker["process"] = None
        worker["ready"] = False
        self._clear_stall(worker)
        worker.pop("work", None)
        worker["task"] = None
        if worker in self.app.workers:
            self.app.workers.remove(worker)
        self.update_model_state()
        if (process is not None and process.poll() is None
                and worker.get("shutdown_process") is not process):
            self._stop_in_background(worker, process)

    def _stop_in_background(self, worker: dict[str, Any], process: Any, *, keep_tracked: bool = False) -> None:
        """stop_worker() for a retired worker, off the Tk thread.

        retire_worker runs inside poll() after every job that ends a
        temporary worker; the shutdown wait (up to STOP_GRACE_S +
        STOP_TERMINATE_S) froze the window for that long.
        """
        target = worker.get("stop_target") if keep_tracked else None
        if target is None or target["process"] is not process:
            target = self._stop_target(worker, process)
        self._retiring.append(target)

        def _stop() -> None:
            try:
                self._stop_workers([target])
            except Exception:  # noqa: BLE001 - a helper thread must not die loudly
                logger.exception("Stopping retired worker %s failed", target["id"])
            finally:
                self._retiring.remove(target)

        threading.Thread(
            target=_stop, name=f"retire-w{target['id']}", daemon=True,
        ).start()

    # Routing -----------------------------------------------------------------
    def worker_for_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Match event → worker.

        Audit A4 — prefer token match when both sides carry one
        (worker spawned with WHISPER_WORKER_TOKEN). Fall back to
        PID + worker_id for the worker_exit synthetic event the
        reader fires when the subprocess dies (which can no longer
        echo its own token at that point if it hard-crashed).
        """
        token = event.get("_token")
        if token:
            for worker in self.app.workers:
                if worker.get("token") == token:
                    return worker
            # A token was present but matched no current worker: this
            # event belongs to an instance that has since been restarted
            # (start_worker assigns a fresh token, "so stale events from
            # the dead instance can't survive") or removed. Falling
            # through to the PID+worker-id match below would defeat
            # exactly the protection the token exists for -- Windows can
            # recycle a PID quickly enough that a dead worker's lingering
            # queued event matches the id+PID of its own freshly-
            # restarted replacement, crediting the live task with a dead
            # task's progress/done.
            return None
        # Legacy / synthetic path — only for events with no token at all
        # (an old worker binary spawned before WHISPER_WORKER_TOKEN, or a
        # parent that hasn't set the env var).
        for worker in self.app.workers:
            process = worker.get("process")
            if (
                worker["id"] == event.get("_worker_id")
                and process
                and process.pid == event.get("_pid")
            ):
                return worker
        return None

    def _is_stale_task_event(
        self, worker: dict[str, Any], event: dict[str, Any]
    ) -> bool:
        """True when ``event`` targets a DIFFERENT task than the one currently
        in ``worker["task"]``.

        ``worker_for_event`` only identifies the correct *worker*; when a
        worker slot is reused, a stale/duplicate event for an OLDER task (or
        a synthetic dispatch-failure that lands late) can otherwise be
        misapplied to the NEWER task now sitting in that slot. Only events
        that actually carry a non-empty ``task_id`` can be checked — id-less
        events (old workers, generic worker errors) keep the historical
        apply-to-current-task behaviour. Never raises.
        """
        try:
            event_id = event.get("task_id")
            if not event_id:
                return False
            task = worker.get("task")
            if task is None:
                return False
            expected = task_correlation_id(task)
            return str(event_id) != str(expected)
        except Exception:  # noqa: BLE001 - never break poll on a guard
            return False

    #: How long (s) no extra worker is spawned next to a live one after a
    #: worker failed to start (for example out of memory on a second model copy).
    SPAWN_HOLD_S: float = 60.0

    def _retire_failed_worker_if_others_healthy(self, failed: dict[str, Any]) -> bool:
        """Keep healthy workers when ONE worker failed to start.

        A worker is healthy when it is ready and its process is alive. With such a
        peer only the failed worker is retired (its own task, if any, ends
        as an error): a second worker that cannot load its model copy (out
        of memory) must not hard-stop and fail a running job. Returns True
        when it did so; False means no worker is healthy and the caller
        runs the full teardown.
        """
        def _alive(w: dict[str, Any]) -> bool:
            proc = w.get("process")
            return proc is None or proc.poll() is None

        # Healthy = ready (a running job implies ready) with a live process. A
        # worker that holds a task but never became ready is only waiting
        # for its own model load, so it does not count.
        healthy = [
            w for w in self.app.workers
            if w is not failed and not w.get("lan_worker") and w.get("ready") and _alive(w)
        ]
        if not healthy:
            return False
        otask = failed.get("task")
        if otask is not None and getattr(otask, "status", None) not in (
            "finished", "error", "cancelled",
        ):
            otask.status = "error"
            if not getattr(otask, "error_reason", ""):
                otask.error_reason = _(
                    "The transcription engine or model could not start; "
                    "try the file again."
                )
        import time as _time
        self._spawn_hold_until = _time.monotonic() + self.SPAWN_HOLD_S
        logger.warning(
            "Worker %s failed to start; keeping %d healthy worker(s) running",
            failed.get("id", "?"), len(healthy),
        )
        # retire_worker clears worker["process"] before its UI refresh, so keep
        # our own reference to stop the process if that refresh raises.
        process = failed.get("process")
        try:
            self.retire_worker(failed)
        except Exception:  # noqa: BLE001 - the startup_error handler must never raise
            # retire_worker finishes the failed worker's own task first; what
            # can still fail afterwards is the UI refresh. Make sure the
            # worker is gone and its process is stopped regardless.
            logger.exception("Retiring failed worker %s raised", failed.get("id", "?"))
            failed["process"] = None
            failed["ready"] = False
            if failed in self.app.workers:
                self.app.workers.remove(failed)
            if process is not None and process.poll() is None:
                try:
                    self._stop_in_background(failed, process)
                except Exception:  # noqa: BLE001
                    logger.exception("Could not stop failed worker %s", failed.get("id", "?"))
        return True

    def _note_failed_start(self, failed: dict[str, Any], code: object = None, *, memory: bool = False,
                           event: dict[str, Any] | None = None) -> bool:
        """A worker ended before it was ready. The second time in a row with none working,
        the waiting jobs end: dispatch would otherwise start workers for as long as one
        waits, with the same box or question each time. True when jobs were ended.

        Parallel workers that die together are one time: those that were loading beside the last
        counted failure do not count, or two of them would end every job without a second try."""
        app = self.app
        import time as _time
        remote = bool(failed.get("lan_worker"))
        if remote:
            # The only LAN worker died before accepting a command. Its retry
            # budget is independent of the local model, even during setup.
            self._failed_lan_starts += 1
            if self._failed_lan_starts < 2:
                return False
        elif self.ready_workers():
            # The working one takes the jobs; no extra worker for a while, as after startup_error.
            self._spawn_hold_until = _time.monotonic() + self.SPAWN_HOLD_S
            return False
        elif getattr(app, "model_setup_running", False) or getattr(app, "_model_setup_scheduled", False):
            return False  # the setup may still supply the model
        else:
            if failed.get("token") in self._round_tokens:
                return False
            self._round_tokens = {w.get("token") for w in app.workers if w is not failed}
            self._failed_starts += 1
            if self._failed_starts < 2:
                return False
        waiting = [t for t in app.queue if t.status == "waiting" and _task_loader(t)[1] == remote]
        for task in waiting:
            if remote:
                task.lan_code = ""
            task.status = "error"
            task.end_time = _time.time()
            task.failed_backend = str(failed.get("spawn_backend") or "")
            task.error_reason = _processor_error(task, code) or _exit_reason(event or {}, starting=True)
            if memory or failed.get("killed_for_memory") or (event and _memory_clue(event)):
                task.error_reason = OUT_OF_MEMORY_NOTE
                task.failed_model = str(failed.get("model_name") or "")
            _end_unstarted(app, task)
            app.log(_failed_line(task, f"{task.file_path}: {task.error_reason}"))
        if waiting:
            app.refresh()
        return bool(waiting)

    def _stop_workers_after_startup_error(self, failed: dict[str, Any]) -> None:
        """Retire the failed worker and cancel siblings still starting up."""
        for other in list(self.app.workers):
            if other.get("lan_worker"):
                continue
            otask = other.get("task")
            try:
                if other is failed and otask is not None and getattr(otask, "status", None) not in (
                    "finished", "error", "cancelled",
                ):
                    otask.status = "error"
                    if not getattr(otask, "error_reason", ""):
                        otask.error_reason = _(
                            "The transcription engine or model could not start; "
                            "try the file again."
                        )
                self.retire_worker(other)
            except Exception:  # noqa: BLE001 - teardown must not wedge poll
                logger.exception(
                    "Failed to finish orphaned task on worker %s during "
                    "startup_error teardown",
                    other.get("id", "?"),
                )

    # Audit D8: if a worker stops emitting events (including the
    # 5-second heartbeat) for this long, declare it wedged + restart.
    # 30 s easily covers a normal model load (~10 s on CPU) and any
    # one-segment Whisper transcribe burst, but catches a deadlocked
    # worker before the user has to kill the app.
    #
    # 1200 s (was 120 s) is defence-in-depth on top of the progress-
    # callback wiring through diarisation (see core/transcriber.py
    # _run_post_pipeline). Long files (3 h+) can momentarily have a
    # sherpa-onnx tick rate below one event per 30 s, even with the
    # progress callback connected; 1200 s keeps the watchdog useful
    # for genuinely wedged workers while no longer killing healthy
    # long-running diarisation passes mid-job, especially on slow
    # Mac environments (like virtual machines).
    LIVENESS_TIMEOUT_S: float = 1200.0 if sys.platform == "darwin" else 120.0

    def _needs_poll(self) -> bool:
        """True while any worker still has something for poll() to handle.

        A worker whose process has already died keeps its ``process`` until
        poll() handles its worker_exit, which the reader thread queues only
        after the stdout pipe closes (a grandchild can hold it open). Polling
        only while a process is alive dropped that event: the task stayed
        "running" and an ensure_worker_ready() wait was never released.
        """
        if not self.app.worker_events.empty():
            return True
        return any(
            w.get("process") is not None or w.get("task") is not None
            for w in self.app.workers
        )

    def poll(self) -> None:
        # This invocation consumes the scheduled slot; the re-arm in
        # ``finally`` (or a start_worker) books exactly one more (Audit
        # P2-1). An exception still reaches Tk's report_callback_exception,
        # but it can no longer stop the loop.
        self._poll_scheduled = False
        outer, self._polling = self._polling, True
        try:
            self._poll_once()
        finally:
            self._polling = outer
            if self._needs_poll():
                self._ensure_poll_scheduled()

    _polling: bool = False

    def poll_behind_window(self) -> None:
        """Take in events while a native window of macOS keeps :meth:`poll` from running.

        Not when an event is being handled and opened that window. The timer of
        ``poll`` stays booked, so this must not book another."""
        if self._polling:
            return
        self._polling = True
        try:
            self._poll_once(opens_no_window=True)
        finally:
            self._polling = False

    def _next_event_opens_window(self) -> bool:
        """True when the next event leads to a question or a window; only Tk's thread takes events."""
        events = self.app.worker_events
        with events.mutex:
            event = events.queue[0] if events.queue else {}
        kind = event.get("event")
        if kind == "startup_error":
            return True
        if kind == "ready":
            return bool(event.get("downgraded")) and not self.app.app_config.get("cpu_warning_shown")
        worker = self.worker_for_event(event) if kind == "done" else None
        return bool(worker and getattr(worker.get("task"), "open_when_done", False))

    # poll() runs every 100 ms while a worker is busy. A much longer gap means
    # this process itself was not running: the computer slept (Windows'
    # monotonic clock keeps counting through sleep) or the GUI thread hung.
    # Worker silence measured across such a gap says nothing about the worker,
    # so the gap is excused: only the silence before and after it counts.
    SUSPEND_GAP_S: float = 5.0

    def _restart_liveness_after_gap(self, now: float) -> None:
        last_poll = getattr(self, "_last_poll_at", None)
        self._last_poll_at = now
        if last_poll is None:
            return
        gap = now - last_poll
        if gap <= self.SUSPEND_GAP_S:
            return
        excused = 0
        for w in self.app.workers:
            last = float(w.get("last_event_at") or 0.0)
            # A worker stamped after the last poll (spawned while polling was
            # idle) was not silent through the gap.
            if last and last <= last_poll:
                w["last_event_at"] = last + gap
                excused += 1
            for clock in (w.get("pace"), w.get("cancel_wait"), w.get("work")):
                if clock is not None:
                    clock["at"] += gap
        if excused and gap > 30.0:
            logger.info(
                "No poll for %.0f s (system sleep or a stalled GUI); not counted as "
                "silence for %d worker(s)", gap, excused,
            )

    def _accept_worker_text(self, worker: dict[str, Any], event_type: str, event: dict[str, Any]) -> None:
        if event_type == "pdf_cues":
            current = worker.get("task")
            if (current and not self._is_stale_task_event(worker, event)
                    and event.get("run_id") == current.run_id
                    and event.get("index") == len(current._pdf_parts)
                    and isinstance(event.get("data"), str)):
                current._pdf_parts.append(event["data"])
        elif event_type == "cues":
            if (worker["task"] and not self._is_stale_task_event(worker, event)
                    and event.get("run_id") == worker["task"].run_id):
                from app.domain.draft_text import accept
                try:
                    accept(worker["task"], event["first"], event["items"])
                except Exception:
                    logger.debug("Invalid draft batch", exc_info=True)
        elif event_type == "cancel_saved":
            if worker["task"] and _user_cancelled(worker["task"]) and not self._is_stale_task_event(worker, event):
                worker["task"].output_paths = event["outputs"]
        elif event_type == "text_kept":
            if worker["task"] and not self._is_stale_task_event(worker, event):
                task = worker["task"]
                if "channel_saved" in event:
                    if getattr(task, "separate_channels", False) and event.get("run_id") == task.run_id:
                        task.channel_saved = event["channel_saved"] is True
                        task.partial_model = worker.get("model_name") or ""
                else:
                    task.kept_text = str(event.get("path") or "")

    def _poll_once(self, opens_no_window: bool = False) -> None:
        app = self.app
        import time as _time
        now = _time.monotonic()
        self._restart_liveness_after_gap(now)
        while True:
            if opens_no_window and self._next_event_opens_window():
                break
            try:
                event = app.worker_events.get_nowait()
            except Empty:
                break

            event_type = event.get("event")
            worker = self.worker_for_event(event)
            if not worker:
                # An unroutable event (worker restarted/removed since it
                # was queued, or a stale token) is silently dropped below
                # this point -- including "done", which can carry a
                # genuinely completed transcription's outputs/word_count.
                # A log line is the difference between recoverable-and-
                # visible and invisible data loss (contrast
                # control_unmatched, which was already logged).
                if event_type in _LATE_EVENTS and (
                    event_type == "heartbeat" or event.get("return_code") in (0, None)
                ):
                    # Not data loss: a retired worker (the extra one a parallel
                    # batch used) is removed from app.workers before its process
                    # has stopped, and its reader thread still queues the last
                    # heartbeats and the worker_exit. Neither carries a result
                    # and nothing waits for a worker that is no longer tracked. A
                    # worker_exit with a non-zero code (a crash, -9) stays a warning.
                    logger.debug(
                        "Ignoring late %r event from a worker that is no longer "
                        "tracked (worker_id=%r pid=%r)",
                        event_type, event.get("_worker_id"), event.get("_pid"),
                    )
                    continue
                logger.warning(
                    "Dropping unroutable worker event %r (no matching "
                    "worker for worker_id=%r pid=%r token=%r)%s",
                    event_type, event.get("_worker_id"), event.get("_pid"),
                    bool(event.get("_token")),
                    (f"; exit code {event.get('return_code')!r}"
                     if event_type == "worker_exit" else ""),
                )
                continue

            if (event_type == "worker_exit"
                    and (worker.get("stop_target") or {}).get("tree_signal") == "pending"):
                # A background retire can reap the process before its tree
                # signal result has been recorded. Keep the exit routable.
                app.worker_events.put(event)
                break

            # Audit D8: any event counts as liveness.
            worker["last_event_at"] = now
            if (event_type in {"heartbeat", "progress"} and worker.get("task") is not None
                    and event.get("run_id") in (None, getattr(worker["task"], "run_id", None))):
                try:
                    from core.failure_clue import BASE_FIELDS, sanitise_clue
                    context = sanitise_clue(event)
                    if "last_stage" in event and event.get("run_id") == getattr(worker["task"], "run_id", None):
                        stage = context.get("last_stage", "")
                        if stage == "language":
                            from core.language_models import running_row
                            if getattr(worker["task"], "resume", False) or running_row(worker.get("model_name") or ""):
                                stage = "transcribe"
                        worker["task"].opening_stage = stage
                    worker.setdefault("run_context", {}).update(
                        {k: v for k, v in context.items() if k in event and k not in BASE_FIELDS})
                except Exception:  # noqa: BLE001
                    logger.debug("Could not retain worker context", exc_info=True)
            try:
                self._observe_work(worker, now, event)
            except Exception:
                logger.debug("Invalid activity event", exc_info=True)
            if event_type == "heartbeat":
                # Pure liveness — already recorded above.
                continue

            try:
                if event_type == "log":
                    if is_benign_worker_noise(event.get("message")):
                        logger.info("Worker %s: %s", worker.get("id"), event.get("message"))
                    elif event.get("raw"):
                        app.log(for_details(event.get("message", "")))  # a traceback or a library's own print
                    else:
                        app.model_status(event.get("message", ""))
                elif event_type in ("pdf_cues", "cues", "cancel_saved", "text_kept"):
                    self._accept_worker_text(worker, event_type, event)
                elif event_type == "scribe_length":
                    task = worker.get("task")
                    seconds = event.get("seconds")
                    if (task and worker.get("spawn_backend") == "scribe" and event.get("run_id") == task.run_id
                            and not self._is_stale_task_event(worker, event) and type(seconds) is int
                            and 0 < seconds <= 14400):
                        task.waiting_scribe = True
                        worker["scribe_question"] = (task, seconds)
                elif event_type == "low_memory":
                    self._show_low_memory_warning(worker, event)
                elif event_type == "ready":
                    if (worker.get("shutdown_process") is worker.get("process") is not None
                            or worker.get("transport_failed")):
                        continue
                    worker["ready"] = True
                    worker["loaded"] = True
                    if worker.get("lan_worker"):
                        self._failed_lan_starts = 0
                    else:
                        self._failed_starts = 0
                    # R3: the worker's ready event additively carries the device
                    # it actually loaded onto. .get() defaults keep an OLD worker
                    # (no device fields) working — it just leaves these blank.
                    worker["device"] = str(event.get("device", "") or "")
                    worker["compute_type"] = str(event.get("compute_type", "") or "")
                    worker["requested_device"] = str(
                        event.get("requested_device", "") or ""
                    )
                    worker["downgraded"] = bool(event.get("downgraded", False))
                    worker["fallback_reason"] = str(event.get("fallback_reason") or "")
                    worker["single_gpu_worker"] = event.get("single_gpu_worker") is True
                    # If this is the worker an ensure_worker_ready() call is
                    # awaiting, unblock it (headless Event) and close its modal
                    # FIRST: the badge refresh below can open the one-time CPU
                    # warning, and a modal opened while the loading dialog is
                    # still up left that dialog spinning until it was answered.
                    self._release_pending_load(worker, success=True)
                    self.update_model_state()
                elif event_type == "startup_error":
                    # A loader stopped by the picker may have read the next
                    # selection before seeing shutdown. Its exit still drains.
                    if ((worker.get("task") is None or _user_cancelled(worker.get("task")))
                            and worker.get("process") is not None and worker.get("shutdown_process") is worker["process"]):
                        self._release_pending_load(worker, success=False)
                        continue
                    self._clear_stall(worker)
                    worker["ready"] = False
                    memory_failure, processor = _startup_failure(worker, event)
                    # The box or the model setup below tells the person.
                    app.log(for_details(event.get("message", "Existing model failed to load.")))
                    # Release any ensure_worker_ready() waiter FIRST so its
                    # loading modal closes (with success=False) before we maybe
                    # open the download modal — otherwise the two modals stack
                    # and, because we clear app.workers below, poll() stops and
                    # the loading modal's ready-routing would be dead forever.
                    self._note_load_failure(worker, event)
                    self._release_pending_load(worker, success=False)
                    if any(_worker_loader(worker)) and worker.get("task") is None:
                        # Downloading the user's main model cannot fix this private loader.
                        for task in app.queue:
                            if task.status == "waiting" and _task_loader(task) == _worker_loader(worker):
                                task.status = "error"
                                task.error_reason = (OUT_OF_MEMORY_NOTE if memory_failure else
                                                     str(event.get("message") or _("Model setup failed")))
                                task.end_time = time.time()
                                _end_unstarted(app, task)
                                app.log(_failed_line(task, task.error_reason))
                        self.retire_worker(worker)
                        app.refresh()
                        continue
                    # A startup failure on an ALTERNATIVE engine (whisper.cpp /
                    # cloud / NVIDIA) cannot be fixed by downloading the Whisper
                    # model — that flow both hid the real error behind a generic
                    # "model load was cancelled" line AND force-opened a
                    # mandatory ~3 GB download modal for a model the selected
                    # engine never uses. Surface the engine's own error instead.
                    from core.backends import availability as _eng
                    engine = _eng.normalise_engine(
                        app.app_config.get("transcribe_backend")
                    )
                    kept_healthy = self._retire_failed_worker_if_others_healthy(worker)
                    gave_up = False
                    if memory_failure:
                        # The load waiter keeps the chosen files. A download cannot free memory.
                        if not kept_healthy:
                            self._stop_workers_after_startup_error(worker)
                            self._note_failed_start(worker, memory=True)
                    elif engine != "faster_whisper":
                        if not kept_healthy:
                            self._stop_workers_after_startup_error(worker)
                            self._note_failed_start(worker, event.get("return_code"))
                        detail = str(
                            event.get("message") or "engine failed to start"
                        )
                        label = _eng.VALUE_TO_LABEL.get(engine, engine)
                        if now - self._engine_error_dialog_at > 10.0:
                            self._engine_error_dialog_at = now
                            try:
                                from app.widgets.error_dialog import show_error
                                show_error(
                                    app,
                                    _("Transcription engine failed to start"),
                                    processor or (shown_error(detail) if engine in ("tinyasr", "kirinki") else "") or _(
                                      "The selected engine ({engine}) could not "
                                      "start. Check its model/key settings in "
                                      "Advanced > Backend, or switch back to the "
                                      "default Faster-Whisper engine.", engine=label),
                                    detail=detail,
                                )
                            except Exception:  # noqa: BLE001
                                pass
                    elif kept_healthy:
                        app.log(for_details("A worker failed to load the model; the other workers keep running."))
                    else:
                        # No healthy worker is left. Tear down even while a
                        # model setup already runs: the setup supplies the
                        # model for the NEXT attempt, but leaving the failed
                        # worker wedged its task at 'running' forever (history
                        # row open, queue blocked by the active-but-dead
                        # worker). Only the second download modal is gated.
                        self._stop_workers_after_startup_error(worker)
                        gave_up = self._note_failed_start(worker)
                        pending = [d for d in getattr(app, "download_queue", ())
                                   if getattr(d, "model_continuation", None)]
                        # A newly arrived request may still need setup, even
                        # when an older request has exhausted its one retry.
                        needs_setup = (any(not d.model_retried for d in pending) if pending
                                       else not gave_up)
                        for download in pending:
                            if download.model_retried:
                                fail = download.model_continuation
                                download.model_continuation = None
                                fail(False)
                        if needs_setup and not app.model_setup_running and not getattr(app, "_model_setup_scheduled", False):
                            app._model_setup_scheduled = True
                            app.log(for_details("The speech model could not be loaded; it may need to be downloaded."))
                            # Defer so the loading modal is fully torn down (its
                            # cancel() runs on the next main-thread drain) before the
                            # download modal opens — no stacked modals.
                            def setup() -> None:
                                # The question first, as on the Transcribe tab: this download can
                                # be 3 GB. The flag stays set while it is open, so another failed
                                # worker opens no second one and new requests wait for the answer.
                                try:
                                    agreed = getattr(app, "model_ready", False) or app._ask_model_download()
                                finally:
                                    app._model_setup_scheduled = False
                                if getattr(app, "_closing", False):
                                    return
                                if agreed:
                                    app.ensure_model_with_modal(mandatory=True)
                                else:
                                    app.log(for_person(_("Model is required"),
                                                       detail="Transcription cancelled: the Whisper model is required."))
                                    app._settle_model_requests(False)

                            app.after(0, setup)
                elif event_type == "started":
                    pass
                elif event_type == "warning":
                    self._handle_worker_warning(worker, event)
                elif event_type == "gpu_restored":
                    worker.update(device="cuda", compute_type=event.get("compute_type"),
                                  single_gpu_worker=event.get("single_gpu_worker") is True,
                                  downgraded=False, fallback_reason="")
                    self._refresh_device_badge(warn=False)
                elif event_type == "progress":
                    if worker["task"]:
                        if (self._is_stale_task_event(worker, event)
                                or event.get("run_id") not in (None, getattr(worker["task"], "run_id", None))):
                            logger.warning(
                                "Dropping stale progress event for task %r "
                                "on worker %s (current task %r)",
                                event.get("task_id"), worker.get("id"),
                                task_correlation_id(worker["task"]),
                            )
                        else:
                            p = event.get("percent", 0)
                            if worker.get("lan_worker"):
                                worker["task"].lan_waiting = p in (-1, 100)
                            worker["task"].progress = 0 if p == -1 and worker.get("lan_worker") else p
                            if p == -1 and worker.get("lan_worker"):
                                _lan_update(app, worker, event)
                                app.refresh()
                            self._note_pace(worker, now)
                            apply_live_speed(worker["task"], event)
                            app.update_overall_progress()
                            # Mirror progress onto the Download row when this task
                            # was auto-spawned from a download (it shows
                            # "transcribing" there); the download poll won't refresh
                            # on its own once the download itself has finished.
                            if getattr(worker["task"], "source_download", None) is not None:
                                app.refresh_download_queue()
                elif event_type == "language_detected":
                    if worker["task"]:
                        if self._is_stale_task_event(worker, event):
                            logger.warning(
                                "Dropping stale language_detected event for task %r "
                                "on worker %s (current task %r)",
                                event.get("task_id"), worker.get("id"),
                                task_correlation_id(worker["task"]),
                            )
                        else:
                            worker["task"].detected_language = event.get("language", "")
                            worker["task"].language_probability = event.get("probability", 0.0)
                            app.refresh()
                elif event_type == "done":
                    # The worker reports the files it actually wrote; store
                    # them so finish_task's history record + the Last-result
                    # card reflect reality (incl. docx/pdf and de-duped names)
                    # instead of re-deriving from config.
                    if worker["task"] is not None:
                        if self._is_stale_task_event(worker, event):
                            logger.warning(
                                "Dropping stale done event for task %r "
                                "on worker %s (current task %r)",
                                event.get("task_id"), worker.get("id"),
                                task_correlation_id(worker["task"]),
                            )
                        else:
                            outs = event.get("outputs")
                            if isinstance(outs, list):
                                worker["task"].output_paths = [str(p) for p in outs]
                            # Worker-computed transcript stats (absent from older
                            # workers) — the authoritative word count even when no
                            # machine-readable output format was selected.
                            _apply_done_metadata(worker["task"], event)
                            worker["task"].no_speech = bool(event.get("no_speech"))
                            process = worker.get("process")
                            old_stop_ack = (
                                process is not None
                                and worker.get("shutdown_process") is process
                                and "cancelled" not in event
                                and not getattr(worker["task"], "output_paths", None)
                                and not worker["task"].no_speech
                            )
                            partial = event.get("recovery_only") is True
                            if isinstance(outs, list) and outs and not partial:
                                from core import output_receipt

                                available = event.get("_available")
                                if available is None:
                                    available = output_receipt.available(outs, worker["task"].no_speech)
                                if not available:
                                    missing = worker["task"]
                                    missing.status = "error"
                                    missing.error_reason = _(
                                        "The transcript is unavailable. Reconnect the drive and check the output folder."
                                    )
                                    missing.recovery_note = missing.error_reason
                                    app.log(_failed_line(missing, f"{missing.error_reason} {outs}"))
                                    self.finish_task(worker, keep_status=True)
                                    continue
                            if (process is not None and worker.get("watchdog_process") is process
                                    and (partial or event.get("cancelled") is True or old_stop_ack)
                                    and not _user_cancelled(worker["task"])
                                    and (partial or not self._written_outputs_cover_formats(worker["task"]))):
                                hung = worker["task"]
                                hung.status = "error"
                                self._adopt_owned_checkpoint(hung)
                                app.log(_failed_line(hung, f"{hung.file_path}: {HUNG_WORKER_NOTE}"))
                                self.finish_task(worker, keep_status=True)
                                continue
                            if (partial or event.get("cancelled") is True or old_stop_ack) and not _user_cancelled(worker["task"]):
                                _mark_stopped_by_app(worker["task"])
                            try:
                                from core.failure_clue import outcome_clue
                                worker["task"].failure_clue = outcome_clue(event)
                            except Exception:  # noqa: BLE001
                                logger.debug("Could not remember recovery", exc_info=True)
                            self.finish_task(worker, keep_status=partial)
                    else:
                        self.finish_task(worker)
                elif event_type == "error":
                    dispatch_failed = event.get("dispatch_failed") is True
                    if dispatch_failed:
                        # The pipe belongs to this worker generation even if
                        # the failing write's task already sent its result.
                        worker["transport_failed"] = True
                        worker["ready"] = False
                    if worker["task"]:
                        if self._is_stale_task_event(worker, event):
                            logger.warning(
                                "Dropping stale error event for task %r "
                                "on worker %s (current task %r)",
                                event.get("task_id"), worker.get("id"),
                                task_correlation_id(worker["task"]),
                            )
                        else:
                            failed = worker["task"]
                            message = event.get("message", "Worker error")
                            if not event.get("recovery_only"):
                                if _missing_recording(failed, event):
                                    message = _("File not found: check the path, or click Browse files...")
                                elif event.get("observed_code") == "audio_input_changed":
                                    message = "The selected file changed. Choose it again."
                            if getattr(failed, "lan_host", ""):
                                from core.backends.lan_speech import safe_reason
                                message = safe_reason(message)
                            if _user_cancelled(failed):
                                # The user's Cancel wins over a failure that follows
                                # it (a backend raising while it stops): the task
                                # stays "cancelled"; the text is only logged.
                                logger.info(
                                    "Worker error after the user cancelled %r: %s",
                                    "Speech server" if getattr(failed, "lan_host", "") else getattr(failed, "file_path", "?"), message,
                                )
                                app.log(for_details(message))
                                outs = event.get("outputs")
                                if isinstance(outs, list) and outs:
                                    # Files were written before the failure: the same
                                    # rule as a cancel followed by "done" decides
                                    # (all formats written -> finished, else cancelled).
                                    failed.output_paths = [str(p) for p in outs]
                                    self.finish_task(worker, keep_status=event.get("recovery_only") is True)
                                else:
                                    self.finish_task(worker, keep_status=True)
                            # A late failure after every output file was written must
                            # not discard the finished transcript.
                            elif not self._salvage_error_with_outputs(
                                worker, failed, event, message
                            ):
                                outs = event.get("outputs")
                                if isinstance(outs, list) and outs:
                                    failed.output_paths = [str(p) for p in outs]
                                failed.status = "error"
                                if "resume_checkpoint_id" in event:
                                    from core._checkpoint import resume_checkpoint_id

                                    failed.resume_checkpoint_id = resume_checkpoint_id(event["resume_checkpoint_id"])
                                # A fresh decode can publish a checkpoint and
                                # then fail its immediate receipt read. Check
                                # ownership again after the error is delivered.
                                # An unsent command can only retain its selection.
                                if not getattr(failed, "resume_checkpoint_id", "") and (
                                    not dispatch_failed or getattr(failed, "resume", False)
                                ):
                                    self._adopt_owned_checkpoint(failed)
                                track = audio_ordinal(event.get("audio_track"))
                                if track is not None:
                                    failed.audio_track = track
                                failed.can_repair_audio = (
                                    not getattr(failed, "repair_name", None)
                                    and not getattr(failed, "separate_channels", False)
                                    and event.get("failure_site") in ("worker.prepare", "worker.decode")
                                    and event.get("observed_code") in (
                                        "av_invalid_data", "codec_unsupported", "corrupt_media",
                                    )
                                )
                                _remember_failure_clue(failed, worker, event=event)
                                failed.failed_model = str(worker.get("model_name") or "")
                                failed.failed_backend = str(worker.get("spawn_backend") or "")
                                # Kept for the Queue row and the history row; both
                                # said only "error" before.
                                if getattr(failed, "lan_host", ""):
                                    failed.error_reason = message
                                elif is_memory_failure(failed):
                                    failed.error_reason = OUT_OF_MEMORY_NOTE
                                else:
                                    failed.error_reason = (
                                        _("The audio could not be decoded.")
                                        if failed.can_repair_audio else changed_source_text(failed)
                                        if message == "The selected file changed. Choose it again."
                                        else failure_reason(failed.file_path, message)
                                    )
                                if not getattr(failed, "recovery_note", ""):
                                    failed.recovery_note = _short_message(message)
                                app.log(_failed_line(failed, message))
                                self.finish_task(worker, keep_status=True)
                    else:
                        app.log(for_person(_("Something went wrong."), detail=event.get("message", "Worker error"),
                                           problem=True))
                    if dispatch_failed and worker in app.workers and worker["task"] is None:
                        self.retire_worker(worker)
                elif event_type == "control_send_failed":
                    task = worker.get("task")
                    states = worker.get("pause_requests", {})
                    if (task is not None and not self._is_stale_task_event(worker, event)
                            and worker.get("pause_task_id") == event.get("task_id")
                            and event["ticket"] in states
                            and task.status in ("running", "paused")):
                        del states[event["ticket"]]
                        task.paused = states[max(states)]
                        task.status = "paused" if task.paused else "running"
                        app.log(for_person(_("Something went wrong."), detail=event["message"], problem=True))
                        app.refresh()
                elif event_type == "control_sent":
                    # The latest successful write is the new rollback point.
                    if worker.get("pause_task_id") == event.get("task_id"):
                        states = worker.get("pause_requests", {})
                        for old in list(states):
                            if old < event["ticket"]:
                                del states[old]
                elif event_type == "control_applied":
                    # An id-bearing control was honoured. Delayed means the worker
                    # parked it briefly because it arrived before its transcribe
                    # was registered — the exact race this increment fixes; a
                    # debug line is all the parent needs.
                    if event.get("delayed"):
                        logger.debug(
                            "worker %s applied %s for task %s after parking it",
                            worker.get("id"),
                            event.get("action"),
                            event.get("task_id"),
                        )
                elif event_type == "control_unmatched":
                    # The worker never saw a transcribe with this task's id, so
                    # the control could not be honoured. Do not swallow that: log
                    # it for the user. UI state is not rewritten here — a failed
                    # dispatch is already reported by the dispatch-error path /
                    # worker_exit / the liveness watchdog.
                    reason = event.get("reason", "unknown")
                    logger.warning(
                        "worker %s could not apply %s for task %s (%s)",
                        worker.get("id"),
                        event.get("action"),
                        event.get("task_id"),
                        reason,
                    )
                    app.log(
                        f"Worker did not apply {event.get('action', 'control')} "
                        f"for task {event.get('task_id', '?')} ({reason}); no "
                        "matching in-flight task was found."
                    )
                elif event_type == "worker_exit":
                    # The exit of the process this dict still holds (not one
                    # restart_worker already let go of) ends the worker.
                    process = worker.get("process")
                    event_pid = event.get("_pid")
                    own_exit = process is not None and event_pid in (None, getattr(process, "pid", None))
                    if process is not None and not own_exit:
                        continue
                    self._clear_stall(worker)
                    worker["ready"] = False
                    worker["process"] = None
                    worker["killed_for_memory"] = bool(event.get("_killed_for_memory"))
                    if worker["task"] is not None:
                        lost = worker["task"]
                        if getattr(lost, "status", None) not in ("finished", "error", "cancelling", "cancelled"):
                            if self._recover_exit_outputs(lost, event):
                                worker["task"].status = "finished"
                                note = f"Worker exited with code {event.get('return_code')} after writing all outputs"
                                worker["task"].recovery_note = note
                                logger.warning("Worker for task %s exited but left complete outputs: salvaging as success", event.get("task_id", "?"))
                                app.log(f"Transcription worker exited with code {event.get('return_code')}, but output files are complete.")
                                self.finish_task(worker, keep_status=False)
                            else:
                                code = event.get("return_code")
                                if own_exit and worker.get("watchdog_process") is process:
                                    worker["task"].status = "error"
                                    self._adopt_owned_checkpoint(worker["task"])
                                elif own_exit and self._requested_worker_exit(worker, process, event):
                                    _mark_stopped_by_app(worker["task"])
                                else:
                                    worker["task"].status = "error"
                                    worker["task"].failed_model = str(worker.get("model_name") or "")
                                    worker["task"].failed_backend = str(worker.get("spawn_backend") or "")
                                    _remember_failure_clue(worker["task"], worker,
                                                           event=event, site="parent.worker_exit", exit_code=code)
                                    worker["task"].error_reason = _processor_error(worker["task"], code) or _exit_reason(event)
                                    if is_memory_failure(worker["task"]):
                                        worker["task"].error_reason = OUT_OF_MEMORY_NOTE
                                    worker["task"].recovery_note = f"Transcription worker exited with code {code}"
                                    if lost._found_outputs:
                                        found = _("Found files that may belong to this run. Check them before retrying. {paths}",
                                                  paths=", ".join(lost._found_outputs))
                                        lost.error_reason = found
                                        lost.recovery_note = found
                                    if own_exit:
                                        # The process that wrote the checkpoints is gone, so no write can follow.
                                        self._adopt_owned_checkpoint(worker["task"])
                                    app.log(_failed_line(worker["task"], f"Transcription worker exited with code {code}")
                                            if worker["task"].status == "error"
                                            else f"Transcription worker exited with code {code}")
                                self.finish_task(worker, keep_status=True)
                        else:
                            # A late Cancel follows the same format checks as done.
                            self.finish_task(worker, keep_status=not self._accept_exit_publication(lost, event))
                    # A worker that dies before going ready would otherwise hang
                    # an ensure_worker_ready() modal forever — release it.
                    if process is None or worker.get("shutdown_process") is not process:
                        self._note_load_failure(worker, event)
                    self._release_pending_load(worker, success=False)
                    if (own_exit and worker["task"] is None and not worker.get("loaded")
                            and worker.get("shutdown_process") is not process):
                        self._note_failed_start(worker, event.get("return_code"), event=event)
                    if own_exit and worker["task"] is None and worker in app.workers:
                        if worker.get("restart_after_exit") is process and not getattr(app, "_closing", False):
                            self._schedule_worker_restart(worker)
                        else:
                            app.workers.remove(worker)
                    self.update_model_state()
            except Exception:  # noqa: BLE001
                # One malformed/unexpected event must never wedge the whole
                # transcription pump: an uncaught exception here would abort
                # this while loop early, skipping both the liveness watchdog
                # below and the _ensure_poll_scheduled() re-arm -- with
                # _poll_scheduled already cleared at the top of poll(), no
                # future 100 ms tick would ever fire again, and every running
                # task's progress/done/error events would sit unprocessed
                # until something else happened to call start_worker().
                logger.exception(
                    "Transcription event handling failed for %r", event_type
                )

        # Audit D8: liveness watchdog. After draining the queue,
        # check every active worker. If one has been silent past the
        # threshold (heartbeat missed several times), restart it.
        self._expire_blocked_cancels(now)
        self._expire_unfinished_cancels(now)
        self._expire_dead_workers(now)
        for w in list(self.active_workers()):
            if w.get("shutdown_process") is w.get("process"):
                continue
            last = float(w.get("last_event_at") or 0.0)
            if not (last and now - last > self.LIVENESS_TIMEOUT_S):
                continue
            try:
                self._restart_wedged_worker(w, now - last)
            except Exception:  # noqa: BLE001 - one worker must not stop the rest
                logger.exception("Liveness check failed for worker %s", w.get("id", "?"))

    # How long a worker whose process has exited may wait for its reader
    # thread's worker_exit before poll() synthesizes one.
    DEAD_WORKER_GRACE_S: float = 10.0

    CANCEL_SEND_TIMEOUT_S: float = 5.0

    @staticmethod
    def _requested_worker_exit(worker: dict[str, Any], process: Any, event: dict[str, Any]) -> bool:
        if worker.get("shutdown_process") is not process:
            return False
        if event.get("observed_code") not in (None, "none", "worker_exit_without_report"):
            return False
        if event.get("exception_family") not in (None, "other"):
            return False
        code = event.get("return_code")
        return code == 0 or (
            (worker.get("stop_target") or {}).get("tree_signal") == "sent"
            and code in (WORKER_STOP_EXIT_CODE, -9, -15)
        )

    def _expire_blocked_cancels(self, now: float) -> None:
        """Retire a worker whose pipe cannot accept a cancellation or Scribe answer.

        Use the existing background stop path; never wait on the blocked pipe
        in Tk. Keep the last checkpoint and the caller's cancelled state.
        A stale send cannot retire a reused slot or a different task.
        """
        for worker in list(self.app.workers):
            pending = worker.get("pending_cancel_send")
            if pending is None:
                continue
            if (worker.get("process") is not pending["process"]
                    or worker.get("task") is not pending["task"]
                    or pending["sent"].is_set()):
                worker.pop("pending_cancel_send", None)
                continue
            if now - pending["started"] < self.CANCEL_SEND_TIMEOUT_S:
                continue
            worker.pop("pending_cancel_send", None)
            task = pending["task"]
            if task is None:
                continue
            task.status = "cancelled"
            task.cancelled = True
            task.recovery_note = (
                "Cancellation could not reach the worker; stopped the blocked "
                "transport. Any existing checkpoint was retained."
            )
            if pending.get("action") == "scribe_answer":
                task.recovery_note = _("Your answer did not arrive. Try again.")
            worker["ready"] = False
            self.app.log(task.recovery_note)
            self.retire_worker(worker)

    # How long a worker may take to end a file after Cancel. The flag is read
    # between two decoded pieces, so the wait is one step of the decoder: four
    # times the longest step this file has needed, and at least five minutes for
    # writing the checkpoint to a slow disk. Fifteen minutes while no step was
    # measured (a 30 s window at 1/20 of real time takes ten) and for the cloud
    # engines, whose request in flight may last ten and is already paid.
    # Ending a worker that was only slow costs the lines since the last
    # checkpoint; one that hangs blocks every waiting file.
    CANCEL_FINISH_S: float = 300.0
    CANCEL_FINISH_UNMEASURED_S: float = 900.0
    CANCEL_FINISH_MAX_S: float = 3600.0
    # The Tk thread waits at most this long for a look at the process table.
    SAMPLE_WAIT_S = 0.25
    CANCEL_STEP_FACTOR: float = 4.0

    @staticmethod
    def _note_pace(worker: dict[str, Any], now: float) -> None:
        """Remember the longest time between two progress reports of this file."""
        pace = worker.get("pace")
        if pace is None or pace["task"] is not worker["task"]:
            worker["pace"] = {"task": worker["task"], "at": now, "longest": 0.0}
            return
        pace["longest"] = max(pace["longest"], now - pace["at"])
        pace["at"] = now

    def _cancel_limit(self, worker: dict[str, Any]) -> float:
        pace = worker.get("pace")
        step = pace["longest"] if pace is not None and pace["task"] is worker["task"] else 0.0
        paid = worker.get("spawn_backend") in CLOUD_BACKENDS
        floor = self.CANCEL_FINISH_S if step and not paid else self.CANCEL_FINISH_UNMEASURED_S
        limit = min(max(floor, step * self.CANCEL_STEP_FACTOR), self.CANCEL_FINISH_MAX_S)
        if worker.get("spawn_backend") == "scribe":
            # A submitted request can still deliver paid text after Stop.
            wait = min(worker.get("scribe_seconds", 0), 14400) / 4
            limit = max(limit, wait + self.CANCEL_FINISH_S)
        return limit

    def _sample_work(self, w: dict[str, Any]) -> tuple[float, int | None] | None:
        """:meth:`_work_sample`, but the window never waits long for it.

        Reading the process table can hang for as long as another program hangs in the system.
        """
        process = w["process"]
        late = w.get("late_sample")
        if late is not None and late[1].is_alive():
            return None
        w["late_sample"] = None
        if late is not None and late[0] is process and late[2]:
            return late[2][0]  # a slow computer answers too, only later
        from core._threads import safe_thread
        found: list[tuple[float, int | None] | None] = []
        thread = safe_thread(lambda: found.append(self._work_sample(process)), name="worker-sample")
        thread.join(self.SAMPLE_WAIT_S)
        if thread.is_alive():
            w["late_sample"] = (process, thread, found)
            return None
        return found[0] if found else None

    @staticmethod
    def _work_sample(process: Any) -> tuple[float, int | None] | None:
        """Sample CPU and bulk writes (including model downloads) at most every five seconds."""
        try:
            import psutil
            root = psutil.Process(process.pid)
            cpu = 0.0
            written: int | None = 0
            for proc in [root, *root.children(recursive=True)]:
                try:
                    times = proc.cpu_times()
                    cpu += times.user + times.system
                except psutil.Error:
                    if proc is root:
                        return None
                    continue
                try:
                    if written is not None:
                        written += getattr(proc, "io_counters")().write_bytes  # not on macOS
                except (AttributeError, psutil.Error):
                    written = None
            return cpu, written
        except Exception:  # optional counters, process exited or access denied
            return None

    def _observe_work(self, w: dict[str, Any], now: float, event: dict[str, Any]) -> None:
        task = w.get("task")
        if task is None or self._is_stale_task_event(w, event) or event.get("run_id") not in (
                None, getattr(task, "run_id", None)):
            return
        state = self._work_clock(w, task, now)
        # A heartbeat can carry a changed stage. Its timestamp is never progress.
        for key in ("last_stage", "percent", "audio_s", "downloaded_bytes", "first"):
            value = event.get(key)
            if value is not None and value != state.get(key):
                state[key] = value
                state["at"] = now
        if event.get("event") in ("started", "language_detected", "text_kept"):
            state["at"] = now

    def _clear_stall(self, w: dict[str, Any]) -> None:
        if (stalled := w.pop("stall_task", None)) is not None:
            stalled.stall_text = ""
        if message := w.pop("stall_notice", None):
            from app.widgets.notice import discard_notice
            discard_notice(self.app, message, "warning")

    def _work_clock(self, w: dict[str, Any], task: Any, now: float) -> dict[str, Any]:
        state = w.get("work")
        if state is None or state["task"] is not task or state["process"] is not w.get("process"):
            self._clear_stall(w)
            state = w["work"] = dict(task=task, process=w.get("process"), at=now, sample_at=now - 5)
        return state

    def _quiet_seconds(self, w: dict[str, Any], task: Any, now: float) -> float:
        loading = w.get("task") is None
        if (task is None or w.get("process") is None or w.get("shutdown_process") is w["process"]
                or getattr(task, "lan_waiting", False) is True
                or (w.get("lan_worker") and getattr(task, "progress", 0) == 100)
                or getattr(task, "waiting_scribe", False) is True or getattr(task, "status", None) == "paused"):
            self._clear_stall(w)
            w.pop("work", None)
            return 0
        state = self._work_clock(w, task, now)
        # Reading the process table is not free, and this is the Tk thread: no need while reports arrive.
        if now - state["sample_at"] >= 5 and now - state["at"] >= 30:
            sample = self._sample_work(w)
            previous = state.get("sample")
            # Ignore the cost of the heartbeat itself and small pipe writes.
            if sample and previous and (sample[0] - previous[0] >= 0.04 or (
                    sample[1] is not None and previous[1] is not None and sample[1] - previous[1] >= 4096)):
                state["at"] = now
                previous = None
            # Accumulate light work across several samples, but do not add
            # up heartbeat overhead indefinitely.
            if w.get("late_sample") is None and (
                    not previous or not sample or now - state["baseline_at"] >= 15):
                state.update(sample=sample, baseline_at=now)
            state["sample_at"] = now
        quiet = now - state["at"]
        limit = 300 if loading or state.get("last_stage") in ("transcribe", "diarize", "decode") else 180
        if quiet < limit or _user_cancelled(task):
            self._clear_stall(w)
            state.pop("minute", None)
        elif state.get("minute") != int(quiet // 60):
            from app.widgets.notice import notify
            self._clear_stall(w)
            state["minute"] = int(quiet // 60)
            message = _("{name}: No progress for {minutes} min. You can cancel this file.",
                        name=os.path.basename(task.file_path), minutes=state["minute"])
            w["stall_notice"] = message
            w["stall_task"] = task
            task.stall_text = message  # the notice closes itself, the job line must not promise an end
            notify(self.app, message, "warning")
        return quiet

    def _expire_unfinished_cancels(self, now: float) -> None:
        """Retire a worker that took a Cancel but never came back from the decoder.

        Its heartbeat runs in another thread, so the liveness check cannot see
        a native call that no longer returns.
        """
        claimed: set[int] = set()
        for worker in list(self.app.workers):
            task = worker.get("task")
            process = worker.get("process")
            if task is None and not worker.get("ready") and not worker.get("loaded") and process is not None:
                # Before ready there is no task on the pipe. Match each loader
                # to a distinct waiting file without marking it dispatched.
                task = next((t for t in getattr(self.app, "queue", ()) if id(t) not in claimed
                             and getattr(t, "status", None) == "waiting"
                             and _task_loader(t) == _worker_loader(worker)), None)
                claimed.add(id(task))
            quiet = self._quiet_seconds(worker, task, now)
            pace = worker.get("pace")
            if pace is not None and getattr(task, "status", None) == "paused":
                pace["at"] = now
            if (task is None or process is None or not _user_cancelled(task)
                    or worker.get("shutdown_process") is process):
                worker.pop("cancel_wait", None)
                continue
            wait = worker.get("cancel_wait")
            if wait is None or wait["task"] is not task or wait["process"] is not process:
                worker["cancel_wait"] = {"task": task, "process": process, "at": now}
                continue
            paid = worker.get("spawn_backend") in CLOUD_BACKENDS
            state = worker.get("work") or {}
            blind_write = state.get("last_stage") == "write" and (
                worker.get("late_sample") is not None or (state.get("sample") or (None, None))[1] is None)
            if now - wait["at"] < self._cancel_limit(worker) and (
                    paid or blind_write or min(quiet, now - wait["at"]) < 60):
                continue
            worker.pop("cancel_wait", None)
            logger.warning("Worker %s did not end its cancelled file in %.0f s; stopping it",
                           worker.get("id", "?"), now - wait["at"])
            task.recovery_note = (
                "The cancelled transcription did not stop, so its worker was ended. "
                "Any existing checkpoint was retained."
            )
            worker["ready"] = False
            self.app.log(task.recovery_note)
            self.retire_worker(worker)

    def _expire_dead_workers(self, now: float) -> None:
        """Synthesize ``worker_exit`` for a worker whose process is dead.

        The reader thread queues worker_exit only once the stdout pipe
        closes; a grandchild (ffmpeg, a separator) that inherited the pipe
        keeps it open, and active_workers() hides a dead process from the
        liveness watchdog, so the task stayed "running" forever.
        """
        for w in list(self.app.workers):
            process = w.get("process")
            if process is None or process.poll() is None:
                w.pop("dead_since", None)
                continue
            since = w.setdefault("dead_since", now)
            if now - since < self.DEAD_WORKER_GRACE_S or w.get("exit_synthesized"):
                continue
            logger.warning(
                "Worker %s process exited %.0fs ago without a worker_exit event; "
                "finishing it now", w.get("id", "?"), now - since,
            )
            collect = w.get("collect_exit_clue")
            memory = w.get("memory_watch")
            routing = {
                "event": "worker_exit", "return_code": process.poll(),
                "_pid": getattr(process, "pid", None), "_worker_id": w.get("id"),
                "_token": w.get("token"),
                "_killed_for_memory": memory is not None and memory.explains(process.poll()),
            }

            def enqueue_exit(event=routing, read=collect, fallback=w.get("stderr_clue", {})):
                try:
                    event.update(read() if read is not None else fallback)
                finally:
                    self.app.worker_events.put(event)

            # A hung stdout pipe can leave verification to the watchdog.
            # Never read a transcript on a network drive from the Tk timer.
            if collect is not None and getattr(w.get("task"), "run_id", ""):
                from core._threads import safe_thread
                safe_thread(enqueue_exit, name="verify-worker-exit")
            else:
                enqueue_exit()
            w["exit_synthesized"] = True

    def _restart_wedged_worker(self, w: dict[str, Any], silent_for: float) -> None:
        app = self.app
        if w["task"] and _user_cancelled(w["task"]):
            # The worker ignored the user's Cancel: the task stays "cancelled"
            # (not a failure); only the stuck worker is replaced below.
            self.finish_task(w, keep_status=True)
        elif w["task"]:
            process = w.get("process")
            _remember_failure_clue(w["task"], w, site="parent.watchdog",
                                   pid=getattr(process, "pid", None))
            # Without a note the history row of this error was blank, so
            # the record never said why the job failed.
            w["task"].recovery_note = HUNG_WORKER_NOTE
            w["task"].error_reason = _(
                "Stopped because the transcription stopped responding; try the file again"
            )
            # A worker may still flush a checkpoint or post its finished
            # files during shutdown. A recorded dispatch stays routable
            # through its own terminal event or confirmed process exit.
            if (process is not None and getattr(w["task"], "run_id", "")
                    and getattr(w["task"], "history_id", 0)):
                w["watchdog_process"] = process
                w["ready"] = False
                self.restart_worker(w)
                return
            w["task"].status = "error"
            self._adopt_owned_checkpoint(w["task"])
            app.log(_failed_line(w["task"], f"{w['task'].file_path}: {HUNG_WORKER_NOTE}"))
            self.finish_task(w, keep_status=True)
        # finish_task() retires (and un-registers) a temporary
        # worker when no waiting task is left. restart_worker()
        # assumes the dict is still tracked by the app: restarting
        # a removed worker spawns a replacement no worker_events
        # event can ever route to, so it loads the model into RAM
        # as an invisible orphan until app exit. Only restart a
        # worker that is still on the books.
        if w not in app.workers:
            return
        logger.warning(
            "Worker %s missed heartbeats for %.1fs; restarting",
            w.get("id", "?"), silent_for,
        )
        app.log(
            f"Worker {w.get('id', '?')} appears wedged; restarting."
        )
        self.restart_worker(w)

    def _confirm_scribe(self, path: str, track: int | None, start: float | None,
                        end: float | None, duration: float | None, measured: int = 0) -> int:
        from tkinter import messagebox
        from core import offline

        if offline.is_offline(self.app.app_config):
            return 0
        if track is not None:
            path += "\n" + _("Track {n}", n=track + 1)
        if start or end:
            path += f"\n{start or 0:g} s – " + (f"{end:g} s" if end else "…")
        finish = min(end, duration) if end and duration else end or duration
        length = measured or (finish or 0) - (start or 0)
        if length > 0 and math.isfinite(length):
            # Allow one second of encoder padding only within the displayed cap.
            approved = min(14400, math.ceil(length) + int(not measured and not start and not end))
            minutes, sec = divmod(approved, 60)
            clock = f"{minutes // 60:02}:{minutes % 60:02}:{sec:02}"
            path += "\n" + _("Up to {duration}", duration=clock)
        else:
            approved = 4 * 3600
            path += "\n" + _("Length unknown. Up to 4 hours.")
        confirmed = messagebox.askyesno(
            _("ElevenLabs Scribe"),
            _("Send this recording to ElevenLabs? Charges may apply.\n\n{path}", path=path),
            default="no", parent=self.app,
        )
        return approved if confirmed else 0

    def _schedule_scribe(self, worker: dict[str, Any], task: Any, measured: int = 0) -> None:
        app = self.app
        self._asking_scribe = task
        task.waiting_scribe = True

        def scope():
            return task.file_path, task.audio_track, task.clip_start, task.clip_end, task.media_seconds

        original, run = scope(), task.run_id

        def valid() -> bool:
            return (not getattr(app, "_closing", False) and not getattr(app, "_exit_waiting", False)
                    and task in app.queue and not task.cancelled and task.run_id == run and scope() == original
                    and app.app_config.get("transcribe_backend") == "scribe"
                    and (worker.get("task") is task if measured else task.status == "waiting"
                         and worker in self.idle_workers()))

        def ask() -> None:
            approved = 0
            try:
                if valid():
                    approved = self._confirm_scribe(*original, measured=measured)
            finally:
                self._asking_scribe = None
                task.waiting_scribe = False
                if measured and worker.get("task") is task and task.run_id == run:
                    seconds = approved if valid() else 0
                    worker["scribe_seconds"] = seconds
                    self._send_command_async(worker, {
                        "action": "scribe_answer", "run_id": run,
                        "task_id": task_correlation_id(task), "seconds": seconds,
                    })
            if not measured and valid():
                self.dispatch_waiting(approval=(task, approved))

        app.after_idle(ask)

    _refill_pending = False

    def _refill_short_queue(self) -> None:
        """Use an idle slot without waiting for the next half-second app loop."""
        self._refill_pending = False
        app = self.app
        if self._polling or getattr(app, "_in_loop", False) or not self._short_queue_allowed():
            return
        # A modal can pump timers. Share the app loop's guard, and let the
        # ordinary dispatcher take a fresh snapshot of order and settings.
        app._in_loop = True
        try:
            self.dispatch_waiting(short_only=True)
        finally:
            app._in_loop = False

    def dispatch_waiting(
        self, *, approval: tuple[Any, int] | None = None, short_only: bool = False,
    ) -> None:
        """Spawn temporary workers as needed and hand them waiting tasks."""
        app = self.app
        # Don't spawn new workers once shutdown has begun (Audit P2-5).
        if getattr(app, "_closing", False):
            return
        if short_only:
            if any(w.get("lan_worker") for w in app.workers) or any(
                    _task_loader(t)[1] for t in app.queue if t.status == "waiting"):
                return
            if getattr(self, "_asking_scribe", None) or any(w.get("scribe_question") for w in app.workers):
                return
            idle = self.idle_workers()
            if not idle or any(w.get("stale") or w.get("sample_model") or w.get("spawn_backend") != "faster_whisper"
                               for w in idle):
                return
        for worker in app.workers:
            if not getattr(self, "_asking_scribe", None) and (question := worker.pop("scribe_question", None)):
                if worker.get("task") is question[0]:
                    self._schedule_scribe(worker, *question)
        # A worker left running after a declined model / engine change is
        # replaced here, before any job can be handed to it.
        self._retire_stale_idle_workers()
        waiting = [t for t in app.queue if t.status == "waiting"]
        # A temporary loader can become ready after its last row was cancelled.
        if (any(w.get("lan_worker") for w in app.workers) or any(_task_loader(t)[1] for t in waiting)):
            if not any(not _task_loader(t)[1] for t in waiting):
                for worker in self.idle_workers():
                    if worker.get("temporary") and not worker.get("lan_worker"):
                        self.retire_worker(worker)
        if not waiting:
            self._missing_model_notice = False
            for worker in self.idle_workers():
                if any(_worker_loader(worker)):
                    self.retire_worker(worker)
            self._history_insert_failures.clear()
            return
        if self._hold_moved_app():
            return
        # Drop counters for tasks that left the waiting set (dispatched,
        # cancelled, removed); a stale id must not shorten a later task's
        # retry window.
        waiting_ids = {id(t) for t in waiting}
        self._history_insert_failures = {
            tid: n for tid, n in self._history_insert_failures.items()
            if tid in waiting_ids
        }
        occupied = [w["task"] for w in app.workers if w.get("task") is not None]
        waiting = _dispatchable_sources(waiting, occupied)
        if asking := getattr(self, "_asking_scribe", None):
            scribe_selected = app.app_config.get("transcribe_backend") == "scribe"
            waiting = [t for t in waiting if t is not asking and (
                not scribe_selected or getattr(t, "resume", False) or any(_task_loader(t))
            )]
        if short_only:
            waiting = waiting[:len(self.idle_workers())]
            # A locked history row gets its retry budget at the ordinary cadence.
            if not waiting or any(id(t) in self._history_insert_failures or not _short_recording(t) for t in waiting):
                return
        # Reserve each source once across both destinations. A busy server
        # must not block the first local file behind it, or vice versa.
        remote = [t for t in waiting if _task_loader(t)[1]]
        local = [t for t in waiting if not _task_loader(t)[1]]
        if remote:
            self._dispatch_pool(remote, None)
        else:
            for worker in self.idle_workers():
                if worker.get("lan_worker"):
                    self.retire_worker(worker)
        if local and not getattr(app, "_closing", False):
            self._dispatch_pool(local, approval, short_only=short_only)

    def _dispatch_pool(
        self, waiting: list[Any], approval: tuple[Any, int] | None, *, short_only: bool = False,
    ) -> None:
        app = self.app
        loader = _task_loader(waiting[0])
        sample_model, lan_worker = loader
        waiting = [t for t in waiting if _task_loader(t) == loader]
        for worker in self.idle_workers():
            if _worker_loader(worker)[1] == lan_worker and _worker_loader(worker) != loader:
                self.retire_worker(worker)
        active_count = sum(_worker_loader(w)[1] == lan_worker for w in self.active_workers())
        idle_count = sum(_worker_loader(w) == loader for w in self.idle_workers())
        occupied = sum(_worker_loader(w)[1] == lan_worker for w in app.workers if w.get("task") is not None)
        limit = 1 if lan_worker else self.worker_limit()
        # A device fallback can lower the limit while extra workers are
        # still loaded. Limit assignments as well as new processes.
        waiting = waiting[:max(0, limit - occupied)]
        if not waiting:
            return
        needed = 0 if short_only else len(waiting) - idle_count
        # A picker change can invalidate the presence check made at enqueue.
        # Do not spend the startup retry budget on an absent model.
        if (not sample_model and not lan_worker and needed > 0 and active_count < limit
                and getattr(app, "_needs_model_download", lambda: False)() is True):
            if not self._missing_model_notice:
                app.log(for_person(_("Model is required"), detail="Waiting for the selected Whisper model."))
                self._missing_model_notice = True
            needed = 0
        elif not lan_worker:
            self._missing_model_notice = False
        import time as _t
        for _slot in range(max(0, needed)):
            if active_count >= limit:
                break
            if active_count > 0 and _t.monotonic() < self._spawn_hold_until:
                break
            try:
                if lan_worker:
                    self.start_worker(temporary=True, lan_worker=True)
                elif sample_model:
                    if any(w.get("sample_model") for w in self.active_workers()):
                        break
                    self.start_worker(temporary=True, sample_model=sample_model)
                else:
                    self.start_worker(temporary=True)
            except (OSError, subprocess.SubprocessError):
                # Preserve the local queue pump's private log and 500 ms retry.
                if not lan_worker and not vars(app).get("_lan_selected") and not any(
                        w.get("lan_worker") for w in app.workers):
                    raise
                # No process means no worker_exit to charge the retry budget.
                # Still dispatch to warm workers here and in the other pool.
                if active_count:
                    self._spawn_hold_until = _t.monotonic() + self.SPAWN_HOLD_S
                else:
                    self._note_failed_start(dict(lan_worker=lan_worker, token=object()))
                break
            active_count += 1
        idle = [w for w in self.idle_workers() if _worker_loader(w) == loader]
        if not idle:
            return
        import time as _time
        for worker, t in zip(idle, waiting):
            if lan_worker:
                # Include the same file-only tuning that will cross the pipe.
                task_settings.stamp(t, app.app_config)
                reason = speech_server_refusal(t, app.app_config)
                if (reason or not t.lan_code or t.lan_code != vars(app).get("_lan_code")
                        or t.lan_epoch != vars(app).get("_lan_epoch", 0)
                        or not t.lan_model or t.lan_model != vars(app).get("_lan_model")
                        or worker.get("spawn_backend") != "faster_whisper"):
                    t.status, t.end_time = "error", _time.time()
                    t.lan_code = ""
                    t.error_reason = reason or _("Check the private code.")
                    _end_unstarted(app, t)
                    app.log(_failed_line(t, t.error_reason))
                    app.refresh()
                    continue
            approved = getattr(t, "queue_selection", "")
            if not lan_worker and approved and approved != task_settings.model_selection(app.app_config):
                # Never silently reinterpret a waiting file with an English-only
                # model, or move a local job to a paid engine. Leave saved
                # progress and any interrupted predecessor available for retry.
                t.status = "error"
                t.end_time = _time.time()
                t.error_reason = "The engine or model changed while waiting. Check the selection and retry."
                _end_unstarted(app, t)
                app.log(_failed_line(t, f"{t.file_path}: {t.error_reason}"))
                app.refresh()
                continue
            # Completed checkpoints only need export. A failed resume must
            # never authorize a fresh paid run.
            if getattr(t, "separate_channels", False) and worker.get("spawn_backend") != "faster_whisper":
                t.status = "error"
                t.end_time = _time.time()
                t.error_reason = _("Separate channels require Faster-Whisper.")
                _end_unstarted(app, t)
                app.log(_failed_line(t, f"{t.file_path}: {t.error_reason}"))
                app.refresh()
                continue
            scribe = worker.get("spawn_backend") == "scribe" and not getattr(t, "resume", False)
            approved_seconds = 0
            if scribe:
                scope = (t.file_path, t.audio_track, t.clip_start, t.clip_end, t.media_seconds)
                if (kept := getattr(self, "_scribe_kept", None)) and kept[0][0] is t and kept[1] == scope:
                    approval = kept[0]
                self._scribe_kept = None
                if not approval or approval[0] is not t:
                    if not getattr(self, "_asking_scribe", None):
                        self._schedule_scribe(worker, t)
                    continue
                approved_seconds = approval[1]
                if not approved_seconds:
                    t.status = "error"
                    t.end_time = _time.time()
                    t.error_reason = _("Not started: this engine uploads the audio.")
                    _end_unstarted(app, t)
                    app.log(_failed_line(t, f"{t.file_path}: {t.error_reason}"))
                    app.refresh()
                    return
            if not source_unchanged(t, quick=True):
                t.status = "error"
                t.end_time = _time.time()
                t.error_reason = changed_source_text(t)
                _end_unstarted(app, t)
                app.log(_failed_line(t, f"{t.file_path}: {t.error_reason}"))
                app.refresh()
                continue
            if (not getattr(t, "separate_channels", False) and (part := getattr(t, "saved_part", None))
                    and getattr(t, "resume", False)):
                from core._checkpoint import newest_part
                if (newest := newest_part(t.file_path, part)) is not None:
                    t.resume_from_checkpoint, t.audio_track = newest
                else:
                    t.resume, t.resume_from_checkpoint = False, ""
                    app.log(for_details(f"{t.file_path}: the saved part is no longer there; starting at the beginning."))
            # History must identify the very same attempt as the worker, even
            # if the app stops between the insert and delivery of the command.
            try:
                import uuid
                t.run_id = uuid.uuid4().hex[:16]
            except Exception:
                logger.debug("Could not renew the run ID", exc_info=True)
            # Audit A3: insert the history row BEFORE marking the task
            # running and BEFORE telling the worker to start: a "running"
            # task with no DB record can't be recovered by
            # mark_interrupted() on next launch. If the insert raises
            # (locked DB), the task stays in `waiting` for the next ticks.
            # Only a lasting failure (disk full) starts it without a row.
            history = getattr(app, "history", None)
            if history is not None:
                try:
                    # Recovery must know which generation and settings this
                    # command will use even if delivery is interrupted.
                    task_settings.stamp(t, app.app_config)
                    t.output_formats = output_formats_for(t, app.app_config.get("output_formats"), project={})
                    t.history_id = history.insert_transcription(
                        file_path=t.file_path,
                        # The model this worker really loaded (its spawn-time
                        # snapshot), not whatever the config says now.
                        model=str(
                            t.lan_model if lan_worker else worker["model_name"] if "model_name" in worker
                            else app.app_config.get("model", {}).get("name", "")
                        ),
                        language=getattr(t, "language", "") or "",
                        task=getattr(t, "whisper_task", "transcribe"),
                        # Time range + mixed languages, for a crash-resume.
                        run_options=task_run_options(t, dispatched=True),
                        resume_interrupted_ids=getattr(t, "resume_interrupted_ids", ()),
                        **({"waiting_id": t.waiting_history_id} if getattr(t, "waiting_history_id", 0) else {}),
                    )
                    t.waiting_history_id = 0
                    t.resume_interrupted_ids = ()
                    t.pending_failed_resume_id = 0
                    t.replaced_task = None
                    # A retry gets a FRESH history_id but task_correlation_id
                    # caches task_id on first use — without this reset the
                    # second attempt would keep "h<old_id>", so a control
                    # parked from attempt 1 could misapply to attempt 2 and
                    # attempt 2's own worker-echoed events could never join
                    # back to its fresh history row. Clearing here (and ONLY
                    # here, at a fresh DISPATCH — never mid-attempt) forces
                    # the next task_correlation_id(t) to recompute from the
                    # fresh history_id; transcribe_command below re-caches
                    # it, so same-attempt command/control agreement is kept.
                    try:
                        t.task_id = ""
                    except Exception:  # noqa: BLE001 - frozen/tuple-like tasks
                        pass
                    # A success after earlier failures clears the retry count.
                    self._history_insert_failures.pop(id(t), None)
                    self._history_unwritable = False
                except WaitingJobUnavailable:
                    # A lost claim must never enter the retry path that eventually runs without History.
                    t.history_id = t.waiting_history_id = 0
                    t.status = "error"
                    t.end_time = _time.time()
                    t.error_reason = _("This job is no longer waiting. Check History before trying again.")
                    _end_unstarted(app, t)
                    app.log(_failed_line(t, t.error_reason))
                    app.refresh()
                    continue
                except Exception as e:
                    # A transient DB lock (antivirus) is common on Windows:
                    # leave the task 'waiting' for the next tick. A SUSTAINED
                    # failure (corrupt DB, full disk) must not cost the
                    # transcript: at the cap the job runs without a row. A
                    # name that SQLite can never store does not wait at all.
                    failures = self._history_insert_failures.get(id(t), 0) + 1
                    self._history_insert_failures[id(t)] = failures
                    never = isinstance(e, UnicodeEncodeError)
                    if not (never or self._history_unwritable or failures >= _MAX_HISTORY_INSERT_ATTEMPTS):
                        if failures == 1:
                            logger.exception(
                                "history insert failed for %s; deferring dispatch",
                                t.file_path,
                            )
                            app.log(f"Could not record task in history: {e}")
                        else:
                            logger.debug(
                                "history insert still failing for %s (attempt %d)",
                                t.file_path, failures,
                            )
                        # Leave status='waiting' so the next dispatch
                        # tick picks it up again.
                        if scribe and approval:
                            self._scribe_kept = approval, scope  # the same Yes, for the same part of the file
                        continue
                    logger.error("history insert failed %d time(s); running the task without a row: %s",
                                 failures, type(e).__name__)
                    app.log(f"{os.path.basename(t.file_path)} runs without a History entry: {e}")
                    self._history_insert_failures.pop(id(t), None)
                    self._history_unwritable = self._history_unwritable or not never
                    # An earlier attempt's row, and the ids made from it, are not this run's.
                    # A waiting or interrupted row stays: it still offers the file after a crash.
                    t.history_id = 0
                    t.task_id = ""

            worker.pop("work", None)
            worker["task"] = t
            worker.pop("run_context", None)
            t.status = "running"
            t.progress = 0
            # A re-run starts a fresh speed meter; never show the last run's.
            reset_speed(t)
            t.opening_stage = "decode"
            t.draft_cues = []
            t._pdf_parts = []
            # Nor the last attempt's history note: finish_task records
            # recovery_note on error rows too, so a stale one would label
            # this attempt with the previous attempt's failure.
            t.recovery_note = ""
            t.error_reason = ""
            t.kept_text = ""
            t.channel_saved = False
            t.output_paths = None
            t.no_speech = False
            t.empty_hint = ""
            t.failed_model = ""
            t.failed_backend = ""
            try:
                t.failure_clue = None
                t.resume_checkpoint_id = ""
                t.partial_model = ""
                t.resume_legacy_digest = ""
                t.failure_diag = None
                t._telemetry_recovery = "none"
                t._telemetry_stop_reason = "other"
            except Exception:  # noqa: BLE001 - unusual task objects must still dispatch
                logger.debug("Could not reset failure clue", exc_info=True)
            t.start_time = _time.time()
            # Clear any prior end_time (re-run path) so the freshly-
            # restarted task counter doesn't immediately freeze.
            t.end_time = None
            app.update_overall_progress()

            # Audit A1: stdin.write can block the Tk main thread when
            # the OS pipe buffer fills (~64 KB on Windows). Move the
            # write to a daemon thread — same pattern stop_worker
            # uses for its shutdown command. If the write fails OR
            # blocks > 5 s, we restart the worker.
            # Stamp the CURRENT output-format selection onto the task so the
            # long-lived worker writes what the user has now (its import-time
            # config is stale). None-safe default mirrors core.config.
            t.output_formats = output_formats_for(
                t, self.app.app_config.get("output_formats"), project={},
            )
            # Same for every other per-task option: snapshot the live
            # settings once, here, so this task runs with what the UI shows
            # now and keeps it (a later resume reuses it).
            task_settings.stamp(t, self.app.app_config)
            command = transcribe_command(t)
            if lan_worker:
                t.lan_code = ""
            if scribe:
                command["scribe_consent"] = True
                command["scribe_seconds"] = approved_seconds
                worker["scribe_seconds"] = approved_seconds
            wants_text = app.app_config.get("finish_webhook_url") and app.app_config.get("finish_webhook_include_text")
            if not getattr(t, "open_when_done", False) and (app.app_config.get("obsidian_vault_dir") or wants_text):
                command["pdf_handoff"] = True
            if not lan_worker:
                command["model_selection"] = (worker.get("sample_selection") if sample_model
                                              else task_settings.model_selection(self.app.app_config))
            try:
                self._dispatch_command_async(worker, t, command)
            except Exception as exc:
                # No sender exists to post a terminal event. The worker
                # itself is still idle and can accept the next task.
                logger.exception("Could not start the transcription sender")
                t.status = "error"
                t.error_reason = t.recovery_note = f"Failed to dispatch task: {exc}"
                if getattr(t, "resume", False):
                    self._adopt_owned_checkpoint(t)
                self.finish_task(worker, keep_status=True)

    @staticmethod
    def _locked_stdin_write(worker: dict[str, Any], msg: str) -> None:
        """Write one line to a worker's stdin under its per-worker lock.

        Raises RuntimeError if the worker has no stdin (dead process).
        The lock serialises the three possible concurrent writers
        (dispatch / control / shutdown) so JSON lines never interleave.
        """
        process = worker.get("process")
        stdin = process.stdin if process else None
        if stdin is None:
            raise RuntimeError("worker stdin is None")
        lock = worker.get("stdin_lock")
        if lock is None:
            stdin.write(msg)
            stdin.flush()
            return
        with lock:
            stdin.write(msg)
            stdin.flush()

    @staticmethod
    def _send_target(worker: dict[str, Any]) -> dict[str, Any]:
        """Capture the process and its shared send order on the caller's thread."""
        target = worker.get("send_target")
        if target is None:
            target = worker["send_target"] = {
                "id": worker.get("id", "?"),
                "process": worker.get("process"),
                "token": worker.get("token"),
                "stdin_lock": worker.get("stdin_lock"),
                "send_cv": threading.Condition(),
            }
        return target

    @staticmethod
    def _close_send_target(worker: dict[str, Any]) -> None:
        target = worker.get("send_target")
        if target is not None:
            with target["send_cv"]:
                target["closed"] = True
                target["send_cv"].notify_all()

    @staticmethod
    def _take_send_ticket(worker: dict[str, Any]) -> int:
        """Reserve the next place in the worker's write order (Tk thread).

        The stdin lock only keeps lines whole; it does not say which of two
        writer threads gets it first. A pause and a quick resume are two
        threads, and a scheduler delay before the first one takes the lock
        let the resume reach the worker first: the worker then applied
        pause last and waited at its next segment boundary while the window
        said running. The ticket is taken in the caller's order and
        ``_ordered_stdin_write`` honours it.
        """
        cv = worker.get("send_cv")
        if cv is None:
            cv = worker["send_cv"] = threading.Condition()
        with cv:
            ticket = int(worker.get("send_seq", 0))
            worker["send_seq"] = ticket + 1
        return ticket

    def _ordered_stdin_write(self, worker: dict[str, Any], ticket: int, msg: str) -> None:
        """``_locked_stdin_write`` once every earlier ticket has written (or
        failed): a failed write still passes the turn on."""
        cv = worker.get("send_cv")
        if cv is None:
            self._locked_stdin_write(worker, msg)
            return
        with cv:
            cv.wait_for(lambda: worker.get("closed") or int(worker.get("send_next", 0)) == ticket)
            if worker.get("closed"):
                return
        try:
            self._locked_stdin_write(worker, msg)
        finally:
            self._pass_send_turn(worker, ticket)

    @staticmethod
    def _pass_send_turn(worker: dict[str, Any], ticket: int) -> None:
        """Mark ``ticket`` done, written or not, so later writers are not kept
        waiting. A ticket whose writer thread never started (Thread.start()
        raised) is marked done out of turn: the order then skips it."""
        cv = worker.get("send_cv")
        if cv is None:
            return
        with cv:
            done = worker.setdefault("send_done", set())
            done.add(ticket)
            nxt = int(worker.get("send_next", 0))
            while nxt in done:
                done.discard(nxt)
                nxt += 1
            worker["send_next"] = nxt
            cv.notify_all()

    def _dispatch_command_async(
        self,
        worker: dict[str, Any],
        task: Any,
        command: dict[str, Any],
    ) -> None:
        """Write ``command`` to the worker's stdin from a daemon thread.

        On failure (write raises OR times out via process death),
        mark the task as error + restart the worker. We can't
        observe a blocked write directly, but a long-blocked
        worker is the same observable thing as a dead one — it
        stops emitting events, so the next progress tick reveals
        the wedge.
        """
        app = self.app
        epoch = getattr(task, "lan_epoch", 0)
        msg = _dispatch_lines(command)
        worker_id = worker.get("id", "?")
        target = self._send_target(worker)
        ticket = self._take_send_ticket(target)
        task_id = command.get("task_id") or task_correlation_id(task)
        process = target["process"]

        def _worker_dispatch() -> None:
            sending = False
            try:
                outgoing = msg
                if command.get("output_formats"):
                    # Watch, download and resume jobs can bypass preflight.
                    # Recovery must look for the same files we ask for.
                    if getattr(task, "checked_output_template", None) is None:
                        task.output_formats = output_formats_for(task, command["output_formats"])
                        outgoing = _dispatch_lines({**command, "output_formats": task.output_formats})
                    # The directory may be on a slow share. Snapshot before
                    # sending the command, without blocking the Tk thread.
                    task._pre_dispatch_outputs = self._snapshot_previous_outputs(task)
                if command.get("lan_code") and (
                        epoch != vars(app).get("_lan_epoch", 0) or getattr(task, "cancelled", False)
                        or command["lan_code"] != vars(app).get("_lan_code")
                        or command["lan_model"] != vars(app).get("_lan_model")):
                    raise RuntimeError(_("Check the private code."))
                sending = True
                self._ordered_stdin_write(target, ticket, outgoing)
            except Exception as e:
                if not sending:
                    self._pass_send_turn(target, ticket)
                logger.exception(
                    "Failed to dispatch task to worker %s: %s",
                    worker_id, e,
                )
                # Marshal the error back onto the worker_events
                # queue so the Tk poll loop handles cleanup on the
                # main thread (status flip + restart).
                try:
                    app.worker_events.put({
                        "event": "error",
                        "message": f"Failed to dispatch task: {e}",
                        "task_id": task_id,
                        "dispatch_failed": True,
                        "_pid": process.pid if process is not None else 0,
                        "_worker_id": worker_id,
                        "_token": target["token"],
                    })
                except Exception:
                    logger.exception(
                        "Could not enqueue dispatch failure event"
                    )

        try:
            threading.Thread(
                target=_worker_dispatch,
                name=f"dispatch-w{worker_id}",
                daemon=True,
            ).start()
        except BaseException:
            self._pass_send_turn(target, ticket)
            raise

    def _send_command_async(
        self, worker: dict[str, Any], command: dict[str, Any]
    ) -> None:
        """Fire-and-forget a control command (cancel/pause/resume) to a
        worker's stdin from a daemon thread.

        Restore the previous pause state if the latest control cannot
        be sent. Cancel has its own deadline and stays terminal.
        """
        msg = json.dumps(command) + "\n"
        worker_id = worker.get("id", "?")
        # Taken here, on the caller's thread, so two controls sent in a row
        # reach the worker in that order whatever the writer threads do.
        target = self._send_target(worker)
        ticket = self._take_send_ticket(target)
        pause_request = command.get("action") in ("pause", "resume")
        events = getattr(self.app, "worker_events", None)
        if pause_request and events is not None:
            if worker.get("pause_task_id") != command.get("task_id") or not worker.get("pause_requests"):
                worker["pause_task_id"] = command.get("task_id")
                worker["pause_requests"] = {-1: command["action"] == "resume"}
            worker["pause_requests"][ticket] = command["action"] == "pause"
        pending = None
        if command.get("action") in ("cancel", "scribe_answer"):
            import time as _time
            pending = {
                "process": worker.get("process"), "task": worker.get("task"),
                "started": _time.monotonic(), "sent": threading.Event(), "action": command["action"],
            }
            current = worker.get("pending_cancel_send")
            if (current is None or current["sent"].is_set() or current["process"] is not pending["process"]
                    or current["task"] is not pending["task"]):
                worker["pending_cancel_send"] = pending

        def report(error: Exception | None = None) -> None:
            if pause_request and events is not None:
                events.put({
                    "event": "control_send_failed" if error is not None else "control_sent",
                    "_worker_id": worker_id, "_pid": getattr(target["process"], "pid", None),
                    "_token": target["token"], "ticket": ticket,
                    "task_id": command.get("task_id"), "action": command["action"],
                    "message": f"Could not send {command['action']}: {error}" if error else "",
                })

        def _send() -> None:
            try:
                self._ordered_stdin_write(target, ticket, msg)
            except Exception as e:  # noqa: BLE001
                report(e)
                logger.warning(
                    "control %r to worker %s failed: %s",
                    command.get("action"), worker_id, e,
                )
            else:
                report()
                if pending is not None:
                    pending["sent"].set()

        try:
            threading.Thread(
                target=_send,
                name=f"control-w{worker_id}",
                daemon=True,
            ).start()
        except BaseException as exc:
            self._pass_send_turn(target, ticket)
            if not isinstance(exc, Exception) or events is None:
                raise
            report(exc)

    def send_control(self, task: Any, action: str) -> bool:
        """Send cancel/pause/resume to the worker running ``task``.

        Returns True if a worker was found and the command dispatched.
        The worker's reader thread applies it to the task whose correlation
        id matches (a control can never be applied to a different task),
        parking it until that task registers if the control overtook the
        transcribe on the pipe; a control with no matching task is reported
        back as ``control_unmatched`` instead of silently vanishing.
        A blocked decoder can save its accepted prefix on the control
        thread. An unshared loader has no file to save. False means no
        worker will acknowledge this request.
        """
        for worker in self.app.workers:
            if worker.get("task") is task:
                if action == "cancel" and getattr(task, "cancelled", False):
                    task.status = "cancelling"
                # Same id the transcribe command carried (task_correlation_id
                # caches it on the task), so the worker pairs the two even if
                # this line wins the stdin-lock race.
                self._send_command_async(
                    worker,
                    {"action": action, "task_id": task_correlation_id(task)},
                )
                return True
        if action == "cancel" and getattr(task, "cancelled", False):
            sample = _task_loader(task)
            if any(row is not task and row.status == "waiting" and _task_loader(row) == sample
                   for row in getattr(self.app, "queue", ())):
                # Another file needs a model, but not from a loader that already
                # stopped moving: end that one, the queue starts a new one.
                for worker in list(self.app.workers):
                    if worker.get("stall_task") is task and worker.get("task") is None and not worker.get("ready"):
                        self._clear_stall(worker)
                        self.retire_worker(worker)
                return False
            for worker in self.app.workers:
                process = worker.get("process")
                state = worker.get("work")
                # Before the first poll only a queue-spawned loader belongs to this file.
                owns = (state["task"] is task and state.get("process") is process if state
                        else worker.get("temporary") and task in getattr(self.app, "queue", ()))
                if (not owns or _worker_loader(worker) != sample or worker.get("task") is not None
                        or worker.get("ready") or worker.get("loaded") or self._others_wait_for(worker["id"])
                        or process is None or process.poll() is not None or worker.get("shutdown_process") is process):
                    continue
                self._stop_target(worker, process)
                try:
                    process.kill()  # no file has been dispatched to this loader
                except OSError:
                    self._stop_in_background(worker, process, keep_tracked=True)
                worker["task"] = task
                task.status = "cancelling"
                keep_unused_resume(task)
                return True
        return False

    def finish_task(self, worker: dict[str, Any], keep_status: bool = False) -> None:
        task = worker["task"]
        if not task:
            return
        import time as _time
        # Freeze the Elapsed-column counter ASAP — irrespective of
        # which terminal status (finished / cancelled / error) the
        # task ended in. Before this, app.fmt_time kept incrementing
        # via time.time() - start_time forever.
        if getattr(task, "end_time", None) is None:
            task.end_time = _time.time()
        was_cancelling = task.status == "cancelling"
        if was_cancelling:
            task.status = "cancelled"
        _name_kept_text(task)
        # A Cancel that arrived after the worker had already written ALL its
        # files (or had found no speech) still ends in a ``done`` event that
        # carries the result: that run is finished, not cancelled, so its
        # history row and result card must exist. A partial set (a cancel
        # during the export steps) stays cancelled.
        completed_despite_cancel = bool(
            not keep_status
            and task.cancelled
            and (
                getattr(task, "no_speech", False)
                or self._written_outputs_cover_formats(task)
            )
        )
        newly_finished = (
            not keep_status and (not task.cancelled or completed_despite_cancel)
        )
        origin = getattr(task, "source_download", None)
        if newly_finished and origin is not None and not getattr(origin, "make_subbed_video", False):
            # An empty delivery or a file removed before the event arrived
            # cannot be opened, even when the decoder reported success.
            from app.domain.task_outputs import pick_openable_transcript, pick_transcript_json
            delivered = [str(p) for p in (getattr(task, "output_paths", None) or []) if p]
            if not (pick_openable_transcript(delivered) or pick_transcript_json(delivered, must_exist=True)):
                newly_finished = False
                task.status = "error"
                task.error_reason = "The transcript file could not be found."
        if newly_finished and getattr(task, "recovery_note", "") == APP_STOP_NOTE:
            task.recovery_note = ""
        # The status this run must be recorded/reported under. task.status
        # itself isn't flipped to "finished" until after the history write
        # below (see the ordering comment there) -- history must record
        # the REAL terminal status, not whatever task.status still held
        # from mid-run (e.g. "running") at the moment this call happens.
        terminal_status = "finished" if newly_finished else task.status
        if terminal_status == "cancelled" and not getattr(task, "resume_checkpoint_id", ""):
            # Resume is offered for a cancelled run only when its own checkpoint is on disk.
            self._adopt_owned_checkpoint(task)
        # Phase 3a — finalise the history row BEFORE reporting success to
        # the UI. This used to run AFTER show_last_result below: the user
        # saw the "done, here are the files" card, and only THEN did the
        # history write happen -- so a write failure (a locked history.db
        # on Windows + antivirus is this module's own documented common
        # case) landed after success was already reported, silently
        # leaving the durable record in its pre-dispatch state forever.
        # The repo's own standing rule ("a completed transcription must
        # reach durable storage before the UI/worker reports success")
        # requires this ordering, not just the write eventually happening.
        app = self.app
        history = getattr(app, "history", None)
        # Best-effort word count + audio duration from the produced JSON
        # sidecar (computed once; reused by history + the usage-stats POST).
        # Only a run that finished has words: for a cancelled or failed run the
        # file fallback would count the ``<stem>.json`` an earlier run left.
        word_count, audio_duration = (
            self._derive_transcript_stats(task) if newly_finished else (0, 0.0)
        )
        persisted = False
        adopted = (history is not None and terminal_status in ("finished", "error")
                   and _adopt_waiting_row(task))
        if history is not None and getattr(task, "history_id", 0):
            import time as _time
            try:
                duration = (_time.time() - task.start_time) if task.start_time else 0.0
                # Prefer the worker-reported written paths (accurate for
                # docx/pdf + de-duped names); fall back to deriving from
                # config for older workers / interrupted runs.
                written = getattr(task, "output_paths", None)
                # Honour an explicit empty list from an older no-speech
                # worker, never names derived from the current config.
                if written or (written is not None and getattr(task, "no_speech", False)):
                    paths = list(written)
                elif not newly_finished:
                    # A cancelled or failed run wrote nothing: record no files,
                    # never names derived from the settings.
                    paths = []
                else:
                    # os.path.splitext (not rsplit('.',1)) so a source like
                    # 'C:\my.media\clip' (dot in a folder, extensionless
                    # file) doesn't derive base='C:\my' and record bogus
                    # 'C:\my.srt' paths. Matches the base used everywhere
                    # the actual outputs are written (transcriber.py).
                    # What THIS run was dispatched to write (the snapshot
                    # stamped at dispatch, incl. the subbed-video srt), not
                    # the live config — which can have changed since, and
                    # whose keys are not the on-disk extensions ("elan"
                    # writes .eaf). Same derivation as
                    # _outputs_complete_unchecked, re-run "(N)" set included.
                    paths = self._default_output_paths(task)
                    if paths:
                        paths = _newest_output_set(paths, task.file_path)
                run_options = None
                if (adopted or getattr(task, "audio_track", None) is not None or getattr(task, "repair_name", None)
                        or getattr(task, "retry_output_id", "")):
                    run_options = task_run_options(task, dispatched=True)
                receipt = getattr(task, "resume_checkpoint_id", "")
                legacy = getattr(task, "resume_legacy_digest", "")
                if terminal_status == "error" and (receipt or legacy):
                    run_options = {
                        **task_run_options(task, dispatched=True),
                        **({"resume_checkpoint_id": receipt} if receipt else {"resume_legacy_digest": legacy}),
                        "resume_language": getattr(task, "language", None) or "",
                        "resume_settings": task_settings.history_snapshot(
                            getattr(task, "task_settings", None) or {},
                        ),
                    }
                fields = dict(
                    output_paths=paths,
                    duration_seconds=float(duration),
                    language=_reported_language(task),
                    word_count=word_count,
                    # A finished run with empty outputs keeps a note in the
                    # row, so the record says why it has no words. Any other
                    # run records its recovery_note (set during this attempt
                    # only: dispatch clears it), e.g. why a hung job failed.
                    error=(
                        _finished_note(task)
                        if newly_finished
                        else str(getattr(task, "recovery_note", "") or "")
                    ),
                    # How fast the run went, with what model on what device
                    # (worker-reported; 0 / "" when not measured).
                    speed_x=float(getattr(task, "speed_x", 0.0) or 0.0)
                    if newly_finished else 0.0,
                    device=str(getattr(task, "speed_device", "") or "")
                    if newly_finished else "",
                    model=str(getattr(task, "speed_model", "") or "")
                    if newly_finished else "",
                )
                if adopted:
                    fields["waiting_path"] = task.file_path
                try:
                    persisted = _retry_on_lock(lambda: history.finish_transcription(
                        task.history_id, status=terminal_status, **fields,
                        **({"run_options": run_options} if run_options is not None else {}),
                    ))
                except Exception:
                    if newly_finished and hasattr(history, "defer_finish"):
                        from core import output_receipt

                        history.defer_finish(task.history_id, receipt=output_receipt.retain(task), **fields,
                                             audio_track=getattr(task, "audio_track", None))
                    raise
                if persisted and newly_finished and getattr(task, "separate_channels", False):
                    from core.channel_transcription import history_saved
                    history_saved(task.run_id)
                if not persisted:
                    # Surfaced, not swallowed: the transcript FILES are
                    # still safely on disk (the worker wrote them before
                    # ever sending "done"), but the supplementary History/
                    # Stats DB record for this run did not persist -- the
                    # user should know, even though this alone doesn't
                    # withhold the success card below.
                    app.log(for_person(
                        about_file(task.file_path, _("The transcript is saved, but not listed in History."))
                        if newly_finished else _("Something went wrong."), problem=True,
                        detail=f"History record for '{task.file_path}' was not saved (no matching row); "
                               "the transcript files themselves are still on disk."))
            except Exception as e:  # noqa: BLE001
                logger.error(
                    "History record update failed for %r: %s (the history row "
                    "stays 'running'; the transcript files are on disk)",
                    task.file_path, e,
                )
                app.log(
                    f"History record update failed: {e}; the transcript "
                    "files themselves are still on disk."
                )
        pending = getattr(task, "waiting_history_id", 0)
        if ((newly_finished and (pending or getattr(task, "resume_interrupted_ids", ())))
                or (terminal_status == "cancelled" and pending and not getattr(task, "history_id", 0))):
            # It ran without a row of its own, so its old offer must not come back.
            app._dismiss_waiting_resume(task)
        if newly_finished:
            task.status = "finished"
            task.progress = 100
            # A reader may still be rendering slices or copying the original
            # text. Failed and cancelled jobs can reopen their drafts later.
            if getattr(task, "draft_cues", None):
                reader = getattr(task, "draft_window", None)
                if reader is None:
                    task.draft_cues = []
                else:
                    def release(event: Any) -> None:
                        if event.widget is reader and getattr(task, "draft_window", None) in (None, reader):
                            task.draft_cues = []

                    from tkinter import TclError
                    try:
                        reader.bind("<Destroy>", release, add="+")
                    except TclError:  # The reader closed during teardown.
                        task.draft_cues = []
            # The result card says it: History lists every other result.
            task.not_in_history = not persisted
            if persisted and getattr(task, "comparison_source", None):
                try:
                    app.complete_transcript_comparison(task)
                except Exception:  # the result is already recorded in History
                    logger.exception("Could not link the transcript comparison")
                    app.log(for_person(
                        _("The transcript was saved, but the comparison could not be opened."), problem=True))
            # Surface the success on the Transcribe tab so the user
            # sees a real "this is done, here are the files" card
            # rather than just a Treeview row flipping to "finished".
            try:
                self.app.show_last_result(task)
            except Exception:  # noqa: BLE001 - the files are saved already
                logger.exception("Could not show the last-result card")
            try:
                self.app.note_finished_language(task)
            except Exception:  # noqa: BLE001 - only an offer; the files are saved already
                logger.exception("Could not offer a model for the detected language")
            if getattr(task, "open_when_done", False):
                try:
                    self.app.open_sample_result(task, automatic=True)
                except Exception:  # noqa: BLE001
                    logger.exception("Could not open the sample clip result")
            elif not getattr(task, "lan_host", ""):
                # Saved and reported: now the optional Obsidian note / webhook.
                self._run_finish_hooks(task, audio_duration, worker)
        if was_cancelling:
            from app.widgets.tabs import task_status_label

            ended = task_status_label(task) if task.status != "cancelled" else _(
                "{name}: cancelled at {percent}%", name=os.path.basename(task.file_path),
                percent=int(getattr(task, "progress", 0) or 0))
            status = getattr(app, "status_var", None)
            if status is not None and callable(getattr(status, "get", None)) and status.get() == _("Cancelling…"):
                status.set(ended)
            bar = getattr(app, "status_bar", None)  # the line under the tabs has its own text
            if bar is not None and bar.message == _("Cancelling…"):
                bar.say(ended)
        # P4-4 — usage stats POST (best-effort, daemon thread, swallows all
        # errors). post_stats_async checks telemetry_opt_in + stats_url.
        # A finished run posts its real counts. A run that ends in a terminal
        # "error" or "cancelled" posts a row with 0 words and 0:00 so the
        # maintainer can see failure rates; the collector keeps the status
        # field, so those rows are told apart from a genuinely empty
        # transcription (status "finished"). A call that leaves the task
        # non-terminal (a requeue) posts nothing, and one run posts at most
        # one failure row (guard keyed on the run's start_time).
        if newly_finished:
            self._post_usage_stats(task, word_count, audio_duration, worker)
        elif terminal_status in ("error", "cancelled"):
            if getattr(task, "recovery_note", "") == APP_STOP_NOTE:
                app.log(for_person(
                    about_file(task.file_path, _("The transcription stopped before it finished; try the file again.")),
                    detail=f"{APP_STOP_NOTE} {os.path.basename(task.file_path)}", problem=True,
                    path=task.file_path))
            run_key = getattr(task, "start_time", None)
            if getattr(task, "_failure_stats_posted_for", object()) != run_key:
                try:
                    task._failure_stats_posted_for = run_key
                except Exception:  # noqa: BLE001 - frozen/slotted task: no guard
                    pass
                self._post_usage_stats(
                    task, 0, 0.0, worker, status=terminal_status
                )
                if terminal_status == "error":
                    self._note_failure_for_offer(task)
        # If this task was auto-spawned from a download, the Download row
        # mirrored "transcribing" + live progress while it ran. It's
        # terminal now (finished / error / cancelled) — restore that row to
        # "finished" (the download itself succeeded) and unlink.
        dl = getattr(task, "source_download", None)
        if (dl is None and newly_finished and getattr(task, "download_id", 0)
                and any(p and os.path.isfile(str(p)) for p in getattr(task, "output_paths", None) or [])):
            # The row is gone from the list, but the next launch would offer its request again.
            drop_download_request(app, task.download_id)
        # Only restore a row still showing "transcribing" — never clobber a
        # download the user cancelled/removed while it was transcribing.
        if dl is not None and getattr(dl, "status", None) == "transcribing":
            if newly_finished:
                # Keep the transcript files on the row: the person who gave a link must be
                # able to open the result from the Download tab.
                try:
                    dl.transcript_paths = [str(p) for p in (getattr(task, "output_paths", None) or [])
                                           if p and os.path.isfile(str(p))]
                    dl.transcript_language = str(
                        getattr(task, "language", "") or getattr(task, "detected_language", "") or "")
                except Exception:  # noqa: BLE001 - the transcript is saved already
                    logger.debug("Could not remember the transcript files on the download row", exc_info=True)
            dl.transcription_task = None
            task.source_download = None
            if getattr(dl, "make_subbed_video", False):
                # "Make subtitled video": burn this run's SRT next, or close
                # the row as error/cancelled (the files written so far stay).
                from app.services import subbed_video
                try:
                    subbed_video.after_transcription(app, dl, task, newly_finished)
                except Exception as e:  # noqa: BLE001 - the transcript is saved already
                    logger.exception("Could not start the subtitle burn")
                    subbed_video.fail_unstarted_burn(app, dl, e)
            else:
                if newly_finished and getattr(dl, "transcript_paths", None):
                    dl.transcript_error = ""
                    drop_download_request(app, getattr(dl, "history_id", 0))
                else:
                    dl.transcript_error = "cancelled" if terminal_status == "cancelled" else "error"
                dl.status = "finished"
                dl.progress = 100
            if getattr(dl, "status", "") in ("finished", "error", "cancelled") and getattr(dl, "end_time", None) is None:
                dl.end_time = _time.time()  # freeze the Time column now that the row is really done
            try:
                app.refresh_download_queue()
            except Exception:  # noqa: BLE001
                pass
        # Record the attempt's actual failure before restoring the Queue display.
        _restore_resume_draft(task)
        task._pre_dispatch_outputs = None
        self._clear_stall(worker)
        worker.pop("work", None)
        worker["task"] = None
        if getattr(task, "repair_name", None):
            app._dismiss_repaired_audio(task)
        chain_failed = getattr(dl, "make_subbed_video", False) and getattr(dl, "status", None) in ("error", "cancelled")
        count_success = newly_finished and not chain_failed and not getattr(task, "open_when_done", False)
        if (not count_success or task.cancelled) and getattr(app, "__dict__", {}).get("_star_longest"):
            app._star_queue_end()
        # The gentle star invitation counts real jobs only (not the sample clip)
        # and shows its bar when nothing else is running.
        if newly_finished and not getattr(task, "open_when_done", False):
            if persisted and not getattr(task, "no_speech", False):
                try:
                    app.offer_first_file_result(task)
                except Exception:  # noqa: BLE001 - the transcript is saved already
                    logger.exception("Could not offer the first-file result")
        if count_success:
            try:
                # The worker's speed meter covers only this decode. Transcript
                # timestamps can include an entire checkpoint on an export-only
                # resume, or a long lead-in before a short selected range.
                covered = getattr(task, "speed_audio_s", 0.0)
                if (not task.cancelled and not getattr(task, "no_speech", False)
                        # A resumed transcript can inherit all its words from the checkpoint.
                        and not getattr(task, "speed_resumed", False)
                        and word_count > 0 and covered > 0):
                    app.note_job_success(media_seconds=covered)
                else:
                    app.note_job_success()
            except Exception:  # noqa: BLE001
                logger.exception("Could not count the finished job")
        if newly_finished:
            try:
                from app.domain.queue_estimate import remember
                remember(app.__dict__.setdefault("_queue_rates", {}), task)
            except Exception:
                logger.debug("Cannot estimate from this run", exc_info=True)
        desktop_alert.job_ended(app, task)
        app.update_overall_progress()
        if not any(
            getattr(t, "status", "") in ("waiting", "running", "paused")
            for t in (getattr(app, "queue", None) or ())
        ):
            self._low_memory_warned_batch = False
        if worker.get("sample_model") or worker.get("transport_failed") or (
            worker.get("temporary") and worker.get("restart_after_exit") is None
            and not any(t.status == "waiting" and _task_loader(t)[1] == _worker_loader(worker)[1]
                        for t in app.queue)
        ):
            self.retire_worker(worker)
        elif (newly_finished and persisted and origin is None and _short_recording(task)
              and worker.get("spawn_backend") == "faster_whisper"
              and not self._refill_pending and any(t.status == "waiting" for t in app.queue)):
            self._refill_pending = True
            app.after_idle(self._refill_short_queue)

        if getattr(task, "lan_retry_local", False) and task.status == "cancelled" and not app._closing:
            task.lan_retry_local = False
            app._retry_locally(task)

    def _note_failure_for_offer(self, task: Any) -> None:
        """Hand a failed task's diagnostic record to the (consent-based) offer; never raises into task handling."""
        try:
            offer = getattr(self.app, "diagnostic_offer", None)
            if offer is not None:
                offer.note(task)
        except Exception:  # noqa: BLE001
            logger.debug("Diagnostic offer failed", exc_info=True)

    def _run_finish_hooks(
        self, task: Any, audio_duration: float, worker: dict[str, Any] | None = None,
    ) -> None:
        """Hand a finished, saved job to the optional Obsidian note / webhook.

        Runs on a daemon thread inside ``core.finish_hooks``; nothing here may
        raise into the task-done handler.
        """
        try:
            cfg = self.app.app_config
            pdf_parts = getattr(task, "_pdf_parts", [])
            task._pdf_parts = []
            if not (cfg.get("obsidian_vault_dir") or cfg.get("finish_webhook_url")):
                return
            import time as _time
            from core import finish_hooks
            link = str(getattr(getattr(task, "source_download", None), "url", "") or "")
            model = getattr(task, "speed_model", "")
            if not model:
                snapshot = self._engine_snapshot()
                worker_info = worker or {}
                engine = worker_info.get("spawn_backend", snapshot["spawn_backend"])
                model = (worker_info.get("model_name", snapshot["model_name"])
                         if engine == "faster_whisper" else engine)
            duration = float(audio_duration or 0.0)
            start = float(getattr(task, "clip_start", None) or 0.0)
            end = float(getattr(task, "clip_end", None) or 0.0)
            if start > 0 or end > 0:
                # Cue times stay on the source timeline. The speed meter
                # measures the actual clip, including any trailing silence.
                covered = float(getattr(task, "speed_audio_s", 0.0) or 0.0)
                if math.isfinite(covered) and covered > 0:
                    duration = covered
                elif not getattr(task, "no_speech", False):
                    duration = max(0.0, duration - start)
                if end > start:
                    duration = min(duration, end - start)
            proof = getattr(task, "_export_proof", None)
            stamp = getattr(task, "transcript_stamp", None)
            digests = None
            if (isinstance(proof, (tuple, list)) and len(proof) == 2 and proof[0]
                    and proof[0] == getattr(task, "run_id", None) and isinstance(proof[1], dict)):
                digests = dict(proof[1])
            elif (isinstance(stamp, (tuple, list)) and len(stamp) == 2
                  and isinstance(stamp[0], str) and isinstance(stamp[1], str)):
                digests = {stamp[0]: stamp[1]}
            elif not (cfg.get("obsidian_vault_dir") or cfg.get("finish_webhook_include_text")):
                digests = {}  # Metadata-only webhooks need no file access.
            job = finish_hooks.FinishedJob(
                job_id=task_correlation_id(task),
                title=os.path.splitext(os.path.basename(task.file_path))[0],
                source=link or str(task.file_path),
                status="finished",
                language=_reported_language(task),
                model=str(model or ""),
                duration=duration,
                output_paths=[str(p) for p in (getattr(task, "output_paths", None) or [])],
                finished_at=_time.time(),
                pdf_parts=pdf_parts, digests=digests,
            )
            finish_hooks.deliver_async(cfg, job)
        except Exception:  # noqa: BLE001 - the transcript is saved already
            logger.exception("Could not start the finish hand-offs")

    def _written_outputs_cover_formats(self, task: Any, paths: list[str] | None = None) -> bool:
        """True when the worker-reported output files exist, are non-empty and
        cover every requested output format, including formats sharing an extension."""
        try:
            written = paths if paths is not None else [
                str(p) for p in (getattr(task, "output_paths", None) or [])
            ]
            if not written:
                return False
            formats = getattr(task, "output_formats", None)
            if formats is None:
                formats = self.app.app_config.get("output_formats") or ["srt", "json"]
            from core.writers import extension_for
            wanted = Counter(extension_for(f) for f in {str(f) for f in formats})
            transcript = pick_transcript_json(written, getattr(task, "file_path", None))
            got = Counter(
                os.path.splitext(p)[1].lower().lstrip(".")
                for p in {os.path.normcase(p) for p in written}
                if not is_sidecar_json(p) or (transcript and p == os.path.normcase(transcript))
            )
            if not wanted <= got:
                return False
            return all(os.path.getsize(p) > 0 for p in written)
        except Exception:  # noqa: BLE001 - unsure: keep the cancelled outcome
            return False

    def _derive_transcript_stats(self, task: Any) -> tuple[int, float]:
        """Best-effort ``(word_count, audio_duration)`` from a produced
        output file. Prefers a JSON sidecar (cheapest to parse), but a user
        whose ``output_formats`` doesn't include "json" would otherwise
        always get ``word_count=0`` even though e.g. the .srt/.docx they DID
        write is full of real words — so this falls back to re-parsing
        whichever other produced transcript ``core.convert`` can read back
        into segments. Returns ``(0, 0.0)`` when nothing usable is found —
        never raises (stats are best-effort; the imports sit inside the
        try so even an ImportError degrades to (0, 0.0) instead of
        breaking the task-done handler)."""
        try:
            from core import convert as _convert
            from core import stats as _stats
            from core import translate_task as _translate
            # Prefer the worker-computed numbers from the "done" event —
            # they exist regardless of which output formats were selected.
            # 0 words falls through to the file-based path so an older
            # worker (which never sends the fields) still gets counted.
            wc = int(getattr(task, "word_count", 0) or 0)
            duration = float(getattr(task, "audio_duration", 0.0) or 0.0)
            if wc > 0 or duration > 0.0:
                return wc, duration
            if getattr(task, "no_speech", False):
                # No words by definition; the file-based fallback below would read
                # the ``<stem>.json`` an earlier run of the same file left behind.
                return 0, duration
            paths = list(getattr(task, "output_paths", None) or [])
            # The transcript JSON, never the auto-chapters sidecar.
            json_path = task_transcript_json(task, must_exist=True) or ""
            if not paths and not json_path and getattr(task, "file_path", ""):
                # Only legacy jobs without known paths need the default name.
                # A different attempt can own it when this job has its own files.
                # Same stem the worker wrote, including a retry's isolated name.
                cand_base = task_output_stem(task.file_path, getattr(task, "retry_output_id", ""))
                if (
                    _translate.normalise_task(getattr(task, "whisper_task", None))
                    == _translate.TASK_TRANSLATE
                ):
                    cand_base = _translate.translated_base(cand_base)
                cand = cand_base + ".json"
                if os.path.isfile(cand):
                    json_path = cand
            if json_path and os.path.isfile(json_path):
                try:
                    with open(json_path, "r", encoding="utf-8") as f:
                        segments = json.load(f)
                except (OSError, ValueError) as e:
                    # A damaged/unreadable sidecar must not hide a valid SRT.
                    logger.debug("could not read transcript JSON stats: %s", e)
                    segments = None
                if isinstance(segments, list):
                    return (
                        _stats.count_words_in_segments(segments),
                        _stats.audio_duration_from_segments(segments),
                    )
            # No JSON sidecar (or it didn't parse as a list) — try any other
            # produced format core.convert knows how to read back. On-disk
            # extensions for PARSE_FORMATS, per core.convert's own mapping
            # (elan -> .eaf, inqscribe -> .inqscr; the rest match their name).
            parseable_exts = {"json", "srt", "vtt", "tsv", "otr", "eaf", "inqscr"}
            for p in paths:
                ext = os.path.splitext(str(p))[1].lower().lstrip(".")
                if ext not in parseable_exts or not os.path.isfile(p):
                    continue
                if is_sidecar_json(str(p)):
                    continue  # chapters, not a transcript
                try:
                    segments = _convert.parse_to_segments(p)
                except _convert.ConvertError:
                    continue
                return (
                    _stats.count_words_in_segments(segments),
                    _stats.audio_duration_from_segments(segments),
                )
            return 0, 0.0
        except Exception as e:  # noqa: BLE001
            logger.debug("could not derive transcript stats: %s", e)
            return 0, 0.0

    def _post_usage_stats(
        self, task: Any, word_count: int, audio_duration: float,
        worker: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> bool:
        """Fire the usage-stats POST (best-effort, off-thread); True when one was started.

        ``status`` is the terminal status to report ("finished", "error" or
        "cancelled"); it defaults to the task's own status.

        Gated inside ``core.stats.post_stats_async`` on
        ``telemetry_opt_in`` + a non-empty ``stats_url`` — a no-op otherwise.
        """
        if getattr(task, "lan_host", ""):
            return False
        app = self.app
        try:
            from core import stats as _stats
            import time as _time
            ai_time = (
                (_time.time() - task.start_time) if task.start_time else 0.0
            )
            # Report the model that actually transcribed. The config's
            # Whisper model name is only the truth for faster_whisper —
            # an alternative engine (whisper.cpp / cloud / NVIDIA) never
            # touches it, so those rows used to claim e.g.
            # "faster-whisper-large-v3" for an NVIDIA Parakeet run.
            # The worker's spawn-time snapshot wins over the live config: a
            # model or engine change declined while a job ran leaves that
            # worker on the old one.
            snap = self._engine_snapshot()
            if worker is not None and "spawn_backend" in worker:
                snap = {k: str(worker.get(k, v)) for k, v in snap.items()}
            backend = snap["spawn_backend"]
            if backend == "faster_whisper":
                model = snap["model_name"]
            elif backend == "nvidia_asr":
                from core.backends.nvidia_asr import DEFAULT_MODEL_ID
                model_id = snap["spawn_nvidia_model_id"] or DEFAULT_MODEL_ID
                model = f"{backend}:{model_id}"
            else:
                model = backend
            # No file name or path: the payload never says what was
            # transcribed (core.stats.build_stats_payload has no file field),
            # and a local model folder in nvidia_asr_model_id is sent as
            # "local-model" (core.stats.public_model_name).
            from core.failure_clue import context_clue, sanitise_clue
            terminal = status or getattr(task, "status", "") or ""
            # Worker observations win; the parent supplies only missing local facts.
            observed = getattr(task, "failure_clue", None) or {}
            context = sanitise_clue(context_clue(task, device=(worker or {}).get("device", "unknown"), probe=False), status=terminal)
            context.update((worker or {}).get("run_context", {}))
            context.update(observed)
            if getattr(task, "source_download", None) is not None:
                context["input_kind"] = "download"  # The association exists only in the parent.
            if worker is not None and "spawn_backend" in worker:
                context["model_choice"] = str(worker.get("spawn_model_choice") or "")
            else:
                context["model_choice"] = str(app.app_config.get("model_choice") or "")
            if terminal == "cancelled":
                context["cancel_reason"] = (
                    getattr(task, "_telemetry_stop_reason", "other")
                    if getattr(task, "recovery_note", "") == APP_STOP_NOTE else "user"
                )
            payload = _stats.build_stats_payload(
                model=model,
                language=_reported_language(task),
                audio_duration=audio_duration,
                transcription_time=ai_time,
                status=terminal,
                word_count=word_count,
                install_id=_stats.install_id_for(app.app_config),
                failure_clue={"device": (worker or {}).get("device") or "unknown", **context},
            )
            return _stats.post_stats_async(app.app_config, payload)
        except Exception as e:  # noqa: BLE001
            logger.debug("usage stats wiring skipped: %s", e)
            return False

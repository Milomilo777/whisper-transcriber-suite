"""Long-lived transcription worker.

Reads JSON commands from stdin, emits JSON events on stdout. The
protocol is intentionally frozen — adding fields is safe, renaming
or removing them breaks the parent UI.

Events emitted:
  - ``ready``  ([device, compute_type, requested_device, downgraded, fallback_reason])
                                       : model loaded; accepting commands.
    The device fields are additive (R3) — they report which device the model
    actually loaded onto and whether a requested CUDA load self-healed onto
    CPU. Older parents that don't read them keep working unchanged.
  - ``warning``  (code, message[, reason, requested_device, device, compute_type])
                                       : a condition the caller should know about
    that does not stop the work. Additive: a parent that does not know the
    event or a ``code`` ignores it. ``code`` ``gpu_fallback_cpu`` means a
    requested GPU could not be used and the model runs on the CPU, so the job
    will be much slower; ``reason`` is the engine's explanation, ``message`` a
    plain-English sentence for a person or an AI assistant. It is sent once per
    fallback: right after ``ready`` when the load fell back, or while a task
    runs when a CUDA decode failure moved the model to the CPU later. A normal
    GPU run and a run that asked for the CPU never send it.
  - ``gpu_restored`` (compute_type)     : a later job is back on CUDA
  - ``startup_error``                  : model failed to load; exiting
  - ``log``       (message)             : free-text log line
  - ``cues``      (task_id, run_id, first, items)
                                       : keep the first N accepted lines,
    then append [source start, source end, text] rows. A reset has no rows.
  - ``progress``  (percent[, speed_x, eta_s])
                                       : current task progress 0–100; the
    additive speed fields are the decode's smoothed speed (x real time) and
    time left in seconds (core.speed_meter), sent once there is enough data.
  - ``language_detected`` (language, probability, file_path)
  - ``started``   (file_path[, task_id])  : task accepted
  - ``done``      (file_path[, task_id])  : task finished writing outputs
    (additive: word_count, audio_duration, no_speech, and speed_x,
    speed_audio_s, speed_seconds, speed_resumed, model, device when the run
    measured its speed)
  - ``error``     (message[, file_path][, task_id]): task or worker error
  - ``control_applied`` (action, task_id[, delayed])
                                          : a cancel/pause/resume was applied
  - ``control_unmatched`` (action, task_id, reason)
                                          : a control could not be applied

Commands accepted on stdin (one JSON object per line):
  - ``{"action": "shutdown"}``
  - ``{"action": "transcribe", "file_path": "...", "language": "...",
     "task_id": "<optional>", "settings": {<optional per-task options>}}``
    ``settings`` (add-only) is the parent's snapshot of the options that can
    change while this worker lives (``core.task_settings.PER_TASK_KEYS``); it
    applies to that one task, absent = this worker's own config.
  - ``{"action": "cancel", "task_id": "<optional>"}``
  - ``{"action": "pause",  "task_id": "<optional>"}``
  - ``{"action": "resume", "task_id": "<optional>"}``

cancel/pause/resume are *control* commands: a dedicated reader thread
applies them to the running task immediately, because the main thread is
blocked inside ``transcribe()`` and cannot read stdin itself. The
transcriber polls ``task.cancelled`` / ``task.paused`` between segments.

``task_id`` (add-only protocol field): an opaque correlation token chosen
by the parent, stable for one dispatched task on one worker and unique
among that worker's outstanding tasks (two different transcribes must
never reuse an id). When present on a control it must be present (and
identical) on the ``transcribe`` command of the task it targets. The
worker then applies the control ONLY to the task carrying that exact id:

  - id matches the in-flight task           -> applied immediately;
  - id matches a transcribe not yet
    registered (control overtook it on the
    pipe, or it is still queued)            -> parked (bounded) and applied
                                               when that transcribe registers;
  - no task with that id ever appears       -> after a bounded wait the
                                               control is ACKNOWLEDGED as
                                               ``control_unmatched`` instead
                                               of being silently swallowed.

An id-less control keeps the historical semantics byte for byte: applied
to whatever task is in flight, silent no-op when there is none. That keeps
old parents and ``tools/e2e_cancel_pause.py`` working unchanged, and no
new field is required of anyone.
"""
from __future__ import annotations

import base64
import errno
import json
import logging
import os
import queue
import sys
import threading
import time
from collections import deque
from functools import partial
from typing import Any, Callable, Iterator, cast

from .worker_exit import enable_native_trace, record, record_bootstrap_error
from .live_model import DICTATION_ENV, MAX_DICTATION_BYTES

if __name__ == "__main__":
    enable_native_trace()

try:
    if __name__ == "__main__":
        # Direct module launches bypass the app's transcription_worker_env().
        from .hardware import ignore_invalid_thread_counts
        ignore_invalid_thread_counts(os.environ)
    from . import task_settings
    from ._errors import OUT_OF_MEMORY_NOTE, is_memory_os_error, memory_failure
    from ._proc import parent_identity, wait_parent_gone
    from .config import load_config
    from .keep_awake import keep_awake
    from .logging_setup import setup_logging, worker_log_filename
    from .storage import profile_reader
    from .task import RESUME_REFUSED, TranscriptionTask, valid_retry_output_id
    from .media_audio import audio_ordinal, joined_past_reach
    from .translate_task import normalise_task
    from .transcriber import (
        get_effective_device,
        get_model_error,
        get_model_failure_clue,
        gpu_fallback_warning,
        load_existing_model,
        resume_transcription,
        transcribe,
    )
except BaseException as startup_exc:
    record_bootstrap_error(startup_exc)
    raise

logger = logging.getLogger(__name__)


# Audit A4: a per-worker session token assigned by the parent at
# spawn time via the WHISPER_WORKER_TOKEN env var. Attached to
# every emitted event so the parent can route correctly even if
# the OS recycles a PID between worker spawns. Empty when the
# env var is missing (older parents) — the parent falls back to
# matching by PID, preserving backwards compatibility.
_SESSION_TOKEN: str = os.environ.get("WHISPER_WORKER_TOKEN", "") or ""


# The task currently being transcribed, shared between the main thread
# (which runs transcribe()) and the stdin-reader thread (which applies
# cancel/pause/resume). Guarded by a lock; bool-flag writes on the task
# itself are atomic under the GIL, which is all the transcriber's
# between-segment poll needs.
_state_lock = threading.Lock()
_current_task: "TranscriptionTask | None" = None
_background_failure: BaseException | None = None
_background_failure_reported = False


# emit() is called from the main thread (transcribe loop), the stdin-reader
# thread (control acks / errors) and the heartbeat thread, all writing to the
# same stdout. print()'s write+flush is two operations on the underlying
# buffer; concurrent calls can interleave and corrupt a JSON line, which
# breaks the FROZEN one-JSON-object-per-line worker protocol. Serialise every
# emit under this module-level lock so each event is written + flushed
# atomically with respect to the others.
_emit_lock = threading.Lock()


def _set_current_task(task: "TranscriptionTask | None") -> None:
    global _current_task
    with _state_lock:
        _current_task = task


def _note_background_failure(exc: BaseException) -> None:
    """Stop cooperatively; the main thread reports after the task saves its work."""
    global _background_failure
    if isinstance(exc, SystemExit) and exc.code in (None, 0):
        return
    with _state_lock:
        if not _session_active:
            return
        if _background_failure is None:
            _background_failure = exc
        if _current_task is not None:
            _current_task.cancelled = True


def _report_background_failure(
    task: TranscriptionTask | None = None, *, file_path: str = "", task_id: str = "",
) -> bool:
    global _background_failure_reported
    with _state_lock:
        exc = _background_failure
        report = exc is not None and not _background_failure_reported
        if report:
            _background_failure_reported = True
    if report and exc is not None:
        _report_error(exc, task, file_path=file_path, task_id=task_id)
    return exc is not None


def _speed_fields(task: "TranscriptionTask") -> dict[str, Any]:
    """Additive "done" fields: the run's overall speed and what it covered.

    Empty when the run measured no speed (older code paths, nothing
    decoded). ``model`` / ``device`` name what produced the number so the
    result card and the history row can say "with small on CPU".
    """
    speed = float(getattr(task, "speed_x", 0.0) or 0.0)
    if speed <= 0.0:
        return {}
    fields: dict[str, Any] = {
        "speed_x": round(speed, 3),
        "speed_audio_s": round(float(getattr(task, "speed_audio_s", 0.0) or 0.0), 2),
        "speed_seconds": round(float(getattr(task, "speed_seconds", 0.0) or 0.0), 2),
        "speed_resumed": bool(getattr(task, "speed_resumed", False)),
    }
    try:
        from .transcriber import _current_backend_and_model

        backend, model = _current_backend_and_model()
        fields["model"] = model if backend == "faster_whisper" else backend
        fields["device"] = str(get_effective_device().device or "")
    except Exception:  # noqa: BLE001 - labels only; the number stands alone
        logger.debug("speed labels unavailable", exc_info=True)
    return fields


def _output_fields(written: Any, run_id: str = "") -> dict[str, Any]:
    """Keep a recovered prefix distinguishable from a complete SRT."""
    fields: dict[str, Any] = {"outputs": [str(p) for p in (written or [])]}
    by_format = getattr(written, "by_format", None)
    # The writer already stamped the exact bytes it published. Never re-read
    # a path here: a later job may already have replaced its contents.
    digests = getattr(written, "digests", None)
    path = by_format.get("json") if isinstance(by_format, dict) else None
    if isinstance(path, str) and isinstance(digests, dict):
        digest = digests.get(path)
        if isinstance(digest, bytes):
            fields["transcript_stamp"] = [path, digest.hex()]
    if isinstance(by_format, dict) and ("partial_srt" in by_format or "before_speakers" in by_format):
        fields["recovery_only"] = True
    elif (run_id and written and isinstance(digests, dict) and getattr(written, "failure", None) is None
          and all(isinstance(digests.get(p), bytes) for p in fields["outputs"])):
        fields["output_receipt"] = [run_id, {p: digests[p].hex() for p in fields["outputs"]}]
    return fields


def _pdf_handoff(task: "TranscriptionTask", task_id: str) -> int:
    """Send the published cues in logical order, before PDF glyph shaping."""
    rows = getattr(task.output_paths, "pdf_segments", None)
    if not rows or task.cancelled:
        return 0
    from .writers.base import coerce_seconds, normalize_text, unwrapped_text

    data = json.dumps([
        dict(start=coerce_seconds(s.get("start")), speaker=normalize_text(s.get("speaker")),
             text=normalize_text(unwrapped_text(s)))
        for s in rows if isinstance(s, dict) and normalize_text(s.get("text"))
    ])
    # Even double-escaped ASCII fits the parent's 1 MiB line limit.
    size = 256 * 1024
    for offset in range(0, len(data), size):
        emit("pdf_cues", task_id=task_id, run_id=task.run_id,
             index=offset // size, data=data[offset:offset + size])
    return (len(data) + size - 1) // size


def _emit_done(task: "TranscriptionTask", file_path: str, task_id: str, *, pdf_handoff: bool = False) -> None:
    """Send the ``done`` event that ends a task (also a cancelled one)."""
    from .failure_clue import context_clue, outcome_clue

    try:
        facts = outcome_clue({
            **context_clue(task, probe=False), "run_id": getattr(task, "run_id", ""), "classifier_version": "2",
            "device": getattr(task, "_failure_device", None),
            "empty_reason": (getattr(task, "_telemetry_empty_reason", None) or "no_text")
            if getattr(task, "no_speech", False) else None,
        })
    except Exception:  # noqa: BLE001 - output delivery must not depend on telemetry
        facts = {}
    _report_gpu_fallback()  # a task too short for a progress tick still tells the caller
    outputs = _output_fields(getattr(task, "output_paths", None), getattr(task, "run_id", ""))
    if pdf_handoff:
        try:
            outputs["pdf_parts"] = _pdf_handoff(task, task_id)
        except Exception:  # Optional text must never prevent completion.
            logger.warning("Could not send PDF cues for finish hooks")
    emit(
        "done",
        file_path=file_path,
        task_id=task_id,
        **outputs,
        # Added fields (protocol is add-only): transcript stats
        # computed from the in-memory segments, so the parent
        # never needs a machine-readable output file to know
        # the word count (txt/docx/pdf-only runs recorded 0).
        word_count=int(getattr(task, "word_count", 0) or 0),
        audio_duration=float(getattr(task, "audio_duration", 0.0) or 0.0),
        no_speech=bool(getattr(task, "no_speech", False)),
        empty_hint=(getattr(task, "empty_hint", "") if getattr(task, "no_speech", False)
                    and not getattr(task, "cancelled", False)
                    and not getattr(task, "joined_unreadable", False) else ""),
        cancelled=bool(getattr(task, "cancelled", False)),
        audio_track=getattr(task, "audio_track", None),
        speaker_labels_failed=bool(getattr(task, "speaker_labels_failed", False)
                                   and not getattr(task, "has_speaker_labels", False)),
        speaker_labels_missing=bool(getattr(task, "speaker_labels_missing", False)),
        speaker_shortfall=getattr(task, "speaker_shortfall", None),
        **{**facts, **({"model": task.lan_model} if getattr(task, "lan_code", "") else _speed_fields(task))},
    )
    record()


# Parent loss. The app is the only writer of this worker's stdin pipe, so
# EOF there (or a broken stdout pipe) is the sign the app may be gone; it is
# confirmed by checking that the parent process really ended (a test feeding
# a finite stdin keeps its parent). Then the task in flight is cancelled so
# the transcriber saves its resume checkpoint and returns: a PAUSED task
# would otherwise wait forever for a resume nobody can send, and the worker
# would live on as an orphan holding the model. If the task does not return
# within PARENT_LOST_EXIT_GRACE_S the process exits anyway. All of it only
# while main() runs (_session_active): the stdin reader may reach EOF after
# a shutdown already ended main(). Marked under _state_lock so a task
# registered concurrently is cancelled too (see _register_task).
PARENT_LOST_EXIT_GRACE_S: float = 120.0
#: How long a closed pipe waits for the parent's process to be gone.
PARENT_GONE_CONFIRM_S: float = 5.0
_parent_lost = threading.Event()
_parent_lost_timer: "threading.Timer | None" = None
_session_active = False
_parent: "tuple[int, float] | None" = None
_heartbeat_stop: threading.Event | None = None


def _hard_exit(code: int) -> None:
    """End the process at once (tests replace this)."""
    os._exit(code)


def _exit_after_parent_lost() -> None:
    logger.error(
        "Worker still busy %.0fs after the app went away; exiting",
        PARENT_LOST_EXIT_GRACE_S,
    )
    _hard_exit(0)


def _on_pipe_closed(reason: str) -> None:
    """A pipe to the app closed: confirm off-thread that the app is gone."""
    def _confirm() -> None:
        if wait_parent_gone(_parent, PARENT_GONE_CONFIRM_S):
            _mark_parent_lost(reason)

    threading.Thread(target=_confirm, name="worker-parent-check", daemon=True).start()


_output_pipe_reported = False

#: ``errno`` values a write to a pipe whose reader has gone can fail with. POSIX
#: reports EPIPE (``BrokenPipeError``); Windows reports ``OSError(22, 'Invalid
#: argument')`` (EINVAL) for a pipe closed by the other end.
_PIPE_CLOSED_ERRNOS = (errno.EPIPE, errno.EINVAL)


def _stdout_is_process_fd1() -> bool:
    try:
        return sys.stdout.fileno() == 1
    except (OSError, ValueError, AttributeError):
        return False


def _is_output_pipe_closed(exc: OSError) -> bool:
    """True when *exc* means the app is no longer reading the worker's stdout.

    ``BrokenPipeError`` always counts. A plain ``OSError`` with EPIPE or EINVAL counts
    only while ``sys.stdout`` really is the process's fd 1 (the pipe to the app); the
    same errno from any other stream, or any other errno, is a real error.
    """
    if isinstance(exc, BrokenPipeError):
        return True
    return exc.errno in _PIPE_CLOSED_ERRNOS and _stdout_is_process_fd1()


def _output_pipe_still_works() -> bool:
    """Write one heartbeat line again: True when the app's pipe took it.

    A write error that is not repeated (a spurious EINVAL on a live pipe) must not
    point fd 1 at the null device, which would silently drop every later event,
    ``done`` included. The line also flushes whatever the failed write left buffered.
    """
    try:
        with _emit_lock:
            print(json.dumps({"event": "heartbeat", "ts": time.time()}), flush=True)
    except OSError:
        return False
    return True


def _note_output_pipe_closed(*, already_retried: bool = False) -> None:
    """First failed stdout write of a session: re-probe once; if the pipe is really
    dead, one line, then confirm the app is gone (which cancels the running task).
    Later events are dropped silently."""
    global _output_pipe_reported
    with _state_lock:
        if _output_pipe_reported:
            return
        _output_pipe_reported = True
    if not already_retried and _output_pipe_still_works():
        with _state_lock:
            _output_pipe_reported = False  # a later, real closure is reported again
        logger.info("A write to the app's pipe failed once and then worked; carrying on")
        return
    logger.warning("The app closed the worker's output pipe; dropping further events")
    _quiet_stdout_for_exit()
    _on_pipe_closed("its output pipe is closed")


def _quiet_stdout_for_exit() -> None:
    """Point fd 1 at the null device so the interpreter's final flush of the
    unsent buffer cannot raise again (Python's documented recipe for a broken
    stdout pipe). Only the real process stdout is touched, never a test's."""
    try:
        if sys.stdout.fileno() != 1:
            return
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, 1)
        finally:
            os.close(devnull)
    except (OSError, ValueError, AttributeError):
        logger.debug("Could not redirect stdout after the pipe closed", exc_info=True)


def _mark_parent_lost(reason: str) -> None:
    """Cancel the in-flight task and arm the exit backstop (idempotent)."""
    global _parent_lost_timer
    with _state_lock:
        if not _session_active or _parent_lost.is_set():
            return
        _parent_lost.set()
        task = _current_task
        if task is not None:
            task.cancelled = True
        timer = threading.Timer(PARENT_LOST_EXIT_GRACE_S, _exit_after_parent_lost)
        timer.daemon = True
        _parent_lost_timer = timer
        # Logged under the lock: main() cannot return (and a test cannot
        # tear its log capture down) halfway through this call.
        logger.warning(
            "The app went away (%s); %s", reason,
            "cancelling the running task" if task is not None else "exiting",
        )
    timer.start()


def _pipe_owner() -> tuple[int, float] | None:
    """Prefer the spawning app to a launcher that waits for this worker."""
    import math

    value = os.environ.get("WHISPER_WORKER_OWNER", "")
    if value:
        try:
            pid, started = value.split(":")
            identity = int(pid), float(started)
            if 0 < identity[0] <= 0xFFFFFFFF and math.isfinite(identity[1]) and identity[1] > 0:
                return identity
        except (ValueError, OverflowError):
            pass
    return parent_identity()


def _begin_session() -> None:
    """Arm parent-loss handling for one main() run."""
    global _session_active, _parent
    _end_session()
    identity = _pipe_owner()
    with _state_lock:
        _parent = identity
        _session_active = True


def _end_session() -> None:
    """Disarm the backstop and clear the flags (main() entry and exit)."""
    global _parent_lost_timer, _session_active, _output_pipe_reported
    global _background_failure, _background_failure_reported, _gpu_fallback_reported
    _gpu_fallback_reported = None
    with _state_lock:
        timer = _parent_lost_timer
        _parent_lost_timer = None
        _session_active = False
        _output_pipe_reported = False
        _parent_lost.clear()
        _background_failure = None
        _background_failure_reported = False
    if timer is not None:
        timer.cancel()
    if _heartbeat_stop is not None:
        _heartbeat_stop.set()


# How long an id-bearing control may wait for its transcribe command to be
# registered before the worker declares it unmatched. The parent's dispatch
# and control writes are two daemon threads racing for one stdin lock, so a
# control can validly arrive *milliseconds* before its transcribe; a few
# seconds absorbs even a temporarily blocked stdin writer, while a control
# that really has no task is acknowledged promptly instead of leaking.
CONTROL_PARK_TIMEOUT_S: float = 10.0

# Bound on the park table (see _parked_controls). Controls are user actions
# (one click each), so a legitimate burst is tiny; the cap exists so a
# misbehaving client cannot grow worker memory without bound.
_MAX_PARKED_CONTROLS = 64


class _ParkedControl:
    """An id-bearing control waiting for the transcribe it belongs to."""

    __slots__ = ("action", "task_id", "deadline", "timer")

    def __init__(
        self,
        action: str,
        task_id: str,
        deadline: float,
        timer: threading.Timer,
    ) -> None:
        self.action = action
        self.task_id = task_id
        self.deadline = deadline
        self.timer = timer


# Parked controls, keyed by task_id, guarded by _state_lock. _parked_order is
# the same entries in arrival order so a capacity overflow can evict the
# OLDEST one (a later pause/resume supersedes an earlier one; dropping the
# newest would leave the user's latest action unhonoured).
_parked_controls: dict[str, list[_ParkedControl]] = {}
_parked_order: deque[_ParkedControl] = deque()


def _normalise_task_id(value: Any) -> str:
    """Coerce an incoming task_id to the canonical string form.

    The parent sends a JSON string, but the protocol only promises "opaque
    token": an int/other scalar from some other client must compare equal on
    both the transcribe and the control side, so both sides go through here.
    """
    if value is None:
        return ""
    return str(value).strip()


def _stop_native_call(task: "TranscriptionTask") -> None:
    """End only the cancelled worker, after saving its accepted prefix."""
    from .transcriber import _cancel_lock

    with _cancel_lock:
        with _state_lock:
            if task is not _current_task or not task.cancelled:
                return
            save = task.cancel_save
        if save is None or not save():
            return  # normal cancellation, or a writer still owns the text
        if getattr(task.output_paths, "partial_unsaved", False) and not task._finished_copy:
            return
        if task.checkpoint_failures and not (task.output_paths or task._finished_copy):
            return
        if task.output_paths:
            emit("cancel_saved", task_id=task.task_id, file_path=task.file_path,
                 outputs=list(task.output_paths), recovery_only=True)
        _hard_exit(0)


def _apply_control_flag(task: "TranscriptionTask", action: str) -> bool:
    """Set the flag for *action* on *task*; return False for unknown actions."""
    if action == "cancel":
        if isinstance(task, TranscriptionTask) and not task.cancelled:
            timer = threading.Timer(1.0, _stop_native_call, args=(task,))
            timer.daemon = True
            timer.start()
        task.cancelled = True
    elif action == "pause":
        task.paused = True
    elif action == "resume":
        task.paused = False
    else:
        return False
    return True


def _apply_control(action: str, task: "TranscriptionTask | None" = None) -> bool:
    """Apply an ID-LESS control command to the in-flight task, if any.

    Legacy semantics (unchanged): no-op when no task is running (a stray
    cancel/pause between tasks is harmless — each transcribe builds a fresh
    task with the flags clear). Returns True when a flag was actually set.
    """
    with _state_lock:
        if task is None:
            task = _current_task
        if task is None:
            return False
        return _apply_control_flag(task, action)


def _park_control_locked(action: str, task_id: str) -> list[_ParkedControl]:
    """Park one control. Caller holds ``_state_lock``.

    Returns the entries evicted to stay under the capacity bound; the caller
    acknowledges those AFTER releasing the lock (never emit while holding
    ``_state_lock``).
    """
    evicted: list[_ParkedControl] = []
    while _parked_order and len(_parked_order) >= _MAX_PARKED_CONTROLS:
        oldest = _parked_order.popleft()
        entries = _parked_controls.get(oldest.task_id)
        if entries:
            try:
                entries.remove(oldest)
            except ValueError:  # pragma: no cover - defensive
                pass
            if not entries:
                _parked_controls.pop(oldest.task_id, None)
        oldest.timer.cancel()
        evicted.append(oldest)

    timeout = CONTROL_PARK_TIMEOUT_S
    timer = threading.Timer(timeout, _expire_parked_controls)
    timer.daemon = True
    entry = _ParkedControl(action, task_id, time.monotonic() + timeout, timer)
    _parked_controls.setdefault(task_id, []).append(entry)
    _parked_order.append(entry)
    timer.start()
    return evicted


def _route_control(action: str, task_id: Any = "") -> None:
    """Dispatch one control command, id-aware.

    ID-less  -> legacy ``_apply_control`` (silent no-op when no task).
    With id  -> apply now when the in-flight task carries that exact id;
               otherwise park it for the matching transcribe (or ack it as
               unmatched once the park timeout expires).

    The match-or-park decision and the parked-list insertion happen under the
    same lock that ``_register_task`` uses to publish a task, so a control can
    never fall between "just parked" and "task already registered".
    """
    tid = _normalise_task_id(task_id)
    if not tid:
        _apply_control(action)
        return

    evicted: list[_ParkedControl] = []
    immediate = False
    with _state_lock:
        task = _current_task
        if task is not None and _normalise_task_id(getattr(task, "task_id", "")) == tid:
            immediate = _apply_control_flag(task, action)
        else:
            evicted = _park_control_locked(action, tid)

    for entry in evicted:
        emit(
            "control_unmatched",
            action=entry.action,
            task_id=entry.task_id,
            reason="capacity",
        )
    if immediate:
        emit("control_applied", action=action, task_id=tid, delayed=False)


def _register_task(task: "TranscriptionTask") -> list[_ParkedControl]:
    """Publish *task* as the in-flight task and take over its parked controls.

    The parked controls (if any) have their flags applied HERE, under the same
    lock that publishes the task, so they take effect before ``transcribe()``
    runs and can never be reordered against a control that arrives just after
    registration. The caller emits the ``control_applied`` acks after the lock
    is released.
    """
    global _current_task
    tid = _normalise_task_id(getattr(task, "task_id", ""))
    with _state_lock:
        _current_task = task
        if _parent_lost.is_set() or _background_failure is not None:
            task.cancelled = True
        if not tid:
            return []
        parked = _parked_controls.pop(tid, [])
        for entry in parked:
            try:
                _parked_order.remove(entry)
            except ValueError:  # pragma: no cover - defensive
                pass
            entry.timer.cancel()
            _apply_control_flag(task, entry.action)
        return parked


def _expire_parked_controls() -> None:
    """Acknowledge parked controls whose matching transcribe never arrived.

    Also the callback for every park timer: expired entries are removed and
    each emits one ``control_unmatched``. Entries already applied at
    registration (or evicted) are simply absent and produce nothing.
    """
    now = time.monotonic()
    expired: list[_ParkedControl] = []
    with _state_lock:
        for tid in list(_parked_controls.keys()):
            entries = _parked_controls[tid]
            keep: list[_ParkedControl] = []
            for entry in entries:
                if entry.deadline <= now:
                    expired.append(entry)
                    try:
                        _parked_order.remove(entry)
                    except ValueError:  # pragma: no cover - defensive
                        pass
                else:
                    keep.append(entry)
            if keep:
                _parked_controls[tid] = keep
            else:
                _parked_controls.pop(tid, None)
    for entry in expired:
        emit(
            "control_unmatched",
            action=entry.action,
            task_id=entry.task_id,
            reason="timeout",
        )


def _clear_parked_controls() -> None:
    """Drop every parked control (worker shutdown / stdin EOF)."""
    with _state_lock:
        for entries in _parked_controls.values():
            for entry in entries:
                entry.timer.cancel()
        _parked_controls.clear()
        _parked_order.clear()


_TRANSITIONS = frozenset({"ready", "done", "scribe_length", "text_kept", "pdf_cues", "live_result",
                          "error", "startup_error", "live_error"})


def emit(event: str, **payload: Any) -> None:
    """Write a single JSON event line to stdout.

    json.dumps may raise on non-serialisable values (e.g. a passed-
    through exception object). Fall back to a stringified payload so
    the parent always sees *something* and the worker never silently
    swallows an event.
    """
    payload["event"] = event
    if _SESSION_TOKEN:
        payload["_token"] = _SESSION_TOKEN
    try:
        line = json.dumps(payload)
    except (TypeError, ValueError) as e:
        # Audit B4: log the actual encoding error before falling
        # back. Without this the parent sees ``_emit_warning`` but
        # the real TypeError ("Object of type Exception is not JSON
        # serializable", etc.) is lost — a bug magnet for future
        # maintainers.
        logger.exception(
            "Worker event payload not JSON-serialisable; coercing via repr. "
            "event=%s payload_types=%r",
            event,
            {k: type(v).__name__ for k, v in payload.items()},
        )
        safe = {k: repr(v) for k, v in payload.items()}
        safe["event"] = event
        safe["_emit_warning"] = (
            f"payload was not JSON-serialisable ({type(e).__name__}: {e}); "
            "coerced via repr()"
        )
        line = json.dumps(safe)
    # Keep the retry under the same lock. For a transition the failed
    # operation itself is the probe. A heartbeat cannot deliver a lost job.
    transition = event in _TRANSITIONS and _stdout_is_process_fd1()
    try:
        with _emit_lock:
            if transition:
                # Frame the whole record in one write, including the newline
                # separating it from any unterminated native diagnostic.
                line = "\n" + line + "\n"
                try:
                    sys.stdout.write(line)
                except OSError as error:
                    if not _is_output_pipe_closed(error):
                        raise
                    sys.stdout.write(line)
                try:
                    sys.stdout.flush()
                except OSError as error:
                    if not _is_output_pipe_closed(error):
                        raise
                    # The write was accepted. Do not enqueue it twice.
                    sys.stdout.flush()
            else:
                print(line, flush=True)
    except OSError as e:
        # The app closed its end of the pipe (it quit, or died). Nobody can
        # read this event, and raising would only turn every later log line
        # into a traceback while the task is being cancelled. Any other write
        # error is a real one and still propagates.
        if not _is_output_pipe_closed(e):
            raise
        _note_output_pipe_closed(already_retried=transition)


# What the last ``warning`` (gpu_fallback_cpu) event reported: (device, requested device, reason).
# None while the model is not on the CPU after a GPU request. Only the thread that runs the task
# (and main() before it) touches it; reset with the session in _end_session().
_gpu_fallback_reported: "tuple[str, str, str] | None" = None


def _gpu_queue_hint(effective: Any) -> dict[str, bool]:
    if effective.device == "cuda":
        from .hardware import single_cuda_worker
        from .transcriber import _current_backend_and_model, config

        backend, model = _current_backend_and_model()
        if backend == "faster_whisper" and single_cuda_worker(
            model, effective.compute_type, int(config.get("batch_size", 16))
        ):
            return {"single_gpu_worker": True}
    return {}


def _report_gpu_fallback(effective: Any = None) -> None:
    """Send the ``warning`` event once per GPU->CPU fallback (see the module docstring).

    Called right after ``ready`` and again while a task runs, because a CUDA decode failure moves
    the model to the CPU long after ``ready`` went out. The same fallback is not repeated; a GPU that
    came back and failed again, or a different reason, is a new fallback. Never raises: telling
    the caller must not cost the task.
    """
    global _gpu_fallback_reported
    try:
        effective = effective if effective is not None else get_effective_device()
        found = gpu_fallback_warning(effective)
        if found is None:
            restored = _gpu_fallback_reported is not None and effective.device == "cuda"
            _gpu_fallback_reported = None
            if restored:
                emit("gpu_restored", compute_type=effective.compute_type, **_gpu_queue_hint(effective))
            return
        key = (found["device"], found["requested_device"], found["reason"])
        if key == _gpu_fallback_reported:
            return
        _gpu_fallback_reported = key  # first: a write that keeps failing must not retry per progress tick
        emit("warning", **found)
    except Exception:  # noqa: BLE001 - a diagnostic must never fail the task
        logger.debug("Could not report the GPU fallback", exc_info=True)


# Chunk size for the bounded stdin reader. Small enough that an overlong,
# newline-less line is never accumulated past the cap by more than one chunk.
_READ_CHUNK_CHARS = 65536


def _record_length(text: str) -> int:
    """Payload length of a record, excluding its framing newline.

    The terminating newline is framing, not payload: a record of exactly
    *max_chars* data plus its newline is AT the cap, not past it. Without
    this, a command whose JSON was exactly the 1 MB cap (plus the newline
    that always terminates it) was wrongly rejected as oversized.
    """
    return len(text) - 1 if text.endswith("\n") else len(text)


def read_capped_lines(stream: Any, max_chars: int) -> Iterator[tuple[str, bool]]:
    """Yield ``(line, oversize)`` per newline-delimited record from *stream*.

    Unlike iterating the stream directly (which buffers a whole line into
    memory *before* any length check — defeating the OOM guard), this reads
    in bounded chunks and enforces *max_chars* WHILE reading. Once a record
    exceeds the cap, accumulation stops immediately; the rest of that record
    (up to the next newline) is drained and discarded in bounded chunks, then
    the truncated text is yielded ONCE with ``oversize=True`` so the caller
    can reject it without ever holding the full oversized payload in memory.
    The drained tail is never yielded separately — one oversized record must
    produce exactly one rejection, not a second empty one the caller would
    report again as its own dropped command.

    *line* keeps the trailing newline when present (matching file-iteration
    semantics) so existing ``.strip()`` handling is unchanged.

    The chunked path needs a ``read(n)`` method (the real ``sys.stdin``
    TextIOWrapper has one). Streams that expose only iteration (some test
    stubs / pipes) fall back to line iteration, where the cap is still
    enforced — best effort — after each line is read. This keeps the
    production OOM guard active without breaking the frozen control-channel
    behaviour that other callers rely on.
    """
    # Prefer ``readline`` for real pipes. ``TextIOWrapper.read(n)`` on a
    # Windows pipe can wait for far more than a short JSON command, which
    # left the worker's stdin reader parked forever. ``readline(size)`` still
    # bounds each read, but it returns promptly on the newline the protocol
    # already uses.
    readline_attr = getattr(stream, "readline", None)
    if callable(readline_attr):
        readline = cast("Callable[[int], str]", readline_attr)
        dropping = False  # inside the tail of an oversized record we discard
        while True:
            raw = readline(max_chars + 1)
            if not raw:
                # EOF. An oversized record was already reported when its
                # prefix crossed the cap, so nothing more is yielded here.
                return
            if dropping:
                # Draining an already-reported oversized record's tail until
                # its newline. This tail is not a record of its own, so it is
                # never yielded: reporting it again produced a duplicate
                # "exceeds max length" error for a single bad command.
                if "\n" in raw:
                    dropping = False
                continue
            if _record_length(raw) > max_chars:
                yield raw, True
                dropping = not raw.endswith("\n")
                continue
            yield raw, False
            del raw  # Release the previous utterance before blocking on readline.
        return

    read_attr = getattr(stream, "read", None)
    if not callable(read_attr):
        for raw in stream:
            yield raw, _record_length(raw) > max_chars
        return
    read = cast("Callable[[int], str]", read_attr)
    buf = ""
    dropping = False  # inside the tail of an oversized record we discard
    while True:
        chunk = read(_READ_CHUNK_CHARS)
        if not chunk:  # EOF
            if buf:
                # Unterminated trailing record still within the cap. An
                # oversized one was already reported, so nothing to add.
                yield buf, False
            return
        while chunk:
            nl = chunk.find("\n")
            if nl == -1:
                segment, rest = chunk, ""
            else:
                segment, rest = chunk[: nl + 1], chunk[nl + 1 :]
            if dropping:
                # Drain the remainder of an already-reported oversized record
                # without yielding it again (see the readline path).
                if nl != -1:
                    dropping = False
                chunk = rest
                continue
            buf += segment
            if _record_length(buf) > max_chars:
                # Cap exceeded. If this segment completed the record (had a
                # newline) the whole record is over the limit; flag it and
                # move on. Otherwise stop buffering and drain the unterminated
                # tail in bounded chunks so memory never grows past the cap.
                yield buf, True
                buf = ""
                dropping = nl == -1
            elif nl != -1:
                yield buf, False
                buf = ""
            chunk = rest


def _utf8_stdio() -> None:
    """Write stdout and stderr as UTF-8, whatever the locale says.

    Both parents (TranscriptionService and the Live tab's LiveTranscriber)
    decode the worker's pipe as UTF-8, but a Python child writing to a pipe
    on Windows defaults to the ANSI code page (cp1252): the log format's
    em dash arrived as byte 0x97 and showed up as U+FFFD in the log panel.
    The JSON protocol lines are ASCII, so UTF-8 changes nothing for them.
    """
    import codecs

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if codecs.lookup(stream.encoding or "ascii").name != "utf-8":
                reconfigure(encoding="utf-8", errors="backslashreplace")
        except Exception:  # noqa: BLE001 -- a test double; keep its encoding
            pass


#: faster-whisper's warning for an English-only model given another language.
_ENGLISH_ONLY_WARNING = "The current model is English-only"


class _OnceFilter(logging.Filter):
    """Let a record whose message starts with ``prefix`` through only once.

    faster-whisper logs its English-only warning on every ``transcribe``
    call; the Live tab transcribes a chunk every few seconds, so the same
    line filled the log panel every ~4 s. One worker process serves one
    live session, so once per process is once per session.
    """

    def __init__(self, prefix: str) -> None:
        super().__init__()
        self.prefix = prefix
        self.seen = False

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 -- a broken record is not ours to judge
            return True
        if not message.startswith(self.prefix):
            return True
        if self.seen:
            return False
        self.seen = True
        return True


def _job_error_message(exc: BaseException) -> str:
    """The error text sent to the app; an out-of-memory failure says so plainly."""
    try:
        text = str(exc) or type(exc).__name__
        if memory_failure(exc):
            return f"{OUT_OF_MEMORY_NOTE} ({type(exc).__name__}: {text})"
        return text
    except BaseException:  # even formatting an allocation failure can fail
        return OUT_OF_MEMORY_NOTE if isinstance(exc, MemoryError) else type(exc).__name__


def _try_emit_failure(event: str, payload: dict[str, Any]) -> bool:
    try:
        emit(event, **payload)
        return not _output_pipe_reported
    except BaseException:
        return False


def _emit_stderr_failure(event: str, fallback: dict[str, Any]) -> bool:
    try:
        if sys.stderr is None:
            return False
        record = {"event": event, **fallback}
        if _SESSION_TOKEN:
            record["_token"] = _SESSION_TOKEN
        with _emit_lock:
            # A failed stdout write can leave a partial line on the merged pipe.
            print("\n" + json.dumps(record), file=sys.stderr, flush=True)
        return True
    except BaseException:
        return False


class _ResumeRefused(RuntimeError):
    """Expected refusal to replace previous work with a fresh transcription."""


def _report_error(
    exc: BaseException, task: TranscriptionTask | None = None, *,
    file_path: str = "", task_id: str = "", event: str = "error",
    site: str | None = None, chunk_id: Any = None,
) -> None:
    """Best-effort normal report, then a small, closed report on stderr.

    Error formatting, optional diagnostics and stdout are all fallible. The
    fallback carries only registered class/site values, never exception text.
    A dead pipe or an exhausted allocator can still prevent both writes.
    """
    failure_site, family = "other", "other"
    try:
        from .failure_clue import exception_family
        family = exception_family(exc)
    except BaseException:
        pass
    try:
        from .failure_clue import SITE_FRAMES, site_from_traceback
        candidate = site or site_from_traceback(exc.__traceback__, getattr(task, "_failure_site", "other"))
        if candidate == "other" or candidate in SITE_FRAMES.values():
            failure_site = candidate
    except BaseException:
        pass
    try:
        file_path = file_path or getattr(task, "file_path", "")
        task_id = task_id or getattr(task, "task_id", "")
    except BaseException:
        pass
    checkpoint_id = ""
    try:
        candidate = getattr(task, "resume_checkpoint_id", "")
        if event == "error" and candidate:
            from ._checkpoint import has_resume_checkpoint

            if has_resume_checkpoint(file_path, candidate):
                checkpoint_id = candidate
    except BaseException:
        pass
    minimal: dict[str, Any] = {"failure_site": failure_site, "exception_family": family}
    try:
        from .failure_clue import worker_clue

        try:
            value = getattr(task, "_failure_device", None)
            if value is None:
                value = get_effective_device().device
        except BaseException:
            value = "unknown"
        clue: dict[str, Any] = worker_clue(exc, task, site=failure_site, device=value)
    except BaseException:
        clue = dict(minimal)
    if not isinstance(exc, _ResumeRefused):
        try:
            from .diagnostic import build

            clue["diag"] = build(exc)
        except BaseException:
            cls = type(exc).__name__ if type(exc) in (SystemExit, KeyboardInterrupt) else family
            clue["diag"] = {"cls": cls}
    try:
        payload: dict[str, Any] = {"message": _job_error_message(exc), **clue}
        if event == "live_error":
            payload["id"] = chunk_id
        if file_path:
            payload.update(file_path=file_path, task_id=task_id)
            payload["audio_track"] = getattr(task, "audio_track", None)
        if checkpoint_id:
            payload["resume_checkpoint_id"] = checkpoint_id
        written = getattr(task, "output_paths", None)
        if written:
            payload.update(_output_fields(written, getattr(task, "run_id", "")))
        # A changed source can leave a profile recovery copy without any
        # normal outputs. Keep the recovery location in the local message.
        from .backends.base import PartialResultError
        if isinstance(exc, PartialResultError) and exc.segments:
            payload["recovery_only"] = True
        elif event == "error" and not written and not getattr(exc, "recovery_path", None):
            # Keep the original detail and the observed code. A long run
            # alone does not distinguish bad media from memory pressure.
            hint = ""
            if failure_site == "worker.prepare" and clue.get("observed_code") == "probe_failed":
                hint = "Check that the recording plays. Try exporting a WAV copy and transcribing it."
            elif failure_site == "worker.decode" and type(exc) is ValueError:
                hint = "Check that the recording plays. Try a shorter section with Time range."
            elif failure_site == "worker.language" and isinstance(exc, OSError) and not is_memory_os_error(exc):
                hint = "Check that the recording and model drive are available, then retry."
            elif (failure_site == "worker.postprocess" and type(exc) is RuntimeError
                  and clue.get("observed_code") == "none" and not memory_failure(exc)):
                hint = "Use Resume if available, or retry the transcription."
            if hint:
                payload["message"] = f"{hint} {payload['message']}"
        if _try_emit_failure(event, payload):
            return
    except BaseException:
        pass
    try:
        cls = type(exc).__name__ if type(exc) in (SystemExit, KeyboardInterrupt) else family
        fallback = {"message": OUT_OF_MEMORY_NOTE if family == "MemoryError" else family,
                    **minimal}
        if not isinstance(exc, _ResumeRefused):
            fallback["diag"] = {"cls": cls}
        for key in ("observed_code", "last_stage"):
            if key in clue:
                fallback[key] = clue[key]
        # Keep correlation and saved outputs in the local protocol only.
        try:
            if file_path:
                fallback["file_path"] = file_path
            if task_id:
                fallback["task_id"] = task_id
            if checkpoint_id:
                fallback["resume_checkpoint_id"] = checkpoint_id
                fallback["audio_track"] = getattr(task, "audio_track", None)
            if event == "live_error":
                fallback["id"] = chunk_id
            written = getattr(task, "output_paths", None)
            if written:
                fallback.update(_output_fields(written, getattr(task, "run_id", "")))
        except BaseException:
            pass
        if _emit_stderr_failure(event, fallback):
            return
    except BaseException:
        pass
    try:
        code = clue.get("observed_code")
        if not code or code == "none":
            code = "worker_system_exit" if isinstance(exc, SystemExit) else "worker_python_error"
        record(clue.get("last_stage") or getattr(task, "_telemetry_stage", None),
               code=code, family=clue.get("exception_family", family),
               run_id=getattr(task, "run_id", None))
    except BaseException:
        pass


def _install_log_filters() -> None:
    target = logging.getLogger("faster_whisper")
    if not any(isinstance(f, _OnceFilter) for f in target.filters):
        target.addFilter(_OnceFilter(_ENGLISH_ONLY_WARNING))


def _report_cues(task: TranscriptionTask, first: int, items: list[tuple[float, float, str]]) -> None:
    emit("cues", task_id=task.task_id, run_id=task.run_id, first=first, items=items)


def _ask_scribe(task: TranscriptionTask, seconds: int) -> bool:
    task.scribe_answer = None
    emit("scribe_length", task_id=task.task_id, run_id=task.run_id, seconds=seconds)
    while task.scribe_answer is None and not task.cancelled:
        time.sleep(.1)
    return not task.cancelled and task.scribe_answer == seconds


def _scribe_reply(command: dict[str, Any]) -> None:
    with _state_lock:
        task = _current_task
        if (task and task.task_id and command.get("task_id") == task.task_id
                and command.get("run_id") == task.run_id and task.scribe_answer is None):
            seconds = command.get("seconds")
            task.scribe_answer = seconds if type(seconds) is int else 0


def _report_saved_channel(task: TranscriptionTask, saved: bool) -> None:
    emit("text_kept", channel_saved=saved, path="", run_id=task.run_id,
         file_path=task.file_path, task_id=task.task_id)


def _report_kept_text(task: TranscriptionTask, path: str) -> None:
    emit("text_kept", path=path, file_path=task.file_path, task_id=task.task_id)


def _report_low_memory(task: TranscriptionTask | None = None, audio_seconds: float = 0.0) -> None:
    """Compare the free memory with the worker's actual model before it loads, or with
    the length of ``task``'s audio once the model is in memory."""
    from .backends.availability import normalise_engine
    from .hardware import available_ram_mb, low_memory_warning
    from .transcriber import _current_backend_and_model, config, device

    backend, model = _current_backend_and_model()
    backend = normalise_engine(backend)
    if backend not in ("faster_whisper", "mlx_whisper"):
        return
    warning = low_memory_warning(
        model, available_mb=available_ram_mb(),
        device="cpu" if backend == "mlx_whisper" else device,
        backend=backend,
        translate=bool(config.get("translate_to_english")) if task is None else task.whisper_task == "translate",
        audio_seconds=audio_seconds, model_loaded=task is not None,
    )
    if warning is not None:
        emit("low_memory", model=warning.model, smaller=warning.suggested_model)


def _guard_smaller_model_retry(task: TranscriptionTask, command: dict[str, Any]) -> None:
    """Check the worker selection and preserve the previous run before decoding."""
    from ._checkpoint import quarantine_checkpoint, resume_checkpoint_id
    from .backends.availability import normalise_engine
    from .task import source_unchanged, task_repair_path
    from .transcriber import _current_backend_and_model

    backend, model = _current_backend_and_model()
    if (
        not task.retry_output_id or task.resume or task.resume_from_checkpoint
        or normalise_engine(backend) not in ("faster_whisper", "mlx_whisper")
        or command.get("retry_model") != [normalise_engine(backend), model]
    ):
        raise RuntimeError("The smaller model changed. Choose Retry with a smaller model again.")
    if not os.path.isfile(task.file_path):
        raise FileNotFoundError(task.file_path)
    # A stored repair and its source must still refer to the failed job.
    # Sampling either file can be slow, so recheck the pair before moving
    # the checkpoint. The decoder will check again before opening them.
    check_repair = None
    if task.repair_name:
        from pathlib import Path
        from .media_audio import recording_changed, repair_identity
        from .paths import audio_input_guard

        repair = task_repair_path(task)
        if not repair or not task.repair_identity:
            raise RuntimeError("The repaired audio changed. Repair the recording again.")
        check_repair = audio_input_guard(repair, require_stamp=True, repair=True)
        path = Path(repair)
        if recording_changed(path, task.repair_identity, repair_identity(path), task.repair_digest):
            raise RuntimeError("The repaired audio changed. Repair the recording again.")
    if (check_repair or not task.source_digest) and not source_unchanged(task, refresh=True):
        raise RuntimeError("The selected file changed. Choose it again.")
    if check_repair is not None:
        check_repair()
    if task.clip_start or task.clip_end:
        return  # A clipped run cannot own a whole-file checkpoint.
    quarantine_checkpoint(
        task.file_path, "Retry with a smaller model after memory failure",
        expected_resume_id=resume_checkpoint_id(command.get("retry_checkpoint_id")),
        require_match=True,
        expected_owner=command.get("retry_checkpoint_owner", ""),
    )


# Sixty seconds of base64 PCM plus room for the JSON envelope.
DICTATION_COMMAND_LIMIT = MAX_DICTATION_BYTES * 4 // 3 + 4096


def _dictate(command: dict[str, Any]) -> dict[str, Any]:
    from .transcriber import transcribe_chunk_to_text

    pcm = base64.b64decode(command["pcm"], validate=True)
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_DICTATION_BYTES:
        raise ValueError("Invalid dictation audio.")
    return transcribe_chunk_to_text(pcm, language=command.get("language") or None)


@profile_reader()
def main() -> int:
    previous_hook = threading.excepthook

    def thread_failed(args: Any) -> None:
        _note_background_failure(args.exc_value)

    threading.excepthook = thread_failed
    try:
        from .paths import prepend_worker_tools
        prepend_worker_tools()
        _utf8_stdio()
        _install_log_filters()
        # Third-party downloads obey the existing offline switch.
        from core import offline
        if os.environ.get(DICTATION_ENV) == "1":
            offline.set_offline(True)
        offline.install_network_guard()
        _begin_session()
        try:
            result = _main()
            return 1 if _report_background_failure() else result
        finally:
            _end_session()
    except BaseException as exc:
        if isinstance(exc, SystemExit) and exc.code in (None, 0):
            return 0
        _report_error(exc, _current_task)
        return 1
    finally:
        _set_current_task(None)
        threading.excepthook = previous_hook


def _worker_config() -> dict[str, Any]:
    """Refresh an import-time snapshot if a move won the race to the reader slot."""
    from . import transcriber

    saved = load_config(fetch_online=False)
    if (saved.get("storage_folder") or "") != (transcriber.config.get("storage_folder") or ""):
        transcriber.config = saved
    return saved


def _main() -> int:
    # fetch_online=False: the worker only needs log_level here; skip the
    # network round-trip so worker spawn is never blocked on the online
    # config fetch (the parent App passes the effective per-task config).
    # Use a per-process log file (worker-<pid>.log) rather than sharing
    # the GUI's app.log: a RotatingFileHandler shared across processes
    # cannot roll over on Windows (renaming a file another process holds
    # open raises PermissionError), silently defeating the 5 MB x 3 cap.
    try:
        setup_logging(
            _worker_config().get("log_level", "INFO"),
            filename=worker_log_filename(),
        )
    except Exception:  # noqa: BLE001
        # Logging is best-effort: the protocol lives on stdout, and an
        # unwritable / AV-locked log directory must not kill the worker
        # before it has emitted a single event (the parent can only show
        # "model load was cancelled" for a bare worker_exit). Logging
        # falls back to its last-resort stderr handler, which the parent
        # already tolerates as a non-JSON log line.
        pass
    # Make on-demand-installed optional packages (stable-ts → torch)
    # importable; alignment runs in THIS worker process.
    try:
        from .optional_deps import activate as _activate_extras
        _activate_extras()
    except Exception:  # noqa: BLE001
        pass
    if os.environ.get("WTS_LAN_WORKER") == "1":
        # Dedicated, model-free process. Even writer errors may contain local paths.
        logging.disable(logging.CRITICAL)
    logger.info("Worker starting (pid=%d)", os.getpid())

    def log_cb(message: str) -> None:
        emit("log", message=message)

    def progress_cb(percent: float) -> None:
        # A CUDA decode failure moves the model to the CPU after ``ready`` went out.
        _report_gpu_fallback()
        # Additive fields: the decode's smoothed speed (x real time) and
        # time left in seconds, present only once the meter has enough data.
        extra: dict[str, Any] = {}
        task = _current_task
        if task is not None:
            if task.lan_code and percent == -1:
                extra.update(lan_address=task.lan_address, lan_model=task.lan_model)
            task.progress = int(max(0, min(100, percent)))
            try:
                from .failure_clue import sanitise_clue
                fields = {"last_stage": task._telemetry_stage, "recovered": task._telemetry_recovery,
                          "run_id": task.run_id}
                closed = sanitise_clue(fields)
                extra.update({name: closed[name] for name in fields if name in closed})
            except Exception:  # noqa: BLE001 - progress must not depend on telemetry
                pass
            speed = getattr(task, "live_speed_x", None)
            eta = getattr(task, "live_eta_s", None)
            if speed is not None:
                extra["speed_x"] = round(float(speed), 3)
            if eta is not None:
                extra["eta_s"] = round(float(eta), 1)
            audio = getattr(task, "live_audio_s", None)
            if audio is not None:
                extra["audio_s"] = round(float(audio), 1)
            if getattr(task, "speed_live", True) is False:
                extra["speed_live"] = False
        emit("progress", percent=percent, **extra)

    # Audit D8: heartbeat thread. Without this the parent has no way
    # to distinguish "worker is mid-CPU-bound-transcribe" from
    # "worker silently wedged". We emit a tiny heartbeat every 5 s
    # so the parent can declare the worker dead if heartbeats stop.
    # Daemon thread — dies with the process; no shutdown signal
    # needed. Started BEFORE the model load: an alternative backend's
    # first load can silently download GBs (HF weights, ggml model,
    # even a pip install of transformers+torch) for far longer than
    # the parent's 120 s liveness timeout — the watchdog used to kill
    # the healthy worker mid-download and restart it in a loop.
    HEARTBEAT_INTERVAL_SECONDS = 5.0

    # Stoppable via .wait() rather than a bare time.sleep(): production
    # never needs this (the daemon thread just dies with the process), but
    # tests call main() many times in one interpreter, and an un-stoppable
    # thread would keep ticking for the rest of the whole pytest run,
    # printing stray "heartbeat" lines into whichever later test happens to
    # have capsys capturing stdout at the 5 s mark — a real, previously
    # unfixed source of CI flakiness.
    global _heartbeat_stop
    heartbeat_stop = _heartbeat_stop = threading.Event()

    def _heartbeat() -> None:
        pipe_reported = False
        while not heartbeat_stop.wait(HEARTBEAT_INTERVAL_SECONDS):
            try:
                context: dict[str, str] = {}
                try:
                    task = _current_task
                    if task is not None:
                        from .failure_clue import LEGACY_FIELDS, context_clue, sanitise_clue
                        context = {k: v for k, v in sanitise_clue(context_clue(task)).items() if k not in LEGACY_FIELDS}
                except Exception:  # noqa: BLE001 - liveness must survive collection failure
                    pass
                emit("heartbeat", ts=time.time(), **context)
            except OSError:
                # stdout is a pipe to the app; a broken pipe means the app
                # may be gone (see _on_pipe_closed). Keep beating: a
                # transient error must not silence a healthy worker.
                if not pipe_reported:
                    pipe_reported = True
                    _on_pipe_closed("its output pipe is closed")
            except Exception:
                logger.exception("heartbeat emit failed")

    threading.Thread(target=_heartbeat, name="worker-heartbeat",
                     daemon=True).start()

    live_slug = None
    try:
        # Live tab worker only: load the (usually smaller) live model the
        # tab picked instead of the main one -- see core/live_model.py.
        from . import transcriber as _transcriber
        from .live_model import prepare_worker_model

        lan_worker = os.environ.get("WTS_LAN_WORKER") == "1"
        if not lan_worker:
            task_settings.require_model_selection(os.environ.get(task_settings.SELECTION_ENV), _transcriber.config)
            live_slug = prepare_worker_model(_transcriber.config)
        if live_slug:
            logger.info("Live worker using model %s", live_slug)
    except Exception as error:
        _report_error(error, event="startup_error", site="worker.model")
        heartbeat_stop.set()
        return 1
    if _SESSION_TOKEN and not live_slug:
        try:
            _report_low_memory()
        except Exception:  # The advisory must never prevent model loading.
            logger.debug("Could not check available memory", exc_info=True)
    try:
        model_loaded = lan_worker or load_existing_model(log_cb)
    except BaseException as e:  # model libraries can raise SystemExit too
        if isinstance(e, SystemExit) and e.code in (None, 0):
            return 0
        # A raise here (e.g. a bad model-path type slipping past the
        # config coercion, or a status_cb/emit failure) must still be
        # reported through the frozen protocol. The parent can only
        # release its loading modal / surface the real reason on
        # startup_error; a bare crash arrives as worker_exit and reads
        # as "could not start" with no explanation.
        _report_error(e, event="startup_error", site="worker.model")
        heartbeat_stop.set()
        return 1
    if not model_loaded:
        detail = get_model_error() or "Existing model failed to load in worker"
        clue: dict[str, Any] = {"failure_site": "worker.model", "observed_code": "model_load_failed"}
        try:
            from core.failure_clue import sanitise_clue
            clue = sanitise_clue({**clue, **get_model_failure_clue()})
        except Exception:  # noqa: BLE001 - do not break the startup error event
            logger.debug("Startup failure clue unavailable", exc_info=True)
        if not _try_emit_failure("startup_error", {**clue, "message": detail}):
            if not _emit_stderr_failure(
                "startup_error", {**clue, "message": "The worker could not load the transcription model."},
            ):
                code = clue.get("observed_code")
                record(code=code if code not in (None, "none") else "model_load_failed",
                       family=clue.get("exception_family"))
        heartbeat_stop.set()
        return 1

    # R3: tell the parent which device the model actually loaded onto so the
    # UI can show a GPU/CPU badge and warn on a silent CUDA->CPU downgrade.
    # Strictly ADDITIVE to the frozen protocol — old parents ignore the extra
    # fields; new parents read them with .get() defaults. Guarded so a probe
    # failure never blocks the (essential) bare ``ready`` signal.
    try:
        eff = get_effective_device()
        fallback_reason = getattr(eff, "fallback_reason", "")
        emit(
            "ready",
            device=eff.device,
            compute_type=eff.compute_type,
            requested_device=eff.requested_device,
            downgraded=eff.downgraded,
            **_gpu_queue_hint(eff),
            **({"fallback_reason": fallback_reason} if fallback_reason else {}),
        )
        # The headless caller (no badge, no dialog) gets the downgrade as an explicit event.
        _report_gpu_fallback(eff)
    except Exception:  # noqa: BLE001
        logger.exception("Could not read effective device; emitting bare ready")
        emit("ready")

    # Only a dedicated dictation worker needs more than 1 MiB per line.
    dictation = os.environ.get(DICTATION_ENV) == "1"
    MAX_COMMAND_BYTES = DICTATION_COMMAND_LIMIT if dictation else 1 << 20

    # Transcribe/shutdown commands are handed to the main thread via this
    # queue; cancel/pause/resume are applied inline by the reader thread.
    cmd_queue: "queue.Queue[dict[str, Any] | None]" = queue.Queue()

    def _stdin_reader() -> None:
        """Read stdin concurrently with transcription.

        The main thread blocks inside transcribe(), so it cannot read
        its own control commands. This thread does: it applies
        cancel/pause/resume to the in-flight task immediately and queues
        everything else (transcribe/shutdown) for the main loop. A None
        sentinel on stdin-close tells the main loop to exit.
        """
        try:
            records = read_capped_lines(sys.stdin, MAX_COMMAND_BYTES)
            pending = None
            while record := pending or next(records, None):
                pending = None
                raw, oversize = record
                if oversize:
                    # The cap was enforced WHILE reading: ``raw`` here is the
                    # truncated prefix (<= cap + one chunk), not the full
                    # oversized payload, so the OOM guard holds.
                    emit(
                        "error",
                        message=(
                            f"command exceeds max length (> "
                            f"{MAX_COMMAND_BYTES} bytes); dropped"
                        ),
                    )
                    continue
                line = raw.strip()
                if not line:
                    continue
                try:
                    command = json.loads(line)
                except json.JSONDecodeError as e:
                    emit("error", message=f"Invalid worker command: {e}")
                    continue
                # A line can be valid JSON yet not an object (e.g. 5,
                # "foo", [1,2], null). The protocol is "one JSON object
                # per line"; calling .get on a non-dict raises
                # AttributeError, which would escape this loop, hit the
                # finally (cmd_queue.put(None)) and tear the whole worker
                # down on a single malformed line. Ignore it loudly.
                if not isinstance(command, dict):
                    emit("error", message="worker command must be a JSON object")
                    continue
                if command.get("action") == "transcribe" and "correction_chunks" in command:
                    try:
                        parts: list[str] = []
                        count = command.pop("correction_chunks")
                        if type(count) is not int or count < 1:
                            raise ValueError
                        for _ in range(count):
                            piece, too_long = next(records)
                            part = None if too_long else json.loads(piece)
                            if isinstance(part, dict):
                                pending = (piece, False)  # Preserve the next command.
                            if not isinstance(part, str):
                                raise ValueError
                            parts.append(part)
                        command["settings"]["corrections"] = "".join(parts)
                        parts.clear()
                    except (StopIteration, ValueError, TypeError, KeyError):
                        emit("error", task_id=command.get("task_id"), message="Invalid worker command: corrections")
                        continue
                if command.get("action") == "scribe_answer":
                    _scribe_reply(command)
                elif command.get("action") in ("cancel", "pause", "resume"):
                    # task_id is add-only/optional: an id-bearing control is
                    # matched (or parked) by id; an id-less one keeps the
                    # legacy apply-to-current semantics.
                    _route_control(
                        command["action"], command.get("task_id", "")
                    )
                else:
                    cmd_queue.put(command)
                if dictation:
                    del command, line, raw, record
        except BaseException as exc:
            _note_background_failure(exc)
        finally:
            try:
                _on_pipe_closed("its input pipe is closed")
                cmd_queue.put(None)
            except BaseException as exc:
                _note_background_failure(exc)

    threading.Thread(target=_stdin_reader, name="worker-stdin",
                     daemon=True).start()

    while True:
        if _report_background_failure():
            return 1
        try:
            command = cmd_queue.get(timeout=0.2)
        except queue.Empty:
            continue
        if command is None:  # stdin closed — parent gone
            heartbeat_stop.set()
            _clear_parked_controls()
            return 1 if _report_background_failure() else 0

        action = command.get("action")
        if action == "shutdown":
            heartbeat_stop.set()
            _clear_parked_controls()
            return 0

        # Live tab: transcribe one short chunk and hand the text straight
        # back, writing no files and taking no checkpoint. A new ACTION
        # rather than a flag on "transcribe" — the protocol is add-only,
        # and an older parent that never sends this is unaffected.
        if action == "transcribe_live":
            chunk_path = "" if dictation else str(command.get("file_path") or "")
            chunk_id = command.get("id")
            if not dictation and not chunk_path:
                emit("live_error", id=chunk_id, message="Missing chunk file")
                continue
            try:
                from .transcriber import transcribe_chunk_to_text

                if dictation:
                    result = _dictate(command)
                else:
                    result = transcribe_chunk_to_text(
                        chunk_path, language=command.get("language") or None
                    )
                emit(
                    "live_result",
                    id=chunk_id,
                    file_path=chunk_path,
                    text=result["text"],
                    segments=result["segments"],
                    language=result["language"],
                    language_probability=result["language_probability"],
                )
            except BaseException as e:  # keep a failed live chunk observable too
                if isinstance(e, SystemExit) and e.code in (None, 0):
                    return 0
                # One bad chunk must not end the session; the parent logs
                # it and keeps feeding the next one.
                if dictation:
                    # Native decoder exceptions may include audio or private text.
                    emit("live_error", id=chunk_id, message="Dictation failed.")
                else:
                    _report_error(e, file_path=chunk_path, event="live_error",
                                  site="worker.segments", chunk_id=chunk_id)
                if not isinstance(e, Exception):
                    return 1
            finally:
                command.pop("pcm", None)
            continue

        if action != "transcribe":
            emit("error", message=f"Unknown worker command: {action}")
            continue

        file_path = command.get("file_path")
        if not file_path:
            emit("error", message="Missing input file")
            continue
        task_id = _normalise_task_id(command.get("task_id"))

        record()
        task: TranscriptionTask | None = None
        try:
            task = TranscriptionTask(file_path)
            task.lan_code = command.get("lan_code", "")
            task.lan_model = command.get("lan_model", "")
            task.lan_host = command.get("lan_host", "")
            if bool(task.lan_code) != lan_worker or bool(task.lan_model) != lan_worker:
                raise ValueError("Wrong speech worker")
            task.scribe_consent = command.get("scribe_consent") is True
            if task.scribe_consent:
                task.scribe_reconfirm = partial(_ask_scribe, task)
            approved = command.get("scribe_seconds")
            task.scribe_seconds = approved if type(approved) is int else 0
            # A folder override is read later, after the desktop has already
            # admitted another model using this worker's startup batch size.
            from .hardware import full_size_large

            backend, model = _transcriber._current_backend_and_model()
            if (backend == "faster_whisper" and not _transcriber.config.get("parallel_workers")
                    and full_size_large(model)):
                task._gpu_batch_limit = int(_transcriber.config.get("batch_size", 16))
            task.task_id = task_id
            task.start_time = time.time()
            try:
                from .failure_clue import sanitise_clue
                run = sanitise_clue({"run_id": command.get("run_id")})
                if "run_id" in run:
                    task.run_id = run["run_id"]
            except Exception:  # noqa: BLE001 - telemetry must not prevent transcription
                logger.debug("Could not restore run id", exc_info=True)
            task.implicit_language = bool(command.get("implicit_language"))
            forced_lang = command.get("language")
            if forced_lang:
                task.language = forced_lang
            # Mixed-language audio: two language codes (older parents omit it).
            pair = command.get("languages")
            if isinstance(pair, list) and len(pair) == 2 and all(isinstance(c, str) for c in pair):
                task.languages = (pair[0], pair[1])
            # Resume-from-cancellation: when the parent flagged the
            # task as a resume, attempt the partial-checkpoint path
            # first. If it returns False (stale checkpoint, changed
            # model/config, ffmpeg slice failed, etc.) we fall back to
            # a full re-transcribe so the user always gets an output
            # rather than an error.
            task.resume = bool(command.get("resume", False))
            from ._checkpoint import resume_checkpoint_id

            selected_checkpoint = command.get("resume_from_checkpoint")
            task.resume_from_checkpoint = resume_checkpoint_id(selected_checkpoint)
            if selected_checkpoint and not task.resume_from_checkpoint:
                raise ValueError("The selected checkpoint is invalid. Choose Re-run to start again.")
            offer = command.get("resume_offer_token")
            if offer is not None:
                if not isinstance(offer, str) or len(offer) not in (32, 64) or not task.resume:
                    raise ValueError("The recovery selection is invalid.")
                task.resume_offer_token = offer
            task.audio_track = audio_ordinal(command.get("audio_track"))
            task.separate_channels = command.get("separate_channels") is True
            if task.separate_channels:
                if task.resume_from_checkpoint or task.resume_offer_token:
                    raise _ResumeRefused(RESUME_REFUSED)
                task.resume = False  # Separate sides have their own recovery files.
            repair_name = command.get("repair_name")
            if isinstance(repair_name, str) and repair_name:
                task.repair_name = repair_name
            # Time-slice (Transcribe-tab time range): transcribe only this
            # span via clip_timestamps. None = whole file.
            task.clip_start = command.get("clip_start")
            task.clip_end = command.get("clip_end")
            # Whisper task (transcribe / translate-to-English), per task.
            task.whisper_task = normalise_task(command.get("whisper_task"))
            # Per-task output formats (worker's config snapshot is stale).
            task.output_formats = command.get("output_formats")
            task.preserve_existing_run = command.get("preserve_existing_run") is True
            task.retry_output_id = valid_retry_output_id(command.get("retry_output_id"))
            # Per-task options the user may have changed since this worker
            # started (speaker labels, VAD, ...). Applied for this task only
            # by transcriber._runtime_overrides_scope; None = older parent.
            task.task_settings = task_settings.from_command(command.get("settings"))
            task.kept_text_cb = partial(_report_kept_text, task)
            if task.separate_channels:
                task.channel_saved_cb = partial(_report_saved_channel, task)
            task.cue_cb = partial(_report_cues, task)
            if _SESSION_TOKEN:
                task.audio_length_cb = partial(_report_low_memory, task)
            # A clipped run must NOT resume: the checkpoint is keyed to the
            # whole file with no clip marker, so resuming would transcribe
            # past clip_end. Clips are short — re-transcribe the slice fresh.
            if task.clip_start or task.clip_end:
                task.resume = False
            # Publish the task so the reader thread can cancel/pause it, and
            # take over any id-matched controls that were parked while this
            # transcribe was still in flight on the pipe (the race where the
            # control line overtakes the transcribe line) or still queued.
            # _register_task applies their flags under the same lock that
            # publishes the task, before transcribe() below can run.
            parked = _register_task(task)
            for entry in parked:
                emit(
                    "control_applied",
                    action=entry.action,
                    task_id=entry.task_id,
                    delayed=True,
                )
            emit("started", file_path=file_path, task_id=task_id)

            def language_cb(lang: str, prob: float) -> None:
                emit("language_detected", language=lang, probability=prob, file_path=file_path)

            try:
                task.joined_unreadable = joined_past_reach(file_path)
                if task.joined_unreadable:
                    log_cb("WARN: this file is several recordings joined end to end, and not all "
                           "of it can be read. Transcribe the recordings one by one.")
                # No idle sleep mid-job: see core/keep_awake.py.
                with keep_awake():
                    if not lan_worker:
                        task_settings.require_model_selection(command.get("model_selection"), _transcriber.config)
                    if "source_identity" in command or "repair_identity" in command:
                        from .task import restore_input_identities, source_unchanged

                        restore_input_identities(task, command, strict=True)
                        marks = command.get("live_marks")
                        if isinstance(marks, list):
                            task.live_marks = [t for t in marks if type(t) in (int, float) and 0 <= t < float("inf")]
                        # The retry guard owns the final stamp check for an
                        # unsampled input and must receive the original stamp.
                        pending_retry = "retry_model" in command and not task.source_digest
                        if not source_unchanged(task, refresh=not pending_retry):
                            raise RuntimeError("The selected file changed. Choose it again.")
                    if lan_worker:
                        if task.resume or "retry_model" in command:
                            raise ValueError("Choose a whole file and one language.")
                        transcribe(task, progress_cb, log_cb, language_cb=language_cb)
                    elif "retry_model" in command:
                        if not task.cancelled:
                            _guard_smaller_model_retry(task, command)
                        if not task.cancelled:
                            transcribe(task, progress_cb, log_cb, language_cb=language_cb)
                    elif not task.resume or not resume_transcription(
                        task, progress_cb, log_cb, language_cb=language_cb,
                    ):
                        if task.resume_from_checkpoint or task.resume_offer_token:
                            raise _ResumeRefused(RESUME_REFUSED)
                        transcribe(task, progress_cb, log_cb, language_cb=language_cb)
            except Exception:
                # The first CPU retry can fail before even one progress tick.
                _report_gpu_fallback()
                raise
            finally:
                # Clear the in-flight slot BEFORE the done event goes out.
                # The parent only learns this task ended when it sees
                # "done", so it cannot dispatch the next task until after
                # this point — a cancel/pause/resume meant for that next
                # task can no longer arrive while this finished task is
                # still the current one and get swallowed by it.
                _set_current_task(None)
            # A task not stopped by the failure has finished: deliver it; the loop then reports the failure.
            if task.cancelled and _report_background_failure(task, file_path=file_path, task_id=task_id):
                return 1
            _emit_done(task, file_path, task_id, pdf_handoff=command.get("pdf_handoff") is True)
        except BaseException as e:
            if _report_background_failure(task, file_path=file_path, task_id=task_id):
                return 1
            if isinstance(e, SystemExit) and e.code in (None, 0):
                return 0
            if isinstance(e, OSError) and _parent_lost.is_set():
                # The result could not be sent: the app is gone. The
                # cancelled task has saved its checkpoint; just exit.
                _clear_parked_controls()
                return 0
            # Output writers do not abort on Cancel. A storage failure must
            # still reach the parent even if Cancel arrived during the save.
            if (isinstance(e, Exception) and task is not None and getattr(task, "cancelled", False)
                    and getattr(task, "_failure_site", "") != "worker.output"):
                # A step that raised because the user cancelled (an ffmpeg or
                # a backend stopped mid-run) is a cancel, not a failure: end
                # it with the normal cooperative-cancel ``done`` so the parent
                # records "cancelled" (files already written stay listed).
                logger.info("Cancelled task ended with %s: %s", type(e).__name__, _job_error_message(e))
                try:
                    _emit_done(task, file_path, task_id)
                    continue
                except OSError as delivery_error:
                    _report_error(delivery_error, task, file_path=file_path, task_id=task_id)
                    return 1
                except Exception:  # noqa: BLE001 - fall back to the error report below
                    logger.exception("Could not send the done event of a cancelled task")
            # Files already written stay reported (add-only field): a failure
            # after the outputs exist (a late post-processing step) must not
            # make the parent discard a finished transcript.
            _set_current_task(None)
            _report_error(e, task, file_path=file_path, task_id=task_id)
            if not isinstance(e, Exception):
                return 1
        finally:
            _set_current_task(None)


if __name__ == "__main__":
    raise SystemExit(main())

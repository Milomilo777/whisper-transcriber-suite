"""Shared helpers for shaping user-facing error strings + retries.

Two helpers, both additive — adopt at call sites as you touch them
(audit B7 + B9). The point is uniform error reporting:

  * ``fmt_err(action, exc)`` — produces
    ``"<action> failed: <ExceptionType>: <message>"``
    Use whenever you propagate an exception into a user-visible
    string (log, messagebox, status bar). The exception class name
    is the support-engineer's first clue; the message is the
    user's.

  * ``with_retries(fn, attempts, backoff)`` — runs ``fn`` until it
    succeeds or runs out of attempts. Logs each retry. Returns
    whatever ``fn`` returns; re-raises the last exception on
    exhaustion.
"""
from __future__ import annotations

import errno
import logging
import time
from typing import Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

OUT_OF_MEMORY_NOTE = (
    "Not enough memory to transcribe this file. Close other programs, pick a "
    "smaller model, or transcribe a shorter part (Time range)."
)

OPEN_KEPT_TEXT = "Open saved JSON with File > Convert transcript."

# Some loaders return only the exception text. Match whole messages, never file names.
START_MEMORY_MESSAGES = ("bad allocation", "std::bad_alloc", "can't start new thread")


def is_memory_os_error(exc: BaseException) -> bool:
    """Windows reports an exhausted paging file separately from ENOMEM."""
    return isinstance(exc, OSError) and (exc.errno == errno.ENOMEM or getattr(exc, "winerror", None) == 1455)


def memory_failure(exc: BaseException) -> bool:
    """Recognise native allocation failures and explicitly wrapped errors."""
    current = exc
    for _ in range(16):
        if isinstance(current, MemoryError) or is_memory_os_error(current):
            return True
        try:
            from .failure_clue import is_ort_bad_alloc

            if is_ort_bad_alloc(current):
                return True
        except Exception:  # noqa: BLE001 - a failed import must not hide the checks below
            pass
        if isinstance(current, RuntimeError):
            text = str(current).lower()
            if text in START_MEMORY_MESSAGES or text in {"out of memory",
                        "mkl_malloc: failed to allocate memory",
                        "could not create a memory object"} or text.startswith((
                "cuda failed with error out of memory", "cuda out of memory",
                "defaultcpuallocator: can't allocate memory",
            )):
                return True
        if current.__cause__ is None:
            return False
        current = current.__cause__
    return False


def load_error_text(exc: BaseException, otherwise: str) -> str:
    """The memory sentence for a model that did not fit, so no download of a good model is offered."""
    return OUT_OF_MEMORY_NOTE if memory_failure(exc) else otherwise


def kept_text_note(path: str) -> str:
    return f"{OPEN_KEPT_TEXT} Recovery data: {path}"


class PublicationChanged(RuntimeError):
    """The original recording and folder must still match before export."""

    def __init__(self, *, unverified: bool, change: str | None = None) -> None:
        self.unverified = unverified
        self.change = change  # classify_source_change(): a closed value for the usage statistics
        super().__init__("Could not verify the recording or its folder." if unverified
                         else "The recording or its folder changed.")


def classify_source_change(
    expected: tuple[int, ...], media: tuple[int, ...] | OSError, folder: tuple[int, ...] | OSError,
) -> str | None:
    """What happened to a recording since its publication stamp: missing, content, folder, unreadable; None = nothing.

    ``expected`` is the stamp (device, inode, size and mtime of the file, then device and inode of its folder);
    empty means the start of the run could not read it. ``media`` / ``folder`` are the same values now, or the
    error of reading them. The folder decides first: another disk at the same path also lacks the file.
    """
    if isinstance(folder, (FileNotFoundError, NotADirectoryError)):
        return "folder"
    if isinstance(folder, OSError) or not expected:
        return "unreadable"
    if expected[4:] != folder:
        return "folder"
    if isinstance(media, FileNotFoundError):
        return "missing"
    if isinstance(media, OSError):
        return "unreadable"
    return "content" if expected[:4] != media else None


def fmt_err(action: str, exc: BaseException | object) -> str:
    """Format an exception into a user-friendly string.

    Examples
    --------
    >>> fmt_err("Model download", FileNotFoundError("model.bin missing"))
    'Model download failed: FileNotFoundError: model.bin missing'

    Used in two contexts:
      * UI log lines (``app.log(fmt_err("Diarisation", e))``)
      * Stored error fields (``task.error = fmt_err("Transcription", e)``)

    Defensive about non-Exception inputs because legacy call sites
    sometimes pass already-stringified error messages through and we
    don't want a fresh exception inside the error-formatting helper.
    """
    if not isinstance(exc, BaseException):
        return f"{action} failed: {exc}"
    name = type(exc).__name__
    message = str(exc) or "(no message)"
    return f"{action} failed: {name}: {message}"


def with_retries(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    backoff_seconds: float = 1.0,
    backoff_multiplier: float = 2.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    label: str = "",
) -> T:
    """Run ``fn`` until it succeeds or runs out of ``attempts``.

    Each failure is logged at WARNING with the attempt number; the
    final failure re-raises so the caller can decide what to do.
    Exponential backoff between attempts.

    Parameters
    ----------
    fn:
        Zero-arg callable. Use ``functools.partial`` or a lambda
        to bind arguments.
    attempts:
        Total tries including the first (so ``attempts=1`` means
        no retries).
    backoff_seconds:
        Sleep before the second attempt; multiplied by
        ``backoff_multiplier`` after each subsequent failure.
    retry_on:
        Tuple of exception types to retry on. Other types abort
        immediately. Defaults to broad ``Exception`` because the
        helper itself doesn't know what's worth retrying.
    label:
        Free-form name used in the retry log line. Defaults to the
        callable's ``__name__``.
    """
    pretty = label or getattr(fn, "__name__", "operation")
    if attempts < 1:
        raise ValueError(f"attempts must be ≥ 1, got {attempts}")
    delay = max(0.0, float(backoff_seconds))
    last_exc: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except retry_on as e:
            last_exc = e
            if attempt >= attempts:
                logger.warning(
                    "%s exhausted retries after %d attempts: %s: %s",
                    pretty, attempts, type(e).__name__, e,
                )
                raise
            logger.warning(
                "%s attempt %d/%d failed (%s: %s); retrying in %.1fs",
                pretty, attempt, attempts, type(e).__name__, e, delay,
            )
            if delay > 0:
                time.sleep(delay)
            delay *= max(1.0, float(backoff_multiplier))
    # unreachable — kept for type checkers
    assert last_exc is not None  # noqa: S101
    raise last_exc

"""Prevent idle sleep during capture, transcription and downloads.

A long CPU transcription on a laptop used to be suspended by the system's
idle-sleep timer (CPU work does not count as activity on Windows). On
Windows the parent's liveness clock (``time.monotonic``) keeps counting
through sleep, so the first check after waking saw minutes of silence and
replaced the "hung" worker: the job ended as an error.

:func:`keep_awake` asks the system not to idle-sleep while the block runs.
Windows: ``SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`` on
the calling thread, reset afterwards. macOS: ``caffeinate -i -w <pid>`` for
the duration (``-w`` also ends it if this process dies). Linux: hold an
idle inhibitor for the lifetime of a pipe from this process. The display may
still turn off, and the user can still put the computer to sleep or close
the lid. Elsewhere, or when the request fails, nothing changes and the run
goes on.
"""
from __future__ import annotations

import logging
import os
import select
import subprocess
import sys
import threading
from contextlib import ExitStack, contextmanager, suppress
from functools import lru_cache
from typing import Any, Generator

logger = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
CAFFEINATE = "/usr/bin/caffeinate"
INHIBIT = "/usr/bin/systemd-inhibit"
_local = threading.local()


def _windows_set(flags: int) -> bool:
    import ctypes

    kernel32 = getattr(ctypes, "windll").kernel32
    kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
    kernel32.SetThreadExecutionState.restype = ctypes.c_uint32
    # Returns the previous state (ES_CONTINUOUS at least), or 0 on failure.
    return bool(kernel32.SetThreadExecutionState(ctypes.c_uint32(flags)))


@contextmanager
def keep_awake(platform: str | None = None) -> Generator[bool, None, None]:
    """Share nested requests on one thread. Other jobs own independent requests."""
    if hasattr(_local, "active"):
        yield _local.active
        return
    # Workers can outlive the settings dialog. Read only the local switch
    # on each new job, without fetching, migrating or saving configuration.
    try:
        from .config import idle_sleep_prevention_enabled, read_local_config_for_switches

        settings = read_local_config_for_switches()
        enabled = settings is not None and idle_sleep_prevention_enabled(settings)
    except Exception:
        logger.debug("Could not read the idle sleep setting", exc_info=True)
        enabled = False
    with ExitStack() as stack:
        _local.platform = platform or sys.platform
        _local.stack = stack
        _local.paused = False
        _local.active = False
        try:
            _local.active = enabled and stack.enter_context(_request(_local.platform))
            yield _local.active
        finally:
            del _local.active
            del _local.paused
            del _local.stack
            del _local.platform


def set_job_paused(paused: bool) -> None:
    """Release on the worker's actual pause, reacquire when decoding resumes."""
    if not hasattr(_local, "active") or paused == _local.paused:
        return
    if paused:
        if not _local.active:  # disabled or unavailable
            return
        _local.stack.close()
        _local.active = False
    else:
        _local.active = _local.stack.enter_context(_request(_local.platform))
    _local.paused = paused


@lru_cache(maxsize=1)
def _linux_options() -> tuple[str, ...]:
    # systemd 257 added the interactive agent and its opt-out together.
    # Check capabilities before requesting a lock. Never retry a refusal
    # without the opt-out on a system that might prompt for a password.
    try:
        usage = subprocess.run(
            [INHIBIT, "--help"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=0.5, check=True,
        ).stdout
        if b"--what=" in usage and b"--mode=" in usage and b"--no-ask-password" not in usage:
            return ()
    except (OSError, subprocess.SubprocessError):
        pass
    return ("--no-ask-password",)


@contextmanager
def _request(platform: str) -> Generator[bool, None, None]:
    active = False
    proc: Any = None
    try:
        if platform == "win32":
            active = _windows_set(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        elif platform == "darwin" and os.path.exists(CAFFEINATE):
            proc = subprocess.Popen(
                [CAFFEINATE, "-i", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            active = True
        elif platform == "linux" and os.path.exists(INHIBIT):
            # Only block logind's idle action. The default also inhibits
            # explicit sleep and shutdown. EOF releases the lock even if
            # our process crashes. An echo confirms logind granted it.
            proc = subprocess.Popen(
                [INHIBIT, "--what=idle", *_linux_options(), "/bin/cat"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.stdin is not None and proc.stdout is not None:
                proc.stdin.write(b"x")
                proc.stdin.flush()
                ready, _, _ = select.select([proc.stdout], [], [], 0.5)
                active = bool(ready) and proc.stdout.read(1) == b"x"
    except Exception as e:  # noqa: BLE001 - sleep prevention is best effort
        logger.info("Could not keep the computer awake (%s: %s)", type(e).__name__, e)
    except BaseException:
        # Ctrl+C during the handshake occurs before the yield's finally.
        if proc is not None:
            _stop_helper(proc, platform)
        raise
    if not active:
        logger.debug("keep_awake: not active on %s", platform)
        if proc is not None:
            # A denied or stalled request must not leave a child waiting
            # for the end of a potentially hours-long job.
            _stop_helper(proc, platform)
            proc = None
    try:
        yield active
    finally:
        if platform == "win32" and active:
            # A zero result means the request may still be set. The job
            # thread can outlive this job, so retry once on this thread.
            for _ in range(2):
                try:
                    if _windows_set(ES_CONTINUOUS):
                        break
                except Exception:
                    logger.debug("Windows sleep reset failed", exc_info=True)
            else:
                logger.warning("Could not reset the sleep request on this worker thread")
        if proc is not None:
            _stop_helper(proc, platform)


def _stop_helper(proc: subprocess.Popen[bytes], platform: str) -> None:
    try:
        if platform == "linux":
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    with suppress(OSError):
                        pipe.close()
        else:
            proc.terminate()
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=0.5)
    except Exception as e:
        logger.info("Sleep helper did not stop cleanly (%s: %s)", type(e).__name__, e)

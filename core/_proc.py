"""Cross-platform process lifetime and process-tree termination.

``Popen.terminate()`` / ``Popen.kill()`` only signal the immediate child.
On Windows ``TerminateProcess`` does NOT cascade to descendants, so a
worker's ffmpeg / ffprobe / demucs grandchildren (or yt-dlp's ffmpeg merge
child) are orphaned when the parent is killed — they keep running, hold the
source/output file handle open, burn CPU/RAM, and on CUDA can leave a stale
GPU allocation. The termination helpers kill the WHOLE tree:

  * Windows — ``taskkill /T`` (optionally ``/F``) walks the PID tree.
  * POSIX   — ``os.killpg`` the process group (the caller must spawn the
              process with ``start_new_session=True`` so it leads its own
              group); falls back to signalling just the parent.

Every function is best-effort and never raises.
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
from typing import Any

logger = logging.getLogger(__name__)

# Reserved for a forced stop through the worker's own process handle.
WORKER_STOP_EXIT_CODE = 0x57545301


def python_command() -> list[str]:
    """This interpreter, started the way this process was.

    The installed and portable apps start with ``-E``, so that ``PYTHONHOME`` or
    ``PYTHONPATH`` of another program cannot break them; their child processes
    need the same switch. A source run keeps the variables of its developer.
    """
    if sys.flags.ignore_environment and not getattr(sys, "frozen", False):
        # Installed shortcuts use -B to keep untracked caches out of the
        # program folder. This also applies to workers and restarts.
        if getattr(sys.flags, "dont_write_bytecode", False):
            return [sys.executable, "-B", "-E"]
        return [sys.executable, "-E"]
    return [sys.executable]


def new_session_kwargs() -> dict[str, Any]:
    """Popen kwargs that isolate the child so its tree can be killed later.

    Windows: ``CREATE_NO_WINDOW`` (suppress console flash) — the tree is
    reached via ``taskkill /T`` on the PID, no extra flags needed.
    POSIX: ``start_new_session=True`` so the child leads a new process
    group that ``os.killpg`` can target.
    """
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}


def _wait_for_exit(process: Any, timeout: float) -> bool:
    """Poll ``process`` until it exits or ``timeout`` elapses. Never raises.

    Returns True once the process has exited, False on timeout. Used by the
    POSIX graceful path to decide whether a SIGTERM took effect before
    escalating to SIGKILL.
    """
    import time as _time

    deadline = _time.monotonic() + max(0.0, timeout)
    while True:
        try:
            if process.poll() is not None:
                return True
        except Exception:  # noqa: BLE001
            # Can't tell — treat as not-yet-exited so we still escalate.
            return False
        if _time.monotonic() >= deadline:
            return False
        _time.sleep(0.05)


def _wait_for_group_exit(pgid: int, timeout: float) -> bool:
    """Poll until no process is left in group ``pgid`` or ``timeout`` elapses.

    True once the group is empty (or cannot be probed: a member of another
    user cannot be signalled by us either), False on timeout. Never raises.
    """
    import time as _time

    killpg: Any = getattr(os, "killpg")  # POSIX only; this runs on POSIX
    deadline = _time.monotonic() + max(0.0, timeout)
    while True:
        try:
            killpg(pgid, 0)  # signal 0 only tests that the group exists
        except OSError:
            return True
        if _time.monotonic() >= deadline:
            return False
        _time.sleep(0.05)


def kill_process_tree(
    process: Any, *, force: bool = False, timeout: float = 5.0
) -> bool:
    """Terminate ``process`` and all its descendants. Never raises.

    ``force=False`` requests a graceful tree terminate (taskkill without
    ``/F`` / ``SIGTERM``); ``force=True`` is the hard kill (``/F`` /
    ``SIGKILL``). Return True when a terminate or kill request succeeds. Safe
    to call on a ``None`` or already-exited process.

    On POSIX the child must have been spawned with
    ``new_session_kwargs()`` (``start_new_session=True``) so it leads its
    own process group. If the PID instead resolves into THIS process's
    group, the group is deliberately not signalled — only the parent is —
    so a caller that skipped the spawn helper can never make the app kill
    itself (see the guard below).
    """
    if process is None:
        return False
    pid = getattr(process, "pid", None)
    try:
        if pid is None or process.poll() is not None:
            return False
    except Exception:  # noqa: BLE001
        return False

    if os.name == "nt":
        # A graceful taskkill (no /F) posts WM_CLOSE to top-level windows.
        # yt-dlp.exe and its ffmpeg merge child are WINDOWLESS console
        # processes, so they ignore WM_CLOSE; taskkill then returns a
        # non-zero exit code ("This process can only be terminated forcefully
        # (with /F option)") and the tree keeps running. subprocess.run is
        # not check=True, so that failure was previously swallowed and the
        # Cancel/Pause/close paths orphaned yt-dlp/ffmpeg (holding the
        # .part/output handle). When the graceful pass reports failure, fall
        # through to a forced /F tree-kill so the tree actually dies.
        args = ["taskkill", "/PID", str(pid), "/T"]
        if force:
            args.append("/F")
        try:
            result = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=timeout,
            )
            rc = getattr(result, "returncode", 0)
            if not isinstance(rc, int) or rc == 0:
                return True
            if not force:
                # Graceful taskkill could not terminate the tree — escalate to /F.
                logger.debug(
                    "graceful taskkill for pid %s returned %s; escalating to /F",
                    pid, rc,
                )
                result = subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=timeout,
                )
                rc = getattr(result, "returncode", 0)
                if not isinstance(rc, int) or rc == 0:
                    return True
            # The forced kill reported failure too: fall through to the
            # parent-only signal below instead of treating it as done.
            logger.debug(
                "forced taskkill for pid %s returned %s; signalling parent",
                pid, rc,
            )
        except Exception:  # noqa: BLE001
            logger.debug("taskkill tree failed for pid %s; signalling parent",
                         pid, exc_info=True)
    else:
        sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
        sig = sigkill if force else signal.SIGTERM
        try:
            pgid = os.getpgid(pid)
            own_pgid = os.getpgid(0)
        except Exception:  # noqa: BLE001
            logger.debug("could not resolve process group for pid %s",
                         pid, exc_info=True)
        else:
            if pgid == own_pgid:
                # Safety net: every real call site spawns its child with
                # new_session_kwargs() so the tree leads its OWN group. If a
                # future call site forgets that (or the OS recycled the pid
                # onto a process in our group between poll() and here),
                # killpg would signal THIS process's group and take the app
                # down along with the tree. Refuse and fall through to the
                # parent-only signal.
                logger.debug(
                    "pid %s resolves to this process's own group (%s); "
                    "refusing to killpg our own group",
                    pid, own_pgid,
                )
            else:
                signalled = False
                try:
                    os.killpg(pgid, sig)
                    signalled = True
                    if force or sigkill == signal.SIGTERM:
                        # Hard kill already sent, or this platform has no
                        # distinct SIGKILL — nothing left to escalate to.
                        return True
                    # Graceful pass sent SIGTERM. A wedged child (stuck
                    # ffmpeg / demucs) can ignore it and survive, holding
                    # the source/output handle open. Mirror the Windows
                    # graceful->/F escalation: give the group up to
                    # ``timeout`` to exit, then SIGKILL the group. The
                    # parent exiting is not enough: its children may have
                    # outlived it, so the whole group must be gone.
                    import time as _time

                    started = _time.monotonic()
                    if _wait_for_exit(process, timeout) and _wait_for_group_exit(
                        pgid, timeout - (_time.monotonic() - started)
                    ):
                        return True
                    logger.debug(
                        "graceful SIGTERM for pid %s did not exit within "
                        "%.1fs; escalating to SIGKILL",
                        pid, timeout,
                    )
                    os.killpg(pgid, sigkill)
                    return True
                except Exception:  # noqa: BLE001
                    logger.debug("killpg failed for pid %s; signalling parent",
                                 pid, exc_info=True)
                    if signalled and _wait_for_exit(process, 0):
                        return True

    # Last resort: signal just the parent (better than nothing).
    try:
        if process.poll() is not None:
            return False
        process.kill() if force else process.terminate()
    except Exception:  # noqa: BLE001
        return False
    return True


def _kill_descendants(process: Any) -> int:
    """Kill every descendant of ``process`` (deepest first) with psutil.
    Returns how many were signalled; 0 when there are none or psutil cannot
    list them. Never raises."""
    try:
        import psutil  # type: ignore[import-not-found] # noqa: PLC0415

        children = psutil.Process(process.pid).children(recursive=True)
    except Exception:  # noqa: BLE001 -- psutil missing or the parent already gone
        logger.debug("could not list the child processes of %s", getattr(process, "pid", None),
                     exc_info=True)
        return 0
    killed = 0
    for child in reversed(children):
        try:
            child.kill()
            killed += 1
        except Exception:  # noqa: BLE001 -- already gone
            pass
    return killed


def stop_transcription_tree(process: Any, *, force: bool = False) -> bool:
    """Stop a worker tree with a distinguishable root exit on Windows."""
    if os.name != "nt":
        return kill_process_tree(process, force=force)
    try:
        from _winapi import TerminateProcess
        import psutil

        if process.poll() is not None:
            return False
        children = psutil.Process(process.pid).children(recursive=True)
        # A PID-based tree command can succeed even when the root crashed
        # independently. Signal the owned handle with a dedicated exit code.
        TerminateProcess(int(process._handle), WORKER_STOP_EXIT_CODE)
    except Exception:
        return kill_process_tree(process, force=force)
    for child in reversed(children):
        try:
            child.kill()
        except psutil.Error:
            logger.debug("Could not stop worker descendant %s", child.pid, exc_info=True)
    return True


def kill_download_tree(
    process: Any, *, children_first: bool | None = None, timeout: float = 3.0
) -> None:
    """Stop a yt-dlp download and everything it started. Never raises.

    The frozen ``yt-dlp.exe`` is a bootloader that runs the real yt-dlp as a
    child and deletes its ``%TEMP%\\_MEI*`` unpack folder when that child
    exits. ``taskkill /T /F`` ends the bootloader first, so the folder
    (about 24 MB) stayed behind on every cancel, pause and app exit.
    ``children_first`` (default: on Windows) ends the descendants first, gives
    the bootloader up to ``timeout`` seconds to leave by itself and only then
    falls back to the forced tree kill (the order of ``yt_dlp_update._end_tree``).
    """
    if process is None:
        return
    if children_first is None:
        children_first = os.name == "nt"
    if not children_first:
        kill_process_tree(process, force=False)
        return
    try:
        if process.poll() is not None:
            return
    except Exception:  # noqa: BLE001
        return
    if _kill_descendants(process) and _wait_for_exit(process, timeout):
        return
    kill_process_tree(process, force=True)


def parent_identity() -> "tuple[int, float] | None":
    """(pid, start time) of the process that started this one, or None.

    Taken at start-up while the parent surely lives; :func:`parent_alive`
    compares against it so a recycled PID is not mistaken for the parent.
    """
    try:
        import psutil  # type: ignore[import-not-found] # noqa: PLC0415

        ppid = os.getppid()
        return ppid, float(psutil.Process(ppid).create_time())
    except Exception:  # noqa: BLE001
        logger.debug("could not read the parent process", exc_info=True)
        return None


def parent_alive(identity: "tuple[int, float] | None") -> bool:
    """False only when the parent is known to be gone (its PID is free or
    now belongs to a newer process). Unknown -> True, never a guess."""
    if identity is None:
        return True
    try:
        import psutil  # type: ignore[import-not-found] # noqa: PLC0415
    except Exception:  # noqa: BLE001
        logger.debug("psutil unavailable; cannot check the parent", exc_info=True)
        return True
    try:
        return float(psutil.Process(identity[0]).create_time()) == identity[1]
    except psutil.NoSuchProcess:  # ZombieProcess too: an unreaped dead parent
        return False
    except Exception:  # noqa: BLE001
        logger.debug("could not check the parent process", exc_info=True)
        return True


def wait_parent_gone(
    identity: "tuple[int, float] | None", timeout: float, interval: float = 0.2
) -> bool:
    """Poll until the parent is gone (True) or ``timeout`` passes (False).

    A closed pipe can be seen a moment before the dying parent's process
    object is gone, so a caller that just saw EOF waits a little here.
    """
    import time as _time

    deadline = _time.monotonic() + max(0.0, timeout)
    while parent_alive(identity):
        if _time.monotonic() >= deadline:
            return False
        _time.sleep(interval)
    return True


def pid_may_be_alive(pid: int) -> bool:
    """False only after a successful local read-only probe finds no such PID.

    Cleanup callers must retain another worker's files when psutil is missing,
    access is denied, or process lookup fails. Reused PIDs conservatively count
    as alive; a delayed cleanup is preferable to interrupting another job.
    """
    if pid <= 0:
        return True  # An invalid/unknown owner is not proof of an abandoned file.
    try:
        import psutil  # type: ignore[import-not-found] # noqa: PLC0415
        return psutil.pid_exists(pid) is not False
    except Exception:  # noqa: BLE001 - uncertainty must never authorize deletion
        return True

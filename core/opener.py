"""Start the macOS ``open`` / Linux ``xdg-open`` command and read how it ended.

Shared by the window (``app.widgets.platform``) and the log folder (``core.logging_setup``).
``xdg-open`` runs the handler in the foreground on some desktops, so it is never waited for
without a limit, and never on the window's thread.
"""
from __future__ import annotations

import errno
import os
import subprocess


class NoDefaultAppError(OSError):
    """The system has no app set to open this kind of file."""


# macOS `open` and xdg-open return as soon as the app has been asked to start.
# One that is still running after this long is a handler that waits for the app
# to quit, so the file was handed over.
_OPENER_WAIT_S = 5.0


def start_opener(cmd: list[str]) -> "subprocess.Popen[bytes]":
    """Start the opener; raises ``OSError`` when it is not installed."""
    return subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def finish_opener(proc: "subprocess.Popen[bytes]", cmd: list[str], path: str) -> None:
    """Wait up to ``_OPENER_WAIT_S`` for a started opener and report a failure.

    Raises ``FileNotFoundError`` / ``PermissionError`` for those causes,
    :class:`NoDefaultAppError` when macOS ``open`` fails for a file that exists,
    and a plain ``OSError`` naming the exit code for any other ``xdg-open`` failure
    (its codes 3 and 4 do not mean "no app").
    """
    try:
        code = proc.wait(timeout=_OPENER_WAIT_S)
    except subprocess.TimeoutExpired:
        return
    if code == 0:
        return
    if not os.path.exists(path):
        raise FileNotFoundError(errno.ENOENT, "No such file", path)
    if cmd[0] == "xdg-open":
        if code == 5:  # xdg-open: no permission
            raise PermissionError(errno.EACCES, "Permission denied", path)
        if code == 3:  # xdg-open: a required tool is missing
            raise OSError(f"xdg-open needs a tool that is not installed (exit code {code}).")
        raise OSError(f"xdg-open could not open the file (exit code {code}).")
    raise NoDefaultAppError(
        f"No app is set to open this kind of file ({cmd[0]} exited with code {code})."
    )


def run_opener(cmd: list[str], path: str) -> None:
    """Start the opener and check how it ended. Blocks: never call it on the Tk thread."""
    finish_opener(start_opener(cmd), cmd, path)

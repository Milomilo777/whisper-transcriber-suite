"""Last-resort reporting for errors nothing else catches in the GUI process.

The installed app runs under pythonw, where ``sys.stderr`` is ``None``: Python's default
``sys.excepthook`` prints the traceback there, so a crash while the main window is being
built (an exception out of ``App.__init__``) left no trace and no message at all. The hook
installed here writes the traceback to the app log and shows the user a short message
that says where the details are. Errors inside Tk callbacks are handled separately by
``App.report_callback_exception``.
"""
from __future__ import annotations

import logging
import sys
from types import TracebackType
from typing import Callable

from app.i18n import _

logger = logging.getLogger(__name__)

_TITLE = "Whisper Transcriber Suite"  # the product name: not translated


def _ensure_log_file() -> None:
    """The crash can come before ``App.__init__`` set up logging: open the log now."""
    try:
        from core import logging_setup
        if logging_setup.active_log_file() is None:
            logging_setup.setup_logging()
    except Exception:  # noqa: BLE001 - reporting the original error matters more
        pass


def _log_folder() -> str | None:
    """An empty string means no log. None means its folder is unknown."""
    try:
        from core.logging_setup import LOG_FILENAME, active_log_file
        path = active_log_file()
        if path is None or path.name != LOG_FILENAME:
            return ""
    except Exception:  # noqa: BLE001 - cannot confirm a log exists
        return ""
    try:
        return str(path.parent)
    except Exception:  # noqa: BLE001
        return None


def crash_message(exc_type: type[BaseException], exc: BaseException) -> str:
    """The message the user sees (the log keeps the English traceback).

    The translation layer is a pure lookup that falls back to English, so it is
    safe even when the crash came before the interface language was chosen.
    """
    error = f"{exc_type.__name__}: {exc}"
    folder = _log_folder()
    if folder == "":
        return error
    if folder is None:
        return _("The app stopped because of an unexpected error:\n\n{error}\n\n"
                 "The details are in app.log in the app's log folder.", error=error)
    return _("The app stopped because of an unexpected error:\n\n{error}\n\n"
             "The details are in app.log in {folder}.", error=error, folder=folder)


def show_error_box(message: str) -> None:
    """A message box on a fresh, hidden Tk root (the app's own may be half-built)."""
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    try:
        root.withdraw()
        messagebox.showerror(_TITLE, message, parent=root)
    finally:
        root.destroy()


def install_excepthook(notify: Callable[[str], None] | None = None) -> None:
    """Route uncaught main-thread exceptions to the app log and tell the user.

    ``notify`` shows the message (a Tk message box by default). The previous hook still
    runs afterwards, so a console run keeps printing the traceback.
    """
    previous = sys.excepthook
    show = notify or show_error_box

    def _hook(
        exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
    ) -> None:
        if not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            _ensure_log_file()
            logger.critical("The app stopped because of an unhandled error",
                            exc_info=(exc_type, exc, tb))
            try:
                show(crash_message(exc_type, exc))
            except Exception:  # noqa: BLE001 - e.g. no display; the log has it
                logger.debug("Could not show the crash message", exc_info=True)
        previous(exc_type, exc, tb)

    sys.excepthook = _hook

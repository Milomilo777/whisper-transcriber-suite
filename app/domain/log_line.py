"""What a log message says to the person using the app. Tk-free.

``App.log(message)`` writes every message to the details pane and the log file. The one-line status
bar under the tabs (``app.widgets.status_bar``) shows only what a person needs, in plain words, so
the call site says which it is:

* ``app.log(for_person(text))``: worth telling ("Saved notes.srt"); ``detail=`` keeps a longer or
  more technical wording for the log.
* ``app.log(for_person(text, problem=True))``: something could not be done. It stays on screen
  until the person closes it.
* ``app.log(for_details(text))``: for the details only, although it reads like an error, because a
  dialog or a line beside the button already said it.
* an engine message (``App.model_status``): told when the engine marked it with "WARN:"
  (``app.domain.status_line.problem_line``).
* a plain ``str``: for the details only, unless it reads like an error. Then it is shown as a
  problem as it is, so a call site nobody classified cannot hide a failure.

``LogLine`` is a ``str`` holding the log wording: queues, ``post_to_main`` and stand-ins that take
a string need no change.
"""
from __future__ import annotations

import os
import re
from typing import Literal

from app.i18n import _, display, plain

Kind = Literal["info", "problem", "detail"]

# Every failure message reads "Could not ...", "... failed" or "... error" (checked against the
# real call sites). Whole words, not a bare substring: messages carry the user's own file names,
# and "my_failsafe_video.mp4" or "errorlog_notes.srt" must not look like a failure.
_ERROR_PATTERN = re.compile(r"could not|\bfailed\b|\berror\b", re.IGNORECASE)


#: What the engine writes before each line of a job (``core.transcriber._with_task_prefix``). The
#: name may hold brackets of its own: "talk [dQw4w9WgXcQ].mp4".
ENGINE_PREFIX = r"^\[(?:task=\d+ )?file=(?P<name>(?:[^\[\]]|\[[^\[\]]*\])*|[^\]]*)\]\s*"
# "2026-12-22 23:16:42,063 WARNING core.transcriber ...": a line of Python's logging, relayed
# from the worker process.
_LOGGER_LINE = re.compile("(?:" + ENGINE_PREFIX + r")?\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} [A-Z]+ ")


class LogLine(str):
    """A log message (the string itself) with what the person is told, if anything."""

    person: str
    kind: Kind
    #: The file a problem is about ("" = none): a later success of the same file takes the row away.
    path: str
    #: The text for the details pane: the string itself, or ``person`` with its display marks.
    shown: str

    def __new__(cls, text: str, *, person: str = "", kind: Kind = "detail", shown: str = "",
                path: str = "") -> "LogLine":
        line = super().__new__(cls, text)
        line.person = person
        line.kind = kind
        line.shown = shown or text
        line.path = path
        return line


def for_person(text: str, *, detail: str = "", problem: bool = False, path: str = "") -> LogLine:
    """A message for the status bar; the log gets ``detail``, or the same text. ``path``: the whole
    path of the file a problem is about, when a later success of that file makes it history."""
    return LogLine(detail or plain(text), person=text, kind="problem" if problem else "info",
                   shown=detail or text, path=path)


def for_details(text: str) -> LogLine:
    """A message for the details only, whatever words it uses."""
    return LogLine(text)


def about_file(path: str, text: str) -> str:
    """"talk.mp3: The audio could not be decoded." for a message that must name its file."""
    name = os.path.basename(path)
    return text if not name or name in plain(text) else display(name + ": " + text)


def font_warning() -> str:
    return _("Some characters may appear as boxes. Install a font for this language and try again.")


def settings_not_saved(error: object, detail: str = "") -> LogLine:
    """A choice that is used now but could not be written to the settings file."""
    return for_person(display(_("Settings not saved") + f": {error}"),
                      detail=detail or f"Could not save preference: {error}", problem=True)


def reads_like_error(message: str) -> bool:
    """Whether a message with no classification reads like a failure."""
    return _ERROR_PATTERN.search(message) is not None


def is_logger_line(message: object) -> bool:
    """Whether ``message`` is a line of Python's logging: it goes to the log file only."""
    return isinstance(message, str) and _LOGGER_LINE.match(message) is not None


def to_person(message: str) -> tuple[str, Kind] | None:
    """What the status bar shows for ``message``, or None to leave it as it is."""
    if isinstance(message, LogLine):
        return (message.person, message.kind) if message.person else None
    return (message, "problem") if reads_like_error(message) else None


__all__ = ["ENGINE_PREFIX", "Kind", "LogLine", "about_file", "for_details", "for_person", "is_logger_line", "reads_like_error",
           "settings_not_saved", "to_person"]

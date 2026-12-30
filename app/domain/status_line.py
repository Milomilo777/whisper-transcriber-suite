"""The status bar's short line for an engine log message.

The worker sends every engine message as one ``log`` event; the log panel keeps them all, word for
word. The status bar is read by people who are not looking at the log, so it gets a short, plain
line instead (click-through test 2026-10-21: it showed "[file=audio.flac] Loop guard: kept 6
identical lines ... avg_logprob=-0.44, compression_ratio=2.28" and full temporary-file paths, cut
off at the window edge). Tk-free.
"""
from __future__ import annotations

import os
import re

from app.domain.log_line import ENGINE_PREFIX, font_warning
from app.i18n import N_, _, current_language, display, display_part, ngettext, one_row, plain, rtl_marks, translate

#: Longest status line; the bar shares its row with the device label.
MAX_CHARS = 110
#: Persian and Arabic letters take two bytes, and a row has room for 200 (``i18n.one_row``).
_MAX_CHARS_RTL = 95


def _room() -> int:
    return _MAX_CHARS_RTL if rtl_marks() else MAX_CHARS


_RESUMED = N_("Resumed with the original settings. Choose Re-run to change them.")
_FILE_PREFIX = re.compile(ENGINE_PREFIX)
#: How the engine marks a line a person needs (``core``: ``log("WARN: ...")``); "Note:" is for the
#: log only. The engine says which it is: its other lines hold the words of the recording and the
#: names of the user's files, and those must not be searched for "error" or "failed".
_WARNING = re.compile(r"^WARN:\s*")
_SEGMENT = re.compile(r"^\[\s*(?P<pct>\d{1,3})%\]\s+[\d:.]+\s+-->\s+[\d:.]+\s+\|\s*(?P<text>.*)$")
_PROCESSING = re.compile(r"^Processing(?: \([^)]*\))?:\s*(?P<path>.+)$")
_DONE = re.compile(r"^Done in (?P<elapsed>[\d.]+)s$")
#: Engine diagnostics for the log only: they keep the previous status line.
_LOG_ONLY = (
    re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} [A-Z]+ "),  # a line of Python's logging
    re.compile(r"^Task cancelled$"),  # App.cancel already said it, with the file and how far it got
    re.compile(r"^CUDA (?:ran out of memory|decode failed); retrying\b"),
    re.compile(r"^Loop guard\b"),
    re.compile(r"\b(avg_logprob|compression_ratio|no_speech_prob)="),
    re.compile(r"^Resume: transcribing tail slice\b"),
    re.compile(r"^model_path_resolved\b"),
    re.compile(r"^GPU (?:temperature (?:limit inactive|cooled):|at .+: reducing GPU load to )"),
)


def _clip(text: str) -> str:
    # Cut the plain text and finish it again: cutting a displayed right-to-left line would drop
    # its beginning (Linux) or its closing marks, and the marks are no characters of the line.
    cut = " ".join(plain(text).split())
    if len(cut) > _room():
        cut = cut[: _room() - 1].rstrip() + "…"
    return one_row(display_part(cut, text))


def problem_line(message: str) -> str | None:
    """What an engine message marked as a warning says to the person, in full; None for any other."""
    message = " ".join((message or "").split())
    prefix = _FILE_PREFIX.match(message)
    text = message[prefix.end():] if prefix else message
    marked = _WARNING.match(text)
    if marked is None or marked.end() == len(text):
        return None
    text = text[marked.end()].upper() + text[marked.end() + 1:]
    if text.startswith("The disk is full. partial checkpoints disabled for this run after "):
        text = _("The disk is full. Progress cannot be saved.")
    if saved := re.fullmatch(r"The disk is full\. (.+?) — Recovered exports saved in (.+) \((\d{1,4})\)", text):
        text = _("The disk is full.") + f" {saved[1]} — " + ngettext(
            "Saved {n} output file in {folder}", "Saved {n} output files in {folder}",
            int(saved[3]), folder=saved[2],
        )
    if text == "Using CPU after graphics failed.":
        text = _("Using CPU after graphics failed.")
    if text == "Some PDF characters could not be drawn.":
        text = font_warning()
    if skipped := re.fullmatch(r"([\d:]+-[\d:]+) may be missing speech \(.+\); check it by ear", text):
        text = _("{times} may be missing words.", times=skipped[1])
    return display(prefix.group("name") + ": " + text) if prefix else text


def status_line(message: str) -> str | None:
    """The status bar text for ``message``, or None to keep the current one (a diagnostic)."""
    message = (message or "").strip()
    if not message:
        return None
    problem = problem_line(message)
    if problem is not None:
        return _clip(problem)
    name = ""
    match = _FILE_PREFIX.match(message)
    if match:
        name = match.group("name")
        message = message[match.end():]
    if any(p.search(message) for p in _LOG_ONLY):
        return None
    segment = _SEGMENT.match(message)
    if segment:
        text = segment.group("text").strip()
        head = _("{name}: {percent}% done", name=name, percent=segment.group("pct")) if name else \
            _("{percent}% done", percent=segment.group("pct"))
        # The words in quotes: a bare fragment ("1% done — Mum告诉我的") read as the app switching
        # language (round-2 screenshot critics, 2026-10-21). A template, so a translation picks
        # its own quote marks.
        if not text:
            return _clip(head)
        # Clip the words, not the line, so the closing quote stays.
        room = _room() - len(plain(_("{progress} — “{words}”", progress=head, words="")))
        if room < 8:  # a long file name leaves no room for words worth reading
            return _clip(head)
        words = " ".join(text.split())
        if len(words) > room:
            words = words[: max(1, room - 1)].rstrip() + "…"
        return _clip(_("{progress} — “{words}”", progress=head, words=words))
    processing = _PROCESSING.match(message)
    if processing:
        return _clip(_("Transcribing {name}…", name=os.path.basename(processing.group("path").strip())))
    if message in ("Loading existing Whisper model...", "Loading existing Whisper model (per-file backend)..."):
        message = _("Loading Whisper model…")
    elif message == "Resumed with the settings it started with; use Re-run to apply new settings":
        if current_language() != "en":
            translated = translate(_RESUMED)
            message = _("Resume") if plain(translated) == _RESUMED else translated
    elif current_language() != "en" and (chapters := re.fullmatch(
            r"Detected (\d+) chapter\(s\) in the transcript\.", message)):
        message = _("Chapters") + ": " + chapters[1]
    done = _DONE.match(message)
    if done:
        message = _("Done in {elapsed}s.", elapsed=done.group("elapsed"))
    return _clip(display(name + ": " + message) if name else message)

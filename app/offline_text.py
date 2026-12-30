"""What a person reads when Work offline refused something.

``core.offline`` words its refusals in English for the log, the command line and the server. The
interface shows one translated sentence instead, and keeps it apart from other errors by its type.
"""
from __future__ import annotations

import re

from app.i18n import N_, _, pgettext, translate
from core import offline


class RefusalText(str):
    """The translated sentence; ``english`` is the refusal's own text, for the log."""

    english: str


def refusal_text(english: str = "") -> RefusalText:
    # The two names are the menu's own, so the sentence matches what the menu shows.
    text = RefusalText(_("This needs the internet. Turn off {file} > {switch} first.",
                         file=pgettext("menu", "File"), switch=_("Work offline")))
    text.english = english or str(text)
    return text


# The worker and CLI keep English diagnostics. Only translate exact known reasons.
_TINY_ERRORS = (
    N_("Kirinki is in use. Wait for the other job to finish."),
    N_("Kirinki files are missing or damaged. Download them in Advanced settings."),
    N_("Kirinki needs Deno. Install Deno from the Download tab."),
    N_("Select a language Kirinki supports, or switch to another engine."),
    N_("Kirinki stopped. Check Deno and CPU SIMD support or use another engine."),
    N_("Kirinki returned invalid cue times. Try another engine."),
    N_("TinyASR is in use. Wait for the other job to finish."),
    N_("TinyASR files for this language are missing or damaged. Download them in Advanced settings."),
    N_("TinyASR needs Deno. Install Deno from the Download tab."),
    N_("Select a language TinyASR supports, or switch to another engine."),
    N_("TinyASR stopped. Check Deno and CPU SIMD support or use another engine."),
    N_("TinyASR returned invalid word times. Try another engine."),
)
_SCRIBE_ERRORS = (
    N_("Scribe is unavailable in this edition."),
    N_("For Scribe, select 0.1 seconds to 4 hours of audio."),
    N_("The recording is unavailable."),
    N_("Choose automatic language detection for Scribe."),
    N_("Enter your ElevenLabs API key in Advanced settings."),
    N_("ElevenLabs rejected the API key. Check Advanced settings."),
    N_("ElevenLabs reached a usage limit. Check your account."),
    N_("Scribe timed out. Check usage before retrying."),
    N_("Scribe connection failed. Check usage before retrying."),
    N_("Scribe returned no speech. Check the recording."),
    N_("Scribe returned incomplete or invalid data. Check usage before retrying."),
    N_("The audio is longer than approved. Check the recording."),
    N_("Not started: this engine uploads the audio."),
)


def shown_error(error: BaseException | str) -> str:
    """The text of ``error`` for the screen: :class:`RefusalText` for a Work offline refusal."""
    text = str(error)
    reason = text.removeprefix("tinyasr load failed: ").removeprefix("kirinki load failed: ")
    reason = reason.removeprefix("scribe load failed: ")
    if reason in _TINY_ERRORS + _SCRIBE_ERRORS:
        return translate(reason)
    if match := re.fullmatch(r"Scribe failed \(HTTP (\d+)\)\. Check your account\.", reason):
        return _("Scribe failed (HTTP {code}). Check your account.", code=match[1])
    if match := re.fullmatch(r"Invalid Scribe reply\. Check the recovered text at (.+)\.", reason, re.S):
        return _("Invalid Scribe reply. Check the recovered text at {path}.", path=match[1])
    if reason.replace("Kirinki", "TinyASR") == "TinyASR stopped responding. Check the recording and try again.":
        return _("Stopped because the transcription stopped responding; try the file again")
    if reason.replace("Kirinki", "TinyASR") == "TinyASR stopped before finishing. Try another engine.":
        return _("The transcription stopped before it finished; try the file again.")
    if reason == "Could not decode the audio. Check the file and selected track.":
        return _("The audio could not be decoded.")
    refused = offline.is_refusal(error) if isinstance(error, BaseException) else offline.names_refusal(error)
    return refusal_text(text) if refused else text


def english_error(text: str) -> str:
    """``text`` as :func:`shown_error` got it, for a line in the log."""
    return text.english if isinstance(text, RefusalText) else text

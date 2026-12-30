"""Transcription-format CONVERSION via the faster-whisper JSON middle format.

Parse an existing transcript file into the universal segment list — a list of
``{start, end, text, ...}`` dicts, the same shape this app's JSON writer emits
and every ``core.writers`` text writer consumes — then re-emit it in any target
text format through the existing writers registry.

PARSE (input) formats, auto-detected by extension then content:

  * ``.json`` — this app's JSON output (a list of segment dicts).
  * ``.srt``  — SubRip.
  * ``.vtt``  — WebVTT.
  * ``.ass`` / ``.ssa`` — Advanced SubStation Alpha (and legacy SSA):
    ``[Events]`` ``Dialogue:`` lines, with the column order read from the
    section's own ``Format:`` header. Override blocks (``{\\k42}``,
    ``{\\an8}``) are styling and are stripped; the ``Name`` column is
    carried through as the speaker.
  * ``.tsv``  — the ``start<TAB>end<TAB>text`` table this app's TSV writer emits
    (start/end in MILLISECONDS), tolerant of a header row.
  * ``.otr``  — oTranscribe (imported via
    :mod:`core.integrations.otranscribe`).
  * ``.eaf``  — ELAN Annotation Format (XML): ``TIME_ORDER``/``TIME_SLOT``s
    resolved against each tier's ``ALIGNABLE_ANNOTATION``s.
  * ``.inqscr`` / InqScribe-style ``.txt`` — inline ``[hh:mm:ss.ff]``
    (or ``[hh:mm:ss]``) timestamps; each timestamp starts a new segment and
    the next timestamp's start becomes the previous segment's end.

Plain TXT (without inline timestamps) is OUTPUT-ONLY: it carries no
timestamps, so it cannot be parsed back into segments (``parse_to_segments``
raises ``ConvertError`` for a ``.txt`` with no recognisable cues).

EMIT (output) formats: any text writer in ``core.writers.WRITERS``
(srt / vtt / tsv / txt / json / lrc / md / otr / elan / inqscribe /
express_scribe), plus ``smtv_docx`` as a binary target (see
``CONVERT_TARGETS``). The other binary writers (docx / pdf) are still NOT
offered here — they need extra context this generic converter cannot
recover from an arbitrary transcript file. ``smtv_docx`` is filled with
``work_title`` derived from the input file's stem and an EMPTY detected
language (a generic transcript file carries no language metadata), so the
template's language placeholders fall back to their neutral labels —
matching the writer's own "no language detected" behaviour.
``express_scribe`` is EXPORT-ONLY (whole-second ``[hh:mm:ss]`` cues are too
lossy to round-trip) and is therefore NOT in ``PARSE_FORMATS``.

Stdlib only except for ``smtv_docx`` (needs python-docx, lazily imported by
the writer itself); Tk-free. The two public seams are pure and testable:

    parse_to_segments(path) -> list[dict]
    convert_file(in_path, out_format, out_path=None) -> out_path
"""
from __future__ import annotations

import html
import errno
import functools
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import unicodedata
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable, Iterable
from typing import Any
from xml.etree import ElementTree as ET

from . import distribution, writers as _writers
from .integrations import otranscribe as _otr
from .paths import name_excess, settled_stat, shorten_stem, windows_io_path
from .writers.base import coerce_seconds
from .writers.base import normalize_text as _normalize_text

logger = logging.getLogger(__name__)

__all__ = [
    "ConvertError",
    "PARSE_FORMATS",
    "OUTPUT_FORMATS",
    "CONVERT_TARGETS",
    "convert_targets",
    "output_extension_for",
    "parse_to_segments",
    "dedupe_rolling_captions",
    "convert_file",
]


class ConvertError(ValueError):
    """Raised when an input cannot be parsed or a target format is unknown."""


# Formats we can PARSE into segments (input side). Plain TXT is deliberately
# absent (no timestamps); ``express_scribe`` is also absent (export-only —
# whole-second cues are too lossy to round-trip). "elan" / "inqscribe" match
# the OUTPUT_FORMATS writer-registry keys for the same formats, even though
# their on-disk extensions (.eaf / .inqscr) differ from the registry key.
PARSE_FORMATS: tuple[str, ...] = (
    "json", "srt", "vtt", "ass", "tsv", "otr", "elan", "inqscribe",
)

# Formats we can EMIT — the text writers in the registry (output side).
OUTPUT_FORMATS: tuple[str, ...] = tuple(sorted(_writers.WRITERS.keys()))

# The one binary target this generic converter also offers (see the module
# docstring for why the other binary writers — docx / pdf — are not here).
_SMTV_DOCX = "smtv_docx"


def convert_targets() -> tuple[str, ...]:
    """Targets available to the conversion dialog in this edition."""
    return tuple(distribution.filter_output_formats([*OUTPUT_FORMATS, _SMTV_DOCX, "audacity"]))


CONVERT_TARGETS: tuple[str, ...] = convert_targets()

# Registry-key -> on-disk extension overrides for the default output path:
# the transcriber's own table (core.writers.FORMAT_EXTENSIONS), so a converted
# file gets the same extension a transcription writes (elan -> .eaf,
# inqscribe -> .inqscr, express_scribe -> .txt, smtv_docx -> .docx).
_EXT_OVERRIDES: dict[str, str] = dict(_writers.FORMAT_EXTENSIONS, audacity="aud")


def output_extension_for(fmt: str) -> str:
    """The on-disk extension (no dot) *fmt* actually produces.

    For most ``CONVERT_TARGETS`` entries the registry key already IS the
    extension; the handful of exceptions live in ``_EXT_OVERRIDES``. UI
    format pickers use this to show the real file extension next to each
    format name (see app.app._ask_convert_format) instead of the bare
    internal registry key, which is opaque for entries like ``elan`` or
    ``smtv_docx``.
    """
    return _EXT_OVERRIDES.get(fmt.lower(), fmt.lower())


# --- timestamp parsing ------------------------------------------------------

# HH:MM:SS,mmm or HH:MM:SS.mmm (SRT uses comma, VTT uses period); the hour
# field is optional in WebVTT (MM:SS.mmm), so allow a 2- or 3-field clock.
# The fraction is optional too: hand-made files write "00:00:01 --> ...",
# and those cues used to be dropped without a word. A timing line starts
# with the clock (WebVTT cue settings may follow the end time); fraction
# digits past milliseconds are ignored.
_DECIMAL = r"[,.،，．٫]"
_CUE = re.compile(
    r"\s*(?:(\d+)[:：])?(\d{1,2})[:：](\d{1,2})(?:" + _DECIMAL + r"(\d+))?\s*-->\s*"
    r"(?:(\d+)[:：])?(\d{1,2})[:：](\d{1,2})(?:" + _DECIMAL + r"(\d+))?(?![\d:：])"
)
# Invisible marks some editors leave in front of a timing line (a BOM in
# the middle of a concatenated file, zero-width space, LRM / RLM).
_LEADING_INVISIBLE = "".join(chr(c) for c in (0xFEFF, 0x200B, 0x200E, 0x200F))


# Inside dialogue, require a whole pair of fractional clocks, with or without hours.
# Accept damage markers only opposite an intact clock, never arbitrary words.
_FULL_CLOCK = r"(?:\d+[:：])?\d{2}[:：]\d{2}" + _DECIMAL + r"\d+"
_DAMAGED_CLOCK = _FULL_CLOCK.replace(r"\d", r"[\dxX?]")
_BROKEN_PAIR = re.compile(
    rf"(?:{_FULL_CLOCK}\s*-->\s*{_DAMAGED_CLOCK}|{_DAMAGED_CLOCK}\s*-->\s*{_FULL_CLOCK})"
)


def _broken_pair(line: str) -> bool:
    return bool("-->" in line and re.search(r"[xX?]", line) and
                _BROKEN_PAIR.fullmatch(line.strip().lstrip(_LEADING_INVISIBLE)))


def _timing(line: str) -> re.Match[str] | None:
    cleaned = line.lstrip().lstrip(_LEADING_INVISIBLE)
    match = _CUE.match(cleaned)
    # A damaged end can still have a readable prefix before the bad digit.
    if (match and (match[1] or match[4]) and match.end() < len(cleaned)
            and re.match(_DECIMAL + r"?[xX?]", cleaned[match.end():match.end() + 2])):
        return None
    return match


def _is_ascii_digits(line: str) -> bool:
    """True when *line* is nothing but ASCII digits (an SRT cue number).

    ``str.isdigit()`` also accepts non-ASCII digit characters — Persian
    ``U+06F1 U+06F2 U+06F3`` (Persian digits), superscript ``²`` — so using it here ate a cue whose last text
    line is a countdown or a year in those scripts (compact SRT, no blank
    separator): the line was popped as "the next cue's index" and the cue
    lost its text. SRT sequence numbers are ASCII; text lines are not.
    """
    stripped = line.strip()
    return bool(stripped) and stripped.isascii() and stripped.isdigit()


def _clock_to_seconds(
    h: str | None, m: str, s: str, frac: str | None
) -> float:
    hours = int(h) if h else 0
    # Right-pad the fractional part to milliseconds (".5" -> 500ms).
    ms = int(((frac or "") + "000")[:3])
    return hours * 3600 + int(m) * 60 + int(s) + ms / 1000.0


# --- per-format parsers (return list of {start, end, text}) -----------------

def _in_time_order(segments: list[dict]) -> list[dict]:
    """Sort cues by start; cues that start together keep the order of the file.

    A player shows every cue at its time wherever the line stands, and ASS
    files often keep signs or songs in a block after the dialogue. The other
    formats and a reader follow the order of the lines.
    """
    return sorted(segments, key=lambda seg: seg["start"])


def _cue_bounds(start: object, end: object) -> tuple[float, float]:
    start_s = max(0.0, coerce_seconds(start))
    return start_s, max(start_s, coerce_seconds(end, start_s))


def _copy_split_boundary(source: dict, cues: list[dict], index: int) -> None:
    """Carry only the separator and matching edge, never arbitrary metadata."""
    from .segment_ops import _has_matching_boundary

    marker = source.get("split_boundary")
    if index and isinstance(marker, dict) and _has_matching_boundary(
        marker, cues[index - 1]["text"], cues[index]["text"]
    ):
        cues[index]["split_boundary"] = {"edge": marker["edge"], "separator": marker["separator"]}


@dataclass
class SkippedEntries:
    count: int = 0
    first: str = ""


_skipped: ContextVar[SkippedEntries | None] = ContextVar("skipped_entries", default=None)


@contextmanager
def track_skipped_entries():
    """Collect only this conversion's omissions, without changing its path result."""
    entries = SkippedEntries()
    token = _skipped.set(entries)
    try:
        yield entries
    finally:
        _skipped.reset(token)


def _skip(location: str) -> None:
    entries = _skipped.get()
    if entries is not None:
        entries.count += 1
        if not entries.first:
            entries.first = location


def _parse_json(text: str, path: str, *, regions: bool = False) -> list[dict]:
    """Parse this app's JSON output — a list of segment dicts.

    Each entry must be an object; ``start``/``end`` coerce to float (missing
    end falls back to start), ``text`` is stripped. Per-word lists and
    ``speaker`` are carried through so a JSON->JSON / JSON->VTT round-trip
    keeps karaoke timing and speaker labels.
    """
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as e:
        raise ConvertError(f"{path} is not valid JSON: {e}") from e
    # OpenAI / Whisper "verbose_json" (and this app's HTTP API) wrap the
    # list as {"text": ..., "segments": [...]}.
    prefix = "$.segments" if isinstance(data, dict) else "$"
    if isinstance(data, dict) and isinstance(data.get("segments"), list):
        data = data["segments"]
    if not isinstance(data, list):
        raise ConvertError(
            f"{path} JSON must be a list of segments, got {type(data).__name__}"
        )
    segments: list[dict] = []
    # Leave wholly untimed text imports alone. In mixed files, give notes
    # the same one-second duration as start-only subtitles.
    pending: list[dict] = []
    deferred: list[dict] = []
    cursor = tail = 0.0
    timed = any(isinstance(row, dict) and row.get("start") is not None
                and row.get("text") is not None and str(row["text"]).strip() for row in data)
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            _skip(f"{prefix}[{index}]")
            continue
        if regions:
            try:
                if not 0 <= float(entry["start"]) < float(entry["end"]) < float("inf"):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ConvertError("Invalid label timing.") from exc
        start, end = _cue_bounds(entry.get("start"), entry.get("end"))
        # A hand-edited JSON can put a non-string (e.g. a number) in
        # "text"; ``(value or "").strip()`` raised AttributeError (not a
        # ConvertError) and crashed the whole conversion.
        raw_text = entry.get("text")
        body = ("" if raw_text is None else str(raw_text)).strip()
        if not body:
            _skip(f"{prefix}[{index}]")
            continue
        seg: dict[str, Any] = {"start": start, "end": end, "text": body}
        if entry.get("start") is None and entry.get("end") is None:
            if timed:
                _skip(f"{prefix}[{index}]")
                pending.append(seg)
        else:
            if pending:
                # Keep out-of-order imports in source order. Contiguous
                # speech leaves no room, so defer those notes until the end.
                if start == cursor:
                    deferred.extend(pending)
                else:
                    step = min(1.0, (start - cursor) / len(pending)) if start > cursor else 1.0
                    for j, note in enumerate(pending):
                        note["start"], note["end"] = cursor + j * step, cursor + (j + 1) * step
                pending.clear()
            cursor = end if end > start else start + 1
            tail = max(tail, cursor)
        if segments and "hangul_continuation" in entry:
            from .segment_ops import valid_hangul_continuation

            marker = entry["hangul_continuation"]
            if valid_hangul_continuation(marker, body, segments[-1]["text"]):
                seg["hangul_continuation"] = marker
        if isinstance(entry.get("unspaced_break"), dict):
            seg["unspaced_break"] = entry["unspaced_break"]
        for key in ("space_before", "space_after", "marked"):
            if entry.get(key) is True:
                seg[key] = True
        for key in ("language", "suspect_reason", "recognized_text"):
            if isinstance(entry.get(key), str) and entry[key]:
                seg[key] = entry[key]
        if entry.get("suspect") is True:
            seg["suspect"] = True
        track = entry.get("audio_track")
        if type(track) is int and track >= 0:
            seg["audio_track"] = track
        if entry.get("audio_repaired") is True:
            seg["audio_repaired"] = True
        speaker = entry.get("speaker")
        if speaker not in (None, ""):
            seg["speaker"] = str(speaker)
        words = entry.get("words")
        if isinstance(words, list):
            # Carry through only dict word entries. A non-dict element
            # (a bare string / number from hand-edited or externally
            # produced JSON) would make the downstream writers' w.get(...)
            # raise AttributeError and abort the whole conversion.
            valid_words = [w for w in words if isinstance(w, dict)]
            if valid_words:
                seg["words"] = valid_words
        segments.append(seg)
        if "split_boundary" in entry:
            _copy_split_boundary(entry, segments, len(segments) - 1)
    if deferred:
        cursor = tail + len(deferred)
    for notes, base in ((deferred, tail), (pending, cursor)):
        for j, note in enumerate(notes):
            note["start"], note["end"] = base + j, base + j + 1
    return segments


# Markup that is styling, not words. Only these known tags are removed, so
# text such as "if a < b and c > d" survives. WebVTT: class, italic, bold,
# underline, voice, language and ruby spans plus karaoke timestamps
# (<00:00:01.000>). SubRip: the HTML-like tags players understand.
# Both also drop the HTML tags other tools put into subtitles (font, span,
# strong, em); a <br> becomes a line break first (_BR_TAG).
_VTT_TAG = re.compile(
    r"</?(?:c|i|b|u|v|lang|ruby|rt|font|span|strong|em)(?:\.[^\s<>]*)?(?:\s[^<>]*)?>"
    r"|<(?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3}>",
    re.IGNORECASE,
)
# A voice span: who says the text up to the next voice or the closing tag.
_VTT_VOICE = re.compile(r"<v(?:\.[^\s<>]*)?(?:\s([^<>]*))?>|</v(?:\s[^<>]*)?>", re.IGNORECASE)
_DIALOGUE_DASHES = "-\u2010\u2013\u2014 "
_SRT_TAG = re.compile(
    r"</?(?:i|b|u|s|font|span|strong|em)(?:\s[^<>]*)?>", re.IGNORECASE
)
# ASS codes that players also read in SRT, most often {\an8} for the top of the
# picture. Only blocks that begin with a code in its real form are codes, so
# {braces}, {\path} and {\sqrt 2} stay text.
_SRT_OVERRIDE = re.compile(
    r"\{\s*\\(?:"
    r"an?\s*\d|fn"
    r"|(?:pos|move|org|fade?|i?clip|t)\s*\("
    r"|(?:[1-4]?c|[1-4]a|alpha)\s*&"
    r"|(?:[bius]|be|blur|[xy]?bord|[xy]?shad|fs(?:p|c[xy])?|fr[xyz]?|fa[xy]|fe|[kK][fot]?|q|p|pbo)\s*[-+.\d]"
    r"|(?:[biusrcp]|fs)\s*(?=[\\}])|r[A-Z]"
    r")[^{}]*\}"
)
# Drawing mode: \p with a scale above 0 turns it on, \p0 off. Not \pos or \pbo.
_ASS_DRAWING = re.compile(r"\\p\s*(\d+|(?![A-Za-z]))")
_BR_TAG = re.compile(r"<br\s*/?>", re.IGNORECASE)
# A complete character reference (the trailing ";" is required, so a bare
# "AT&T" stays as written).
_VTT_ENTITY = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")


def _decode_vtt_entities(text: str) -> str:
    """Decode ``&amp;`` / ``&lt;`` / ``&#8203;`` ... in a WebVTT payload."""
    return _VTT_ENTITY.sub(lambda m: html.unescape(m.group(0)), text)


def _strip_srt_overrides(text: str) -> str:
    """Remove ASS codes and what stands between ``{\\p1}`` and ``{\\p0}``: a drawing, no text."""
    out, at, drawing = "", 0, False
    for code in _SRT_OVERRIDE.finditer(text):
        if not drawing:
            out += text[at:code.start()]
        for scale in _ASS_DRAWING.findall(code.group()):
            drawing = bool(scale.strip("0"))
        at = code.end()
    return out if drawing else out + text[at:]


def _strip_cue_tags(text: str, *, vtt: bool) -> str:
    """Remove the styling of an SRT or WebVTT payload; ``<br>`` becomes a line break."""
    if vtt:
        return _VTT_TAG.sub("", _BR_TAG.sub("\n", text))
    # Without its inner tag "<<i>i>" is a tag again. SRT cannot escape it, so the
    # next conversion would remove that one: go on until nothing changes.
    for _ in range(10):
        stripped = _SRT_TAG.sub("", _strip_srt_overrides(_BR_TAG.sub("\n", text)))
        if stripped == text:
            break
        text = stripped
    return text


def _vtt_voices(text: str) -> tuple[str, str]:
    """``(speaker, text)`` of a WebVTT payload, its other tags still in place.

    A cue spoken by one ``<v Name>`` has that speaker. When several voices share
    a cue, or part of its text has no voice, a segment cannot say who speaks
    where: then each turn starts with its name, on a line of its own, and the
    speaker is "".
    """
    marks = list(_VTT_VOICE.finditer(text))
    if not marks:
        return "", text
    turns: list[tuple[str, str]] = [("", text[:marks[0].start()])]
    for mark, following in zip(marks, [*marks[1:], None]):
        name = " ".join((mark.group(1) or "").split())
        turns.append((name, text[mark.end():following.start() if following else None]))

    def shown(said: str) -> str:
        return _strip_cue_tags(said, vtt=True).strip()

    names = {name for name, said in turns if name and shown(said)}
    if not names:
        return "", text
    spoken = [name for name, said in turns if shown(said).strip(_DIALOGUE_DASHES)]
    if len(names) == 1 and all(spoken):
        speaker = " ".join(_decode_vtt_entities(names.pop()).split())
        return speaker, "".join(said for _name, said in turns)
    out, current = "", ""
    for name, said in turns:
        if name and name != current and shown(said):
            # "- <v Ann>Yes" keeps its dash in front of the name.
            if shown(out.rpartition("\n")[2]).strip(_DIALOGUE_DASHES):
                out += "\n"
            out += f"{name}: {said.lstrip()}"
        else:
            out += said
        if shown(said):
            current = name
    return "", out


def _shown_lines(lines: Iterable[str]) -> str:
    """Join *lines* without the empty ones and those of invisible marks only.

    A cue that consists of invisible marks keeps them.
    """
    filled = [line for line in lines if line.strip()]
    if len(filled) > 1:
        filled = [ln for ln in filled if _normalize_text(ln).strip(_LEADING_INVISIBLE)] or filled
    return "\n".join(filled)


def _cue_lines(text: str, *, keep_lines: bool) -> str:
    """*text* with single spaces: the lines that show something, or all of it on one line."""
    if not keep_lines:
        return " ".join(text.split())
    return _shown_lines(" ".join(line.split()) for line in text.split("\n"))


def _cue_counter(line: str) -> tuple[str, int] | None:
    """``(form, number)`` of a line that can count SRT cues, or None.

    The form is the line without invisible marks, with "0" for its digits, which
    may be of any script: "2.", "\u0662." and "13." all have the form "0.".
    """
    bare = "".join(ch for ch in line if unicodedata.category(ch) != "Cf").strip()
    if len(bare) <= 18 and _is_ascii_digits(bare):
        return "0", int(bare)
    digits = re.findall(r"\d+", bare)
    # A longer run of digits is no counter (and int() refuses a very long one).
    if not digits or max(map(len, digits)) > 18:
        return None
    return re.sub(r"\d+", "0", bare), int(digits[0])


def _has_srt_identifiers(lines: list[str]) -> bool:
    """True when one word that is no number ("intro", "b2-7") introduces every cue."""
    leads = [lines[k - 1] if k and (k == 1 or not lines[k - 2].strip()) else ""
             for k, line in enumerate(lines) if "-->" in line and _timing(line)]
    return all(len(lead.split()) == 1 and any(ch.isalpha() for ch in lead) for lead in leads)


class _SrtCounters:
    """Tells the line that counts an SRT cue from the text of the cue before it.

    Text can be a number too, a year for example, so a line is a counter only
    when other cues of the file are counted in the same form.
    """

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines
        self._identifiers = _has_srt_identifiers(lines)
        self._forms: set[str] = set()
        # With a number before every cue, one out of order is still a number of a cue.
        leads = [_cue_counter(lines[k - 1]) if k else None
                 for k, line in enumerate(lines) if "-->" in line and _timing(line)]
        self._all_counted = len({lead and lead[0] for lead in leads}) == 1 and leads[0] is not None
        self._run_end = -1
        self._isolated = -1
        self._text_to = -1  # last known payload line before a possible counter

    def _next_arrow(self, i: int) -> int:
        while i < len(self._lines) and "-->" not in self._lines[i]:
            i += 1
        return i

    def timing_line(self, i: int) -> None:
        """Record the counter form at a separated cue boundary."""
        lines, lead = self._lines, i - 1
        if lead <= self._text_to or (lead and lines[lead - 1].strip()):
            return
        counter = _cue_counter(lines[lead])
        if counter and lead != self._isolated:
            self._forms.add(counter[0])

    def next_number(self, timing_at: int, line: str) -> bool:
        """A retained payload line cannot number the following cue."""
        own = _cue_counter(self._lines[timing_at - 1]) if timing_at - 1 > self._text_to else None
        return bool(own and _cue_counter(line) == (own[0], own[1] + 1))

    def short_counter(self, timing_at: int, following: int) -> bool:
        """At a fractional MM:SS boundary require a continued count or a reset after a run."""
        if not self._all_counted or timing_at - 1 <= self._text_to:
            return False
        counter = _cue_counter(self._lines[following - 1])
        if not counter or counter[0] not in self._forms or 1000 <= counter[1] < 3000:
            return False

        def has_text(start: int, end: int) -> bool:
            return any(self._lines[k].strip().strip(_LEADING_INVISIBLE) for k in range(start + 1, end - 1))

        if not has_text(timing_at, following):
            return False
        if counter[1] == 1 and self._run_end == timing_at:
            return True
        arrow = self._next_arrow(following + 1)
        return (arrow < len(self._lines) and _timing(self._lines[arrow]) is not None
                and _cue_counter(self._lines[arrow - 1]) == (counter[0], counter[1] + 1)
                and has_text(following, arrow))

    def compact_number(self, timing_at: int, following: int) -> bool:
        line = self._lines[following - 1]
        if self.next_number(timing_at, line):
            return True
        # A cut may skip numbers. Require the sequence to continue before
        # treating an unexpected number as a counter instead of speech.
        counter = _cue_counter(line)
        if not counter or counter[0] not in self._forms:
            return False
        if self._all_counted and not 1000 <= counter[1] < 3000:
            return True
        # Two adjacent numbers alone can be a pair of spoken years.
        for step in (1, 2):
            following = self._next_arrow(following + 1)
            if (following == len(self._lines)
                    or _cue_counter(self._lines[following - 1]) != (counter[0], counter[1] + step)):
                return False
        return True

    def text_after_blank(self, i: int, timing_at: int) -> tuple[list[str], int]:
        """The rest of an SRT cue from the blank line at *i* on, and where it ends.

        SubRip has no way to mark a blank line as text, but files made by hand or
        by other programs contain them, and players show what follows. So the text
        runs to the next line with an arrow, without the counter in front of it.
        """
        lines, end = self._lines, self._next_arrow(i)
        while end < len(lines) and lines[end - 1].strip():
            match = _timing(lines[end])
            if (not match or match[1] or match[5] or (match[4] and match[8])
                    or self.next_number(timing_at, lines[end - 1])):
                break
            if not lines[end - 2].strip() and self._is_counter(end - 1, end, timing_at):
                break
            # A blank earlier in the payload does not separate this schedule.
            end = self._next_arrow(end + 1)
        # normalize_text drops control characters too: old files end in 0x1A.
        held = [k for k in range(i, end) if _normalize_text(lines[k])]
        if held and self._is_counter(held[-1], end, timing_at):
            held.pop()
        if held:
            self._text_to = held[-1]
        return [lines[k] for k in held], end

    def _is_counter(self, last: int, end: int, timing_at: int) -> bool:
        lines, counter = self._lines, _cue_counter(self._lines[last])
        if end < len(lines) and last == end - 1:
            if self._identifiers:
                return True
            if counter is None:
                return False
            # When the first number is missing, the count still goes on after this one.
            arrow = self._next_arrow(end + 1)
            after = _cue_counter(lines[arrow - 1]) if arrow < len(lines) else None
            # An editor may punctuate just one number in a plain sequence.
            if (after == ("0", counter[1] + 1) and timing_at - 1 > self._text_to
                    and _cue_counter(lines[timing_at - 1]) == ("0", counter[1] - 1)
                    and re.fullmatch(r"\d+(?:[.,]|[.,]0|\s*-)", "".join(
                        ch for ch in lines[last] if unicodedata.category(ch) != "Cf").strip())):
                self._isolated = last
                return True
            return counter[0] in self._forms or after == (counter[0], counter[1] + 1)
        # With a blank line before the timing line (some files have one after every
        # line) or at the end of a cut file it is a counter only when this cue is
        # written the same way or the count goes on.
        before = timing_at - 1
        while before > self._text_to and not lines[before].strip():
            before -= 1
        own = _cue_counter(lines[before]) if before > self._text_to else None
        if counter is None or own is None or counter[0] != own[0]:
            return False
        return counter[1] == own[1] + 1 or (end < len(lines) and before < timing_at - 1)


def _vtt_block_follows(lines: list[str], at: int, timing_at: int) -> bool:
    """Whether the whitespace-only line *at* stands before a new cue or note.

    Only an empty line separates WebVTT blocks, but some editors leave spaces on it.
    """
    following: list[str] = []
    separated = False
    for index in range(at, len(lines)):
        line = lines[index]
        if line == "" or len(following) == 2:
            break
        if line.strip():
            following.append(line)
        elif following:
            separated = True
    if not following:
        return False
    first = following[0].lstrip()
    if _timing(first):
        return True
    if len(following) < 2 or not _timing(following[1]):
        return False
    if first == "NOTE" or first.startswith(("NOTE ", "NOTE\t")):
        # Require evidence of padded separators before this cue as well.
        return (separated and timing_at >= 2 and bool(lines[timing_at - 1].strip())
                and lines[timing_at - 2] == lines[at])
    # An identifier belongs immediately above its clock, without padding.
    return not separated


def _parse_cue_format(
    text: str, path: str, *, vtt: bool = False, keep_lines: bool = False, lint: bool = False,
    keep_payload: bool = False,
) -> list[dict]:
    """Parse SRT or WebVTT cues.

    A cue starts at a timing line (``start --> end``) and its payload runs
    to the next blank line or the next timing line; in SRT, text after the
    blank line still belongs to the cue (:class:`_SrtCounters`). Whitespace-only lines
    BEFORE the text are skipped, not treated as the end: YouTube's VTT puts
    a single space on a cue's first payload line, and splitting there cut
    the cue's text off its timing. In numbered compact files a trailing
    number after cue text can introduce the next cue. Lines outside cues (the SRT number, the
    ``WEBVTT`` header, ``NOTE`` / ``STYLE`` blocks, cue identifiers) are
    skipped.

    Only known styling tags are removed (see ``_SRT_TAG``, ``_SRT_OVERRIDE`` and ``_VTT_TAG``);
    for WebVTT (*vtt*) character references are then decoded, the pair of
    the VTT writer's escaping. SubRip has no escape syntax, so SRT text is
    kept as written. A line that contains ``-->`` but is not a readable
    timing line starts a cue that cannot be placed: it is skipped and
    counted in a warning. *keep_lines*: see :func:`parse_to_segments`.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    counters = _SrtCounters(lines)
    segments: list[dict] = []
    skipped = 0
    i, n = 0, len(lines)
    while i < n:
        if vtt:
            line = lines[i].lstrip()
            if line == "NOTE" or line.startswith(("NOTE ", "NOTE\t")):
                i += 1
                while i < n and lines[i].strip():
                    i += 1
                continue
        m = _timing(lines[i])
        if not m:
            if lint and lines[i].strip():
                # Only cue identifiers and WebVTT metadata may be skipped.
                if vtt and (lines[i] in ("STYLE", "REGION") or
                            (i == 0 and re.match(r"WEBVTT(?:[ \t]|$)", lines[i]))):
                    i += 1
                    while i < n and lines[i].strip() and "-->" not in lines[i]:
                        i += 1
                    continue
                if "-->" in lines[i] or i + 1 >= n or not _timing(lines[i + 1]):
                    raise ConvertError("Invalid subtitle block.")
            if "-->" in lines[i]:
                skipped += 1
                _skip(f"{os.path.basename(path)}:{i + 1}")
                i += 1
                # The payload of the unplaceable cue runs to a blank line or
                # to the next readable timing line (compact SRT has no blank
                # line between cues), never past it.
                while i < n and lines[i].strip() != "" and "-->" not in lines[i]:
                    i += 1
                continue
            i += 1
            continue
        if i:
            counters.timing_line(i)
        g = m.groups()
        start = _clock_to_seconds(g[0], g[1], g[2], g[3])
        end = _clock_to_seconds(g[4], g[5], g[6], g[7])
        body_lines: list[str] = []
        timing_at = i
        i += 1
        while i < n and lines[i] != "":
            if not lines[i].strip():
                if body_lines and (not vtt or _vtt_block_follows(lines, i, timing_at)):
                    break
                while i < n and lines[i] and not lines[i].strip():
                    i += 1  # Skip the entire run, including YouTube's leading spaces.
                continue
            following = _timing(lines[i])
            if not following and _broken_pair(lines[i]):
                if not vtt and len(body_lines) > 1 and counters.next_number(timing_at, body_lines[-1]):
                    body_lines.pop()
                break  # Let the outer loop report and skip the damaged cue.
            if following:
                # A schedule in SRT dialogue looks like a pair of MM:SS clocks.
                # A fractional pair or matching number marks a cue instead.
                if not vtt and following[1] is None and following[5] is None:
                    if body_lines and counters.next_number(timing_at, body_lines[-1]):
                        if len(body_lines) > 1:
                            counters._run_end = i
                            body_lines.pop()
                        break
                    if following[4] and following[8]:
                        if len(body_lines) > 1 and counters.short_counter(timing_at, i):
                            body_lines.pop()
                        else:
                            counters._text_to = i - 1
                        break
                else:
                    if not vtt and len(body_lines) > 1 and counters.compact_number(timing_at, i):
                        body_lines.pop()
                    elif body_lines:
                        counters._text_to = i - 1
                    break
            body_lines.append(lines[i])
            i += 1
        if not lint and not vtt and i < n and not lines[i].strip():
            more, i = counters.text_after_blank(i, timing_at)
            body_lines += more
        # A payload line holding only invisible marks (RLM / ZWSP / a
        # mid-file BOM — the set _timing strips from timing lines) is
        # editor noise once the cue has visible text; a cue whose whole
        # payload is invisible marks keeps them, because they are content
        # the writers round-trip (see the format round-trip property
        # tests, whose text pool includes the RTL marks).
        visible = [ln for ln in body_lines if ln.strip().strip(_LEADING_INVISIBLE)]
        if visible:
            body_lines = visible
        body, speaker = "\n".join(body_lines), ""
        markup = body if keep_payload or lint and ("<" in body or "{" in body) else ""
        if vtt and keep_lines:
            speaker, body = _vtt_voices(body)
        body = _strip_cue_tags(body, vtt=vtt)
        if not vtt:
            body = re.sub(r"<\u2060(?=/?[a-z][^<>\n]*>)", "<", body, flags=re.IGNORECASE)
        # Lint needs the spaces as written, including nonbreaking spaces.
        if not lint:
            body = _cue_lines(body, keep_lines=keep_lines)
        if vtt:
            body = _decode_vtt_entities(body).strip()
            if keep_lines:  # "&#10;" is a break too, and "&nbsp;" alone an empty line
                body = _shown_lines(body.split("\n"))
        if body:
            segments.append({"start": start, "end": end, "text": body})
            if markup:
                segments[-1]["_payload" if keep_payload else "_qc_markup"] = markup
            if speaker:
                segments[-1]["speaker"] = speaker
    if skipped:
        logger.warning(
            "%s: skipped %d cue(s) with an unreadable timing line",
            os.path.basename(path), skipped,
        )
    return _in_time_order(segments) if keep_lines else segments


def _parse_tsv(text: str, path: str) -> list[dict]:
    """Parse the app's TSV (``start<TAB>end<TAB>text``; start/end in ms).

    A header row (non-numeric first field, e.g. the ``start`` literal this
    app's writer emits) is skipped. Rows with fewer than three tab fields or a
    non-numeric time are ignored rather than aborting the whole parse.
    """
    segments: list[dict] = []
    for number, raw in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        if not raw.strip():
            continue
        parts = raw.split("\t", maxsplit=2)
        if len(parts) < 3:
            _skip(f"{os.path.basename(path)}:{number}")
            continue
        start_raw, end_raw = parts[0].strip(), parts[1].strip()
        body = parts[2].strip()
        # Decode the writer's doubled leading quote. Keep legacy "literal" rows.
        if re.fullmatch(r'"""(?:[^"]|"")*"', body):
            body = body[1:-1].replace('""', '"')
        try:
            start = float(start_raw) / 1000.0
            end = float(end_raw) / 1000.0
            if not math.isfinite(start) or not math.isfinite(end):
                _skip(f"{os.path.basename(path)}:{number}")
        except (TypeError, ValueError, OverflowError):
            if (start_raw.lower(), end_raw.lower(), body.lower()) != ("start", "end", "text"):
                _skip(f"{os.path.basename(path)}:{number}")
            continue
        if body:
            start, end = _cue_bounds(start, end)
            segments.append({"start": start, "end": end, "text": body})
    return segments


def _parse_otr(path: str) -> list[dict]:
    """Import decoded OTR text directly, preserving literal tags and timecodes."""
    return [{**segment, "text": " ".join(segment["text"].split())}
            for segment in _otr.otr_to_segments(path)]


def _safe_fromstring(text: str) -> ET.Element:
    """``ET.fromstring`` that refuses a DOCTYPE in an ``.eaf`` being imported.

    Stdlib ``ElementTree``/expat has no built-in limit on entity expansion,
    so an attacker-crafted ``.eaf`` with a DOCTYPE can mount a "billion
    laughs" (or XXE) attack. Both require a literal ``<!DOCTYPE`` token (the
    XML grammar's ``doctypedecl`` production is case-sensitive), so a plain
    substring check rejects both without adding a ``defusedxml`` dependency
    or reaching into expat internals whose exposure differs across Python's
    C-accelerated vs. pure-Python ``ElementTree.XMLParser``.
    """
    if "<!DOCTYPE" in text:
        raise ET.ParseError("DOCTYPE declarations are not allowed in .eaf input")
    # S314: a DOCTYPE (the only way to declare an entity) was refused above, so
    # no entity expansion is possible; expat also bounds the rest.
    return ET.fromstring(text)  # noqa: S314


def _parse_eaf(text: str, path: str, *, tier_names: bool = True) -> list[dict]:
    """Parse an ELAN ``.eaf`` (XML): TIME_ORDER slots + ALIGNABLE_ANNOTATIONs.

    Reads every ``TIME_SLOT`` in ``TIME_ORDER`` into a ``{id: seconds}`` map,
    then walks every ``TIER`` / ``ANNOTATION`` / ``ALIGNABLE_ANNOTATION``,
    resolving ``TIME_SLOT_REF1``/``REF2`` against that map. An annotation
    whose referenced slot is missing (malformed file) or whose
    ``ANNOTATION_VALUE`` is empty is skipped rather than aborting the whole
    parse. Linked annotations inherit the aligned ancestor's times.
    """
    try:
        root = _safe_fromstring(text)
    except ET.ParseError as e:
        raise ConvertError(f"{path} is not valid XML: {e}") from e

    slots: dict[str, float] = {}
    for slot in root.iter("TIME_SLOT"):
        slot_id = slot.get("TIME_SLOT_ID")
        value = slot.get("TIME_VALUE")
        if not slot_id or value is None:
            continue
        try:
            slots[slot_id] = float(value) / 1000.0
        except (TypeError, ValueError, OverflowError):
            continue

    segments: list[dict] = []
    speakers = {}
    for tier in root.iter("TIER"):
        speaker = tier.get("PARTICIPANT", "").strip()
        name = tier.get("TIER_ID", "").strip()
        # Our own writer puts unlabelled speech on a single default tier.
        if not speaker and tier_names and name != "default":
            speaker = name
        if speaker:
            speakers.update(dict.fromkeys(tier.iter("ALIGNABLE_ANNOTATION"), speaker))
            speakers.update(dict.fromkeys(tier.iter("REF_ANNOTATION"), speaker))
    annotations = [a for a in root.iter() if a.tag in ("ALIGNABLE_ANNOTATION", "REF_ANNOTATION")]
    by_id = {a.get("ANNOTATION_ID"): a for a in annotations if a.get("ANNOTATION_ID")}
    resolved: dict[ET.Element, ET.Element | None] = {}
    for annotation in annotations:
        parent = annotation
        chain = set()
        while parent is not None and parent.tag == "REF_ANNOTATION":
            if parent in resolved or parent in chain:
                parent = resolved.get(parent)
                break
            chain.add(parent)
            parent = by_id.get(parent.get("ANNOTATION_REF"))
        resolved.update(dict.fromkeys(chain, parent))
        if parent is None:
            _skip(annotation.get("ANNOTATION_ID") or "REF_ANNOTATION")
            continue
        ref1 = parent.get("TIME_SLOT_REF1")
        ref2 = parent.get("TIME_SLOT_REF2")
        if ref1 not in slots or ref2 not in slots:
            _skip(annotation.get("ANNOTATION_ID") or annotation.tag)
            continue
        start, end = _cue_bounds(slots[ref1], slots[ref2])
        value_el = annotation.find("ANNOTATION_VALUE")
        body = (value_el.text or "").strip() if value_el is not None else ""
        if not body:
            continue
        segments.append({"start": start, "end": end, "text": body})
        if annotation in speakers:
            segments[-1]["speaker"] = speakers[annotation]
    # ELAN groups speakers by tier. Stable ordering keeps simultaneous
    # annotations in document order while interleaving turns across tiers.
    segments.sort(key=lambda cue: cue["start"])
    return segments


# [hh:]mm:ss[.ff] inline timestamp, e.g. "[00:01:02.50]" or "[1:02]".
_INQSCRIBE_TS = re.compile(
    r"\[(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?\]"
)


def _backslashes_before(text: str, pos: int) -> int:
    count = 0
    while pos - count - 1 >= 0 and text[pos - count - 1] == "\\":
        count += 1
    return count


def _unescape_inqscribe(body: str) -> str:
    """Halve the backslash run in front of each literal timestamp.

    Counted by hand rather than with a ``\\\\+`` regex group, which is
    quadratic on a long run of backslashes.
    """
    out: list[str] = []
    last = 0
    for m in _INQSCRIBE_TS.finditer(body):
        run = _backslashes_before(body, m.start())
        if not run:
            continue
        out.append(body[last:m.start() - run])
        out.append("\\" * (run // 2))
        last = m.start()
    out.append(body[last:])
    return "".join(out)


def _parse_inqscribe(text: str, path: str) -> list[dict]:
    """Parse InqScribe inline ``[hh:mm:ss.ff]`` (or ``[hh:mm:ss]``) timestamps.

    Each timestamp starts a new segment; its text runs to the next
    timestamp (across line breaks). The last segment's end is its own
    start plus a small default duration (no following cue to bound it).
    Text with no recognisable timestamp at all raises :class:`ConvertError`
    (matches the plain-TXT "output only" contract for un-timestamped text).

    A timestamp behind an odd run of backslashes is literal text (the
    writer's escape, see :mod:`core.writers.inqscribe`): it does not start
    a segment, and the run is halved back to what the text held.
    """
    matches = [
        m for m in _INQSCRIBE_TS.finditer(text)
        if _backslashes_before(text, m.start()) % 2 == 0
    ]
    if not matches:
        raise ConvertError(
            f"{path}: no [hh:mm:ss] timestamps found; cannot import as InqScribe."
        )

    segments: list[dict] = []
    opening = _unescape_inqscribe(" ".join(text[:matches[0].start()].split()))
    for i, m in enumerate(matches):
        h, mm, ss, frac = m.groups()
        # Right-pad the fractional part to centiseconds (InqScribe's own
        # unit); ".5" -> 50cs, ".50" -> 50cs, ".500" -> 50cs (truncate to 2).
        cs = int((frac + "00")[:2]) if frac else 0
        start = (int(h) if h else 0) * 3600 + int(mm) * 60 + int(ss) + cs / 100.0
        body_start = m.end()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = _unescape_inqscribe(" ".join(text[body_start:body_end].split()))
        if i == 0 and opening:
            if start > 0:
                segments.append({"start": 0.0, "end": start, "text": opening})
            else:
                body = f"{opening} {body}".strip()
        if not body:
            continue
        segments.append({"start": start, "text": body})

    # Resolve end times: next segment's start, last gets +5s (matches the
    # otr_to_srt convention for an open-ended final cue).
    for i, seg in enumerate(segments):
        if "end" not in seg:
            seg["end"] = segments[i + 1]["start"] if i + 1 < len(segments) else seg["start"] + 5.0
    return segments


# --- public API -------------------------------------------------------------

_EXT_TO_PARSE_FORMAT: dict[str, str] = {
    "eaf": "elan",
    "inqscr": "inqscribe",
    # Legacy SubStation Alpha. We only WRITE v4.00+ (.ass), but old .ssa
    # files exist in the wild and parse through the same Dialogue lines.
    "ssa": "ass",
}


# ``Dialogue: 0,0:00:01.00,0:00:03.50,Default,Speaker,0,0,0,,text``
# Only the first nine commas are field separators; everything after them
# is the payload, which is allowed to contain commas of its own.
_ASS_DIALOGUE = re.compile(r"^\s*Dialogue\s*:\s*(.*)$", re.IGNORECASE)
_ASS_TIME = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2})[.,](\d{1,3})$")


def _ass_time_to_seconds(value: str) -> float | None:
    m = _ASS_TIME.match((value or "").strip())
    if not m:
        return None
    h, mm, ss, frac = m.groups()
    # ASS centiseconds are 2 digits; pad so ".5" reads as 0.50s, and a
    # 3-digit millisecond value from a non-standard writer still works.
    scale = 10 ** len(frac)
    return int(h) * 3600 + int(mm) * 60 + int(ss) + int(frac) / scale


def _strip_ass_markup(text: str) -> str:
    """Turn a Dialogue payload back into plain text (spaces not yet collapsed).

    Drops override blocks (including the ``\\k`` karaoke tags this app
    writes), unescapes the literal brace/backslash escapes, and turns
    ``\\N``/``\\n`` into line breaks and ``\\h`` hard spaces into spaces.
    What stands between ``{\\p1}`` and ``{\\p0}`` is a drawing (``m 0 0 l 9 9``):
    a player shows a shape there and no text.

    One left-to-right pass, the exact inverse of
    :func:`core.writers.ass.escape_ass_text`: running the replacements one
    after another (strip ``{...}`` first, unescape later) read the escaped
    brace in ``\\{\\\\k5\\}`` as the start of an override block, and turned
    the escaped backslash of ``C:\\\\new`` into a line break.
    """
    if not text:
        return ""
    out: list[str] = []
    drawing = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if drawing and ch != "{":
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt in "\\{}":
                out.append(nxt)
                i += 2
                continue
            if nxt in "Nnh":
                out.append(" " if nxt == "h" else "\n")
                i += 2
                continue
            out.append(ch)
            i += 1
            continue
        if ch == "{":
            close = text.find("}", i + 1)
            if close != -1:
                for scale in _ASS_DRAWING.findall(text, i, close):
                    drawing = bool(scale.strip("0"))
                i = close + 1
                continue
        if not drawing:
            out.append(ch)
        i += 1
    return "".join(out)


def _looks_like_ass(sniff: str) -> bool:
    """True for an ASS/SSA script.

    Must be tested BEFORE the JSON check: an ASS file opens with
    ``[Script Info]``, so the bare "starts with [" heuristic would hand
    it to the JSON parser and report it as malformed JSON.
    """
    head = (sniff or "")[:400].lower()
    return "[script info]" in head or "scripttype:" in head


def _parse_ass(text: str, path: str, *, keep_lines: bool = False) -> list[dict]:
    """Parse ASS (v4.00+) or legacy SSA (v4.00) Dialogue lines.

    Reads the ``[Events]`` ``Format:`` header rather than assuming column
    order: SSA and ASS differ (SSA leads with ``Marked``, ASS with
    ``Layer``), and a file may legitimately declare its own order. Falls
    back to the ASS default when no header is present.

    Comment lines are skipped — they are editor notes, not subtitles.
    *keep_lines*: see :func:`parse_to_segments`.
    """
    fields = ["layer", "start", "end", "style", "name",
              "marginl", "marginr", "marginv", "effect", "text"]
    segments: list[dict] = []
    in_events = False
    protected_slashes = "\n; WTS literal slash: U+2060" in (text or "")[:400]
    # Not splitlines(): it also splits at U+2028 and U+0085, inside a Dialogue line.
    for number, raw in enumerate((text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_events = line.lower().startswith("[events")
            continue
        if not in_events:
            continue
        if line.lower().startswith("format:"):
            # Drop empty entries: a trailing comma on the Format line (a
            # common hand-edit typo) made the declared list one field too
            # long, so every Dialogue row fell short in the comma split.
            declared = [p.strip().lower() for p in line.split(":", 1)[1].split(",") if p.strip()]
            if declared:
                fields = declared
            continue
        m = _ASS_DIALOGUE.match(line)
        if not m:
            continue
        # Split on the first len(fields)-1 commas only; the Text field is
        # last and keeps every comma it contains.
        parts = m.group(1).split(",", max(0, len(fields) - 1))
        if len(parts) < len(fields):
            _skip(f"{os.path.basename(path)}:{number}")
            continue
        row = dict(zip(fields, parts))
        start = _ass_time_to_seconds(row.get("start", ""))
        end = _ass_time_to_seconds(row.get("end", ""))
        if start is None:
            _skip(f"{os.path.basename(path)}:{number}")
            continue
        if end is None or end < start:
            end = start
        payload = _strip_ass_markup(row.get("text", ""))
        if protected_slashes:
            payload = payload.replace("\\\u2060", "\\")
        body = _cue_lines(payload, keep_lines=keep_lines)
        if not body:
            continue
        seg: dict[str, Any] = {"start": start, "end": end, "text": body}
        speaker = row.get("name", "").strip()
        if speaker:
            seg["speaker"] = speaker
        segments.append(seg)
    return _in_time_order(segments)


def _detect_format(path: str, text: str | None) -> str:
    """Return one of ``PARSE_FORMATS`` for *path*, by extension then content.

    The extension is authoritative when recognised: ``.eaf`` => elan,
    ``.inqscr`` => inqscribe, etc (via ``_EXT_TO_PARSE_FORMAT`` for the
    extensions that differ from their ``PARSE_FORMATS`` name). ``.txt`` is
    ambiguous between "no timestamps" (output-only) and InqScribe's inline
    ``[hh:mm:ss.ff]`` style, so it is content-sniffed for an InqScribe
    timestamp before raising. An unknown / missing extension falls back to
    content sniffing: a leading ``[``/``{`` => json, a ``WEBVTT`` header =>
    vtt, a ``-->`` line => srt, a tab-delimited numeric table => tsv, an
    ``<ANNOTATION_DOCUMENT`` root => elan, an inline ``[hh:mm:ss]`` cue =>
    inqscribe.
    """
    ext = Path(path).suffix.lower().lstrip(".")
    if ext == "txt":
        sniff_txt = (text or "").lstrip()
        if _INQSCRIBE_TS.search(sniff_txt):
            return "inqscribe"
        raise ConvertError(
            "TXT has no timestamps and cannot be converted FROM; it is an "
            "output-only format. Pick an .srt / .vtt / .tsv / .json / .otr / "
            ".eaf / .inqscr source instead."
        )
    if ext in _EXT_TO_PARSE_FORMAT:
        return _EXT_TO_PARSE_FORMAT[ext]
    if ext in PARSE_FORMATS:
        return ext

    sniff = (text or "").lstrip()
    if not sniff:
        raise ConvertError(f"{path}: empty or unreadable input.")
    if _looks_like_ass(sniff):
        return "ass"
    if _INQSCRIBE_TS.match(sniff):
        return "inqscribe"
    if sniff[0] in "[{":
        return "json"
    if sniff.startswith("<?xml") or sniff.lstrip("<").startswith("ANNOTATION_DOCUMENT"):
        return "elan"
    head = sniff[:64].upper()
    if head.startswith("WEBVTT"):
        return "vtt"
    if "-->" in sniff:
        return "srt"
    if "\t" in sniff.split("\n", 1)[0]:
        return "tsv"
    if _INQSCRIBE_TS.search(sniff):
        return "inqscribe"
    raise ConvertError(
        f"{path}: could not auto-detect the transcript format. Supported "
        f"inputs: {', '.join(PARSE_FORMATS)}."
    )


def _utf16_without_bom(raw: bytes) -> str | None:
    """``utf-16-le`` / ``utf-16-be`` when *raw* looks like BOM-less UTF-16.

    Subtitle text is mostly ASCII digits, colons and spaces, which UTF-16
    stores as one zero byte and one non-zero byte; the side the zeros sit
    on gives the byte order.
    """
    sample = raw[:4096]
    if len(sample) < 4 or b"\x00" not in sample:
        return None
    even_zeros = sample[0::2].count(0)
    odd_zeros = sample[1::2].count(0)
    half = len(sample) // 2
    if odd_zeros > half * 0.3 and even_zeros < odd_zeros / 4:
        return "utf-16-le"
    if even_zeros > half * 0.3 and odd_zeros < even_zeros / 4:
        return "utf-16-be"
    return None


def _decode_text(raw: bytes, path: str) -> str:
    """Decode a transcript file: UTF-8 (BOM optional) or UTF-16.

    Windows editors save "Unicode" subtitles as UTF-16 (often with a BOM),
    which the plain UTF-8 read rejected with a byte-offset error. A legacy
    code page (Windows-1256 for Persian / Arabic, Windows-1252, ...) cannot
    be told apart reliably and is not guessed: the error says how to fix
    the file instead.
    """
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        encoding = "utf-32"
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        encoding = _utf16_without_bom(raw) or "utf-8"
    name = os.path.basename(path)
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError as e:
        if encoding.startswith(("utf-16", "utf-32")):
            raise ConvertError(
                f"{name} looks like {encoding.upper()} text but could not "
                f"be decoded: {e}"
            ) from e
        raise ConvertError(
            f"{name} is not UTF-8 text. It was probably saved in an older "
            "encoding such as Windows-1256 (Persian / Arabic) or "
            "Windows-1252. Open it in a text or subtitle editor and save it "
            "as UTF-8, then convert it again."
        ) from e
    if "\x00" in text:
        # Valid UTF-8 never holds NUL in a text file; this is UTF-16/32
        # without a byte-order mark that the sniff above could not place
        # (little ASCII in it). Parsing it would silently find nothing.
        raise ConvertError(
            f"{name} contains NUL bytes: it is probably UTF-16 text without "
            "a byte-order mark. Save it as UTF-8 (or UTF-16 with a BOM), "
            "then convert it again."
        )
    return text


def parse_to_segments(path: str, *, keep_lines: bool = False, tier_names: bool = True,
                     regions: bool = False) -> list[dict]:
    """Parse a transcript file into the universal segment list.

    Auto-detects the format by extension then content. Returns a list of
    ``{start, end, text, ...}`` dicts (possibly empty for a header-only or
    cue-less file). Raises :class:`ConvertError` for an unreadable file, an
    unsupported / undetectable format, or a ``.txt`` input (output-only).

    The text of an SRT, WebVTT or ASS cue comes back on one line, which the
    caption clean-up and the finish hooks work with. *keep_lines* is for a
    conversion: line breaks stay as ``\\n`` (the writers of line-based formats
    join them again), a WebVTT voice becomes the speaker (:func:`_vtt_voices`)
    and SRT and WebVTT cues are sorted by time, as ASS lines always are.
    """
    if not path or not os.path.isfile(path):
        raise ConvertError(f"Input file not found: {path!r}")

    ext = Path(path).suffix.lower().lstrip(".")
    if ext == "otr":
        try:
            return _parse_otr(path)
        except (OSError, ValueError) as e:
            raise ConvertError(f"Could not import .otr {path}: {e}") from e

    try:
        with open(path, "rb") as fb:
            raw = fb.read()
    except OSError as e:
        raise ConvertError(f"Could not read {path}: {e}") from e
    return _parse_bytes(raw, path, keep_lines=keep_lines, tier_names=tier_names, regions=regions)


def _parse_bytes(raw: bytes, path: str, *, keep_lines: bool = False, tier_names: bool = True,
                     regions: bool = False) -> list[dict]:
    text = _decode_text(raw, path)
    fmt = _detect_format(path, text)
    if fmt == "json":
        return _parse_json(text, path, regions=regions)
    if fmt in ("srt", "vtt"):
        is_vtt = fmt == "vtt" or text.lstrip().upper().startswith("WEBVTT")
        return _parse_cue_format(text, path, vtt=is_vtt, keep_lines=keep_lines)
    if fmt == "ass":
        return _parse_ass(text, path, keep_lines=keep_lines)
    if fmt == "tsv":
        return _parse_tsv(text, path)
    if fmt == "elan":
        return _parse_eaf(text, path, tier_names=tier_names)
    if fmt == "inqscribe":
        return _parse_inqscribe(text, path)
    # _detect_format only returns members of PARSE_FORMATS; otr handled above.
    raise ConvertError(f"{path}: unsupported input format {fmt!r}.")


def _default_out_path(in_path: str, out_format: str) -> str:
    base = os.path.splitext(in_path)[0]
    fmt = out_format.lower()
    ext = _EXT_OVERRIDES.get(fmt, fmt)
    return f"{base}.{ext}"


def _same_file(a: str, b: str) -> bool:
    """True if *a* and *b* name the same file.

    Prefers ``os.path.samefile`` (st_dev/st_ino), which reflects the real
    filesystem semantics on every platform — including case-insensitive macOS
    (APFS) and Windows volumes where ``Movie.SRT`` and ``Movie.srt`` are the
    SAME file. ``os.path.normcase`` only folds case on Windows; on POSIX
    (incl. macOS) it is the identity function, so the old normcase compare
    silently missed case-only collisions on macOS and let the converter
    overwrite the source in place. ``samefile`` needs both paths to exist; when
    one does not (the usual case for a not-yet-written output target) we fall
    back to the normalized-string compare — and on a case-insensitive FS the
    target's case variant already resolves to the existing source, so
    ``os.path.exists`` is True and ``samefile`` still catches the collision.
    """
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except OSError:
        pass
    return (
        os.path.normcase(os.path.realpath(a))
        == os.path.normcase(os.path.realpath(b))
    )


def dedupe_rolling_captions(segments: list[dict]) -> list[dict]:
    """Strip YouTube's rolling-auto-caption overlap from parsed cues.

    YouTube's automatic-caption VTT shows captions as a rolling window: the
    tail of one cue reappears verbatim as the head of the next (e.g. cue A
    ends "...to the show today", cue B starts "to the show today we will").
    Left alone, converting such a file straight to text (or any other
    format) prints every overlapping word twice. This trims, from each
    cue's text, the longest run of leading words that exactly matches the
    previous (already-trimmed) cue's trailing words. A cue whose words are
    entirely consumed by the overlap is dropped (it added nothing new).

    Comparison is case-insensitive; matching is a contiguous word sequence,
    not a bag-of-words, so ordinary manually-authored subtitles -- which
    don't have this rolling-window artifact -- pass through unchanged
    (a false match would require two consecutive cues to repeat the exact
    same multi-word phrase across their boundary, which real dialogue
    essentially never does). Only feed this genuinely auto-generated
    captions; a manual/creator-provided track should skip it.
    """
    cleaned: list[dict] = []
    prev_words: list[str] = []
    previous_end = 0.0
    for seg in segments:
        # Rolling cues overlap or abut, allowing a little timestamp rounding.
        # After a pause the same words may be a new answer.
        start, end = _cue_bounds(seg.get("start"), seg.get("end"))
        if start > previous_end + 0.25:
            prev_words = []
        previous_end = end
        # normalize_text maps a null text to "" (str(None) was the word "None").
        words = _normalize_text(seg.get("text")).split()
        overlap = _prefix_suffix_overlap(prev_words, words)
        prev_words = words
        kept = words[overlap:]
        if not kept:
            continue
        new_seg = dict(seg)
        new_seg["text"] = " ".join(kept)
        cleaned.append(new_seg)
    return cleaned


def _prefix_suffix_overlap(prev: list[str], cur: list[str]) -> int:
    """Longest k such that ``prev[-k:] == cur[:k]`` (case-insensitive)."""
    if not prev or not cur:
        return 0
    max_k = min(len(prev), len(cur))
    prev_lower = [w.lower() for w in prev[-max_k:]]
    cur_lower = [w.lower() for w in cur[:max_k]]
    for k in range(max_k, 0, -1):
        if prev_lower[len(prev_lower) - k:] == cur_lower[:k]:
            return k
    return 0


def convert_file(
    in_path: str, out_format: str, out_path: str | None = None,
    *, segments: list[dict] | None = None, overwrite: bool | None = None,
    ownership: dict[str, os.stat_result] | None = None,
) -> str:
    """Convert *in_path* to *out_format*, writing beside the input by default.

    Parses *in_path* into segments (the faster-whisper JSON middle format) then
    emits *out_format* via the matching ``core.writers`` text writer. Returns
    the path written. When *out_path* is None the output is written next to the
    input with the new extension; if that would overwrite the input itself
    (e.g. re-emitting an .srt as .srt in place) the path is suffixed with
    ``.converted`` to avoid clobbering the source. When that default target
    already exists it is kept and the output goes to ``name (1).ext`` (the
    first free name) unless *overwrite* is True. Automatically chosen names
    are installed without replacing existing files; a same-input fallback is also
    automatic. An explicit different *out_path* is the caller's choice when
    *overwrite* is omitted or True; passing ``overwrite=False`` installs it
    exclusively without replacing an existing file.
    Complete bytes are staged beside the target before publication. Existing
    targets survive failed writes. On POSIX filesystems without hard links,
    automatic output uses exclusive copying; a failed copy can leave a new
    partial file, which is retained rather than risking another writer's output.

    *segments*, when given, is used as-is instead of re-parsing *in_path* --
    lets a caller parse once (optionally running it through
    :func:`dedupe_rolling_captions` first) and reuse the result across
    several output formats.

    Raises :class:`ConvertError` for an unknown target format or a parse
    failure, and lets the writer's own ``OSError`` surface on a write failure.
    """
    fmt = (out_format or "").lower().lstrip(".")
    targets = convert_targets()
    if fmt not in targets:
        raise ConvertError(
            f"Unknown output format {out_format!r}. "
            f"Choose one of: {', '.join(targets)}."
        )

    if segments is None:
        # Plain text historically omits structural tier labels.
        if fmt == "audacity":
            with track_skipped_entries() as skipped:
                segments = parse_to_segments(in_path, keep_lines=True, regions=True)
            if skipped.count:
                raise ConvertError("Invalid label timing.")
        else:
            segments = parse_to_segments(in_path, keep_lines=True, tier_names=fmt != "txt")
    if not segments:
        # Emitting nothing would replace an existing target with an empty
        # shell (an existing .vtt became the 7-byte "WEBVTT\n") and report
        # success.
        raise ConvertError(
            f"{os.path.basename(in_path)} has no subtitle cues to convert."
        )

    target = out_path or _default_out_path(in_path, fmt)
    automatic = out_path is None
    if _same_file(target, in_path):
        base, ext = os.path.splitext(target)
        target = f"{base}.converted{ext}"
        automatic = True

    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)

    if fmt == "audacity":
        def field(value: object) -> str:
            return " ".join(str(value or "").replace("\t", " ").splitlines()).strip()

        labels = []
        for row in segments:
            try:
                start, end = (float(row[key]) for key in ("start", "end"))
                if not 0 <= start < end < float("inf") or round(start, 3) >= round(end, 3):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ConvertError("Invalid label timing.") from exc
            speaker = field(row.get("speaker"))
            prefix = f"[[{speaker}]] " if speaker else ""
            labels.append(f"{start:.3f}\t{end:.3f}\t{prefix}{field(row.get('text'))}\n")
        payload = "".join(labels).encode("utf-8")
    elif fmt == _SMTV_DOCX:
        # No language metadata survives a generic transcript file, so this
        # is filled the same way the writer treats "no language detected"
        # (neutral cue labels; see core.writers.smtv_docx_writer). work_title
        # mirrors the transcription pipeline's own convention (source stem).
        from .writers import smtv_docx_writer

        payload = smtv_docx_writer.write_bytes(
            segments, in_path, language="", work_title=Path(in_path).stem
        )
    else:
        # No media file is known here: do not invent a media link or title.
        body = _writers.get_writer(fmt)(segments, "")
        if fmt == "json" and any(isinstance(seg, dict) and "split_boundary" in seg for seg in segments):
            # The general writer's preserve_metadata option would also pass
            # through private fields and unvalidated word data. Keep its
            # normal sanitization and check edges against the emitted text.
            cues = json.loads(body)
            for index, seg in enumerate(s for s in segments if isinstance(s, dict)):
                if "split_boundary" in seg:
                    _copy_split_boundary(seg, cues, index)
            body = json.dumps(cues, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        # Preserve the writers' UTF-8 bytes and LF line endings on every OS.
        payload = body.encode("utf-8")
    if overwrite is False or (overwrite is None and automatic):
        if ownership is not None:
            return _publish_new_output(target, payload, ownership=ownership)
        return _publish_new_output(target, payload)
    _replace_atomically(target, payload)
    return target


_IS_WINDOWS = os.name == "nt"
_LINK_UNAVAILABLE = {errno.EPERM, errno.EXDEV, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}


_DISK_FULL = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}


def _retire_unchanged(path: str, owned: os.stat_result, digest: bytes | None = None) -> None:
    """Recheck the entry away from its public name before deleting it.

    If another writer replaced the file during the rename, put that entry
    back without clobbering a further arrival. Never sweep the private folder
    recursively: it may now hold the only copy of someone else's work.
    """
    folder = tempfile.mkdtemp(prefix=".hold-", dir=os.path.dirname(os.path.abspath(path)))
    held = os.path.join(folder, "file")
    try:
        os.rename(path, held)
        if (settled_stat(held, owned) is not None
                and (digest is None or _copied_output_matches(held, owned, digest))):
            os.unlink(held)
        else:
            if not _install_new_output(held, path):
                os.unlink(held)
    finally:
        try:
            os.rmdir(folder)
        except OSError:
            logger.warning("Could not clear the holding folder. Check %s for a recovered file.", held)


# How long a finished file may stay held by another program before a move gives up.
_HELD_FILE_SECONDS = 5.0


def _held_elsewhere(error: OSError) -> bool:
    """Windows refused a move because of an open file: access denied, sharing or lock violation."""
    return _IS_WINDOWS and getattr(error, "winerror", None) in {5, 32, 33}


def _wait_out_scanner(action: Callable[[], None]) -> None:
    """Run a move or delete, again and again while another program holds the file.

    A virus scanner or a sync program opens every new file for a moment, and Windows
    refuses to rename or delete an open file. The last refusal is raised.
    """
    deadline = time.monotonic() + _HELD_FILE_SECONDS
    while True:
        try:
            return action()
        except PermissionError as error:
            if not _held_elsewhere(error) or time.monotonic() >= deadline:
                raise
        time.sleep(0.1)


def _remove_staging(path: str) -> None:
    try:
        _wait_out_scanner(lambda: os.unlink(path))
    except OSError:
        pass


# --- Reservations of output names ------------------------------------------
#
# An export reserves each name with a hidden ``.wts-<key>.claim`` file until the set is
# finished. A crash or a power cut leaves the reservation behind, and the name would be
# skipped forever. So the writer keeps the file open (and locked where locks are advisory)
# and notes who it is. Another run removes a reservation only when all of this holds: it was
# made on this computer, its process is gone, and nothing holds the file any more.
# Everything else, such as a reservation from another computer on a shared folder or from an
# older version of the app, stays.
_MAX_CLAIM_BYTES = 1024
# Private file names promised to the reservations of this process, by marker path.
_promised_parts: dict[str, str] = {}


def _staging_token(target: str) -> str:
    """The name part for the private file of *target*: what its reservation recorded, once, or a new one."""
    from core.paths import output_claim_path

    return _promised_parts.pop(output_claim_path(target), None) or uuid.uuid4().hex


@functools.lru_cache(maxsize=1)
def _machine_key() -> str:
    """A one-way mark of this computer, or "" when it cannot be told from others."""
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                # A copied system disk keeps the GUID, but not the computer name.
                identity = f"{winreg.QueryValueEx(key, 'MachineGuid')[0]}|{os.environ.get('COMPUTERNAME', '')}"
        elif sys.platform == "darwin":
            import ctypes

            raw = (ctypes.c_ubyte * 16)()
            no_wait = (ctypes.c_long * 2)(0, 0)
            if ctypes.CDLL(None).gethostuuid(raw, no_wait) != 0:
                return ""
            identity = bytes(raw).hex()
        else:
            with open("/etc/machine-id", encoding="ascii") as stream:
                machine = stream.read().strip()
            if not re.fullmatch(r"[0-9a-f]{32}", machine):
                return ""
            identity = f"{machine}|{os.uname().nodename}"
    except (OSError, AttributeError, ValueError):
        return ""
    return hashlib.blake2b(identity.encode("utf-8", "surrogatepass"), key=b"wts output claim", digest_size=16).hexdigest()


def _process_started(pid: int) -> float:
    """Start time of a process; 0.0 when it is unknown. Raises LookupError when there is no such process."""
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError:
        return 0.0
    try:
        return float(psutil.Process(pid).create_time())
    except psutil.NoSuchProcess:
        raise LookupError(pid) from None
    except Exception:  # noqa: BLE001 - refused or unreadable: unknown, so it counts as running
        return 0.0


def _hold_claim(fd: int) -> bool:
    """Hold *fd* for this process. Windows already refuses to delete a file that is open."""
    if sys.platform == "win32":
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class OutputClaim:
    """One reservation of this process. ``part`` names the private file of its export."""

    def __init__(self, marker: str, fd: int) -> None:
        self.marker = marker
        self.part = uuid.uuid4().hex
        self._fd = fd

    def record_owner(self) -> None:
        """Note who holds the reservation, so that a later run can tell when it is abandoned."""
        try:
            machine = _machine_key()
            started = _process_started(os.getpid())
            if not machine or started <= 0 or not _hold_claim(self._fd):
                return
            record = {"machine": machine, "pid": os.getpid(), "started": started, "part": self.part}
            os.write(self._fd, json.dumps(record).encode("ascii"))
            _promised_parts[self.marker] = self.part
            os.fsync(self._fd)  # a power cut must not leave it empty
        except (OSError, LookupError):
            logger.debug("Could not describe an output reservation", exc_info=True)

    def close(self) -> None:
        """Let go of the file and leave it where it is."""
        _promised_parts.pop(self.marker, None)
        fd, self._fd = self._fd, -1
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass

    def release(self) -> None:
        if sys.platform == "win32":
            self.close()
        try:
            os.unlink(self.marker)
        except OSError:
            pass
        finally:
            self.close()


def _abandoned_part(raw: bytes) -> str | None:
    """The private file name in the record of a dead writer of this computer, else None."""
    try:
        record = json.loads(raw)
        machine, pid, started, part = (record[name] for name in ("machine", "pid", "started", "part"))
        pid, started = int(pid), float(started)
        if not machine or machine != _machine_key() or pid <= 0 or started <= 0:
            return None
        if not isinstance(part, str) or not re.fullmatch(r"[0-9a-f]{32}", part):
            return None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    try:
        now = _process_started(pid)
    except LookupError:
        return part
    # The same number with another start time is a different process.
    return part if now > 0 and abs(now - started) >= 2.0 else None


def reclaim_output_name(marker: str) -> bool:
    """Remove a reservation whose writer is certainly gone, with its unfinished private file."""
    try:
        fd = os.open(marker, os.O_RDWR | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return False
    try:
        held = os.fstat(fd)
        if not stat.S_ISREG(held.st_mode) or held.st_size > _MAX_CLAIM_BYTES:
            return False
        part = _abandoned_part(os.read(fd, _MAX_CLAIM_BYTES))
        if part is None or not _hold_claim(fd):
            return False
        if sys.platform == "win32":
            os.close(fd)
            fd = -1
        else:
            # Another run may have removed this one and reserved the name again.
            current = os.lstat(marker)
            if (current.st_dev, current.st_ino) != (held.st_dev, held.st_ino):
                return False
        os.unlink(marker)
    except OSError:
        return False
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        leftover = os.path.join(os.path.dirname(marker), f".convert-{part}.part")
        if stat.S_ISREG(os.lstat(leftover).st_mode):
            os.unlink(leftover)
    except OSError:
        pass
    return True


def _stage_output(target: str, payload: bytes) -> str:
    return _stage_output_chunks(target, (payload,))


def _stage_output_chunks(target: str, payload: Iterable[bytes]) -> str:
    tmp = windows_io_path(os.path.join(
        os.path.dirname(os.path.abspath(target)), f".convert-{_staging_token(target)}.part",
    ))
    created = False
    try:
        from core import _checkpoint
        with open(tmp, "xb") as stream:
            created = True
            for chunk in payload:
                stream.write(chunk)
            _checkpoint._flush_to_disk(stream)
        return tmp
    except BaseException:
        if created:
            _remove_staging(tmp)
        raise


def _copied_output_matches(path: str, owned: os.stat_result, expected: bytes) -> bool:
    from .paths import keeps_file_identity

    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return False
    except OSError as error:
        if error.errno == errno.ELOOP:
            return False
        raise
    with os.fdopen(fd, "rb") as stream:
        current = os.fstat(stream.fileno())
        if not stat.S_ISREG(current.st_mode):
            return False
        same_id = (current.st_dev, current.st_ino) == (owned.st_dev, owned.st_ino)
        # A share may derive the ID from the name and give two for one Persian or
        # accented name. There the size and the whole content decide.
        if not same_id and keeps_file_identity(path):
            return False
        if current.st_size != owned.st_size:
            return False
        # A file may grow during verification. Never chase a moving EOF,
        # especially when the viewer is waiting to acknowledge delivery.
        remaining = current.st_size
        digest = hashlib.sha256()
        while remaining:
            chunk = stream.read(min(remaining, 1 << 20))
            if not chunk:
                return False
            digest.update(chunk)
            remaining -= len(chunk)
        if stream.read(1) or digest.digest() != expected:
            return False
    # A sync client may have replaced the pathname during the read.
    # An open descriptor still returns all the old bytes in that case.
    try:
        final = os.lstat(path)
    except FileNotFoundError:
        return False
    return (
        stat.S_ISREG(final.st_mode) and (os.path.samestat(current, final) or not keeps_file_identity(path))
        and final.st_size == current.st_size and final.st_mtime_ns == current.st_mtime_ns
    )


def _copy_new_output(staged: str, target: str) -> os.stat_result:
    """Keep the source available for retry, even if a competing writer wins."""
    from core._checkpoint import _flush_to_disk, _strict_sync
    from core.paths import publish_new_file

    digest = hashlib.sha256()
    with open(staged, "rb") as source:
        # On POSIX an interrupted direct copy leaves a plausible transcript
        # under its final name. Copy privately on the destination volume, then
        # publish with an exclusive rename. Windows only reaches this fallback
        # when a scanner has already prevented a rename.
        private = os.name == "posix"
        path = (os.path.join(os.path.dirname(target), f".convert-{uuid.uuid4().hex}.part")
                if private else target)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o666)
        created = None
        try:
            with os.fdopen(fd, "wb") as output:
                if private:
                    created = os.fstat(fd)
                try:
                    for chunk in iter(lambda: source.read(1 << 20), b""):
                        output.write(chunk)
                        digest.update(chunk)
                    if private:
                        _flush_to_disk(output)
                finally:
                    if private:  # On exFAT a file gets its ID with its first bytes.
                        created = os.fstat(fd)
                if created is not None:
                    if not os.path.samestat(os.lstat(path), created) and settled_stat(path, created) is None:
                        raise OSError(errno.EIO, "Temporary output changed during the copy", path)
                    publish_new_file(Path(path), Path(target))
                    private = False
                _strict_sync(output)
                owned = os.fstat(output.fileno())
        finally:
            if private and created is not None:
                try:
                    current = os.lstat(path)
                    if os.path.samestat(current, created):
                        try:
                            _retire_unchanged(path, current)
                        except OSError as error:
                            if error.errno not in _DISK_FULL or not os.path.samestat(os.lstat(path), created):
                                raise
                            os.unlink(path)  # No room for the holding folder; this name is ours alone.
                except OSError:
                    logger.warning("Could not retire temporary output", exc_info=True)
    owned = _settled(target, owned)
    if not _copied_output_matches(target, owned, digest.digest()):
        raise FileExistsError(target)
    return _settled(target, owned)


def _settled(path: str, owned: os.stat_result) -> os.stat_result:
    """The stamp that recognizes *path* later. A file already replaced keeps the old one, which no longer matches."""
    try:
        return settled_stat(path, owned) or owned
    except OSError:
        return owned  # Published already: only a later check may report it.


def _install_new_output(
    staged: str, target: str, *, ownership: dict[str, os.stat_result] | None = None,
) -> bool:
    """Install without replacing anything. Return whether staging was moved."""
    stamp = os.stat(staged, follow_symlinks=False) if ownership is not None else None
    moved = _IS_WINDOWS
    if _IS_WINDOWS:
        try:
            # Unlike POSIX rename, Windows rename always refuses an existing target.
            _wait_out_scanner(lambda: os.rename(staged, target))
        except PermissionError as error:
            # Held for longer. The finished bytes can still be read, so save them as a
            # new file rather than lose them, unless the disk has no room for both.
            folder = os.path.dirname(os.path.abspath(target))
            if not _held_elsewhere(error) or shutil.disk_usage(folder).free <= os.path.getsize(staged):
                raise
            stamp = _copy_new_output(staged, target)
            moved = False
    else:
        try:
            os.link(staged, target)
        except OSError as error:
            if error.errno not in _LINK_UNAVAILABLE:
                raise
            stamp = _copy_new_output(staged, target)
    if ownership is not None and stamp is not None:
        ownership[target] = _settled(target, stamp)
    return moved


def _publish_new_output(
    path: str, payload: bytes, *, ownership: dict[str, os.stat_result] | None = None,
) -> str:
    staged = _stage_output(path, payload)
    try:
        return _publish_staged_output(staged, path, ownership=ownership)
    except PermissionError:
        _remove_staging(staged)  # Unlike a download, this can be made again at once.
        raise


def _publish_staged_output(
    staged: str, path: str, *, ownership: dict[str, os.stat_result] | None = None,
    require_atomic: bool = False, before_publish: Callable[[], None] | None = None,
) -> str:
    """Publish the complete private file *staged* as *path*, or as the first free ``name (N).ext``.

    Nothing that exists is replaced, not even a name created after it was checked. The staging
    file is consumed: moved onto the public name or removed. Only when Windows refuses the
    move for good does the finished file stay where it is.
    With require_atomic, never copy bytes into a name visible to a watcher.
    """
    moved = kept = False
    root, ext = os.path.splitext(path)

    def numbered(number: int) -> str:
        excess = name_excess(f"{root} ({number}){ext}")
        stem = os.path.splitext(shorten_stem(path, excess))[0]
        return f"{stem} ({number}){ext}"

    target, number, collisions = path, 0, 0
    try:
        while True:
            if os.path.lexists(target):
                number += 1
                target = numbered(number)
                continue
            try:
                if require_atomic:
                    from .paths import publish_new_file

                    stamp = os.lstat(staged) if ownership is not None else None
                    public = Path(windows_io_path(target))
                    def publish() -> None:
                        if before_publish:
                            before_publish()
                        publish_new_file(Path(staged), public)

                    _wait_out_scanner(publish)
                    moved = True
                    if ownership is not None and stamp is not None:
                        ownership[target] = _settled(target, stamp)
                elif ownership is None:
                    moved = _install_new_output(staged, target)
                else:
                    moved = _install_new_output(staged, target, ownership=ownership)
                return target
            except FileExistsError:
                collisions += 1
                if collisions >= 16:
                    raise ConvertError("Conversion output kept changing; try a different output folder.")
                number += 1
                target = numbered(number)
            except PermissionError:
                kept = _IS_WINDOWS  # The file is finished; only its move was refused.
                raise
    finally:
        if not moved and not kept:
            _remove_staging(staged)


def _replace_atomically(target: str, payload: bytes, *,
                        approved: os.stat_result | None = None) -> str:
    """Replace an explicitly chosen output with complete staged bytes."""
    from .paths import input_stamp
    from .verified_download import replace_with_retry

    def check_target() -> None:
        if approved is not None and input_stamp(os.stat(target)) != input_stamp(approved):
            raise FileExistsError(target)

    staged = _stage_output(target, payload)
    moved = False
    try:
        # A virus scanner or a player may hold the old file for a moment.
        try:
            replace_with_retry(Path(staged), Path(target), attempts=10, delay=0.1,
                               check_cancel=check_target)
        except (FileExistsError, FileNotFoundError):
            if approved is None:
                raise
            target = _publish_staged_output(staged, target)
        moved = True
        return target
    finally:
        if not moved:
            _remove_staging(staged)

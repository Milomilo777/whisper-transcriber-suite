"""Heuristic hallucination detection for Whisper output.

Three independent signals; any one is enough to flag a segment:

  * Bag-of-Hallucinations (BoH) — a curated list of phrases Whisper
    emits during silence or low-SNR audio (e.g. ``"Thanks for watching"``
    YouTube boilerplate that leaked in from the training set, ``"[Music]"``
    annotations, lone ``"."`` / ``"..."`` punctuation). Reference:
    arXiv 2501.11378.
  * Repetition — a token or short n-gram that repeats N+ times in a
    row inside a single segment (``"the the the the"``,
    ``"Thanks Thanks Thanks!"``). The classic Whisper long-silence
    loop pattern.
  * VAD disagreement — a segment whose ``[start, end]`` doesn't overlap
    any speech interval returned by the VAD pass. Caller-supplied;
    skipped when ``vad_segments`` is None.

When :func:`annotate_segments` flags a segment, it sets
``seg["suspect"] = True`` and ``seg["suspect_reason"] = "<which>"``
so writers + the viewer can surface the warning without re-running
detection.
"""
from __future__ import annotations

import logging
import math
import re
import unicodedata
from typing import Any, Iterable

from .loop_guard import repeat_words

logger = logging.getLogger(__name__)


# Zero-width spaces/joiners, LRM/RLM, the Arabic letter mark, bidi embeddings, overrides
# and isolates, word joiner, BOM: deleted before the bag match, the same marks
# core/completeness.py deletes before its blank-text test -- the app wraps RTL subtitle
# lines in RLM (core/burn_subs.py), so a hallucination phrase can arrive wrapped in
# marks that carry no words.
_INVISIBLE = dict.fromkeys([
    *range(0x200B, 0x2010), *range(0x202A, 0x202F), 0x2060, *range(0x2066, 0x206A),
    0x061C, 0xFEFF,
])


def _normalize(text: str) -> str:
    """Lower-case + collapse internal whitespace + strip ends.

    Invisible zero-width and bidi control marks are deleted first so a
    phrase wrapped in them still matches; a segment holding only marks
    normalizes to "" and matches nothing.
    """
    return re.sub(r"\s+", " ", (text or "").translate(_INVISIBLE)).strip().lower()


_BAG_OF_HALLUCINATIONS: tuple[str, ...] = (
    "thanks for watching",
    "thanks for watching!",
    "thanks for watching.",
    "thank you for watching",
    "thank you for watching.",
    "thank you for watching!",
    "thank you very much",
    "thank you so much",
    "thank you",
    "subscribe to my channel",
    "subscribe to the channel",
    "please subscribe",
    "like and subscribe",
    "don't forget to subscribe",
    "subtitles by",
    "subtitles by the amara.org community",
    "transcription by",
    "translation by",
    "music",
    "[music]",
    "(music)",
    "♪",
    "♪♪",
    "♪♪♪",
    "(silence)",
    "[silence]",
    "you",
    ".",
    "..",
    "...",
    "....",
    "bye",
    "bye bye",
    "okay",
    "ok",
    "hmm",
    "uh",
    "um",
)


_BOH_NORMALIZED: frozenset[str] = frozenset(
    _normalize(p) for p in _BAG_OF_HALLUCINATIONS
)


def detect_boh(text: str) -> bool:
    """Return True when the trimmed segment text matches a known
    hallucination phrase verbatim.

    Match is whole-segment (after :func:`_normalize`) so a legitimate
    "thanks for watching the video tonight" inside a longer sentence
    is not flagged.
    """
    return _normalize(text) in _BOH_NORMALIZED


def detect_repetition(text: str, *, min_repeats: int = 3) -> bool:
    """True when one token or short n-gram repeats ``min_repeats`` times in a row.

    Scans 1-/2-/3-gram windows. Longer n-grams are skipped because the
    false-positive rate grows fast (a song chorus or a list reading
    like "yes yes yes" can look like a hallucination otherwise).
    """
    if not text or min_repeats < 2:
        return False
    # A stretched digit or letter can be one token, even in a long number.
    if re.search(r"([^\W_])\1{31,}", text):
        return True
    # Words keep their vowel signs: \w cuts Indic words at every mark, into "repeats".
    tokens = list(repeat_words(text))
    if len(tokens) < min_repeats:
        return False

    streak = 1
    for i in range(1, len(tokens)):
        if tokens[i] == tokens[i - 1]:
            streak += 1
            if streak >= min_repeats:
                return True
        else:
            streak = 1

    for n in (2, 3):
        if len(tokens) < n * min_repeats:
            continue
        for i in range(len(tokens) - n * min_repeats + 1):
            window = tokens[i:i + n]
            ok = True
            for r in range(1, min_repeats):
                if tokens[i + n * r:i + n * (r + 1)] != window:
                    ok = False
                    break
            if ok:
                return True
    return False


def detect_vad_disagreement(
    seg: dict[str, Any],
    vad_segments: Iterable[tuple[float, float]] | None,
) -> bool:
    """True when the segment lies entirely in a VAD-silence gap.

    ``vad_segments`` is the list of ``(start, end)`` speech intervals
    the VAD pass returned. A whisper-emitted segment that does not
    overlap any of them — yet still produced text — is a strong
    hallucination signature.

    Returns False when ``vad_segments`` is ``None`` so this signal
    becomes a no-op when the caller hasn't captured the VAD output.
    """
    if not vad_segments:
        return False
    try:
        s = float(seg.get("start", 0.0))
        e = float(seg.get("end", s))
    except (TypeError, ValueError, OverflowError):
        # A malformed backend payload (None / "" / unparseable timestamp)
        # gives no evidence of disagreement; one bad segment must not
        # abort annotation of all the others.
        return False
    if not (math.isfinite(s) and math.isfinite(e)):
        # NaN / +-inf compare false against every interval, which would
        # turn a garbage timestamp into a "disagreement"; only a finite
        # interval can establish one.
        return False
    for interval in vad_segments:
        try:
            vs, ve = interval
            vs = float(vs)
            ve = float(ve)
        except (TypeError, ValueError, OverflowError):
            # A malformed interval (None, a non-numeric pair, a
            # wrong-length tuple) carries no evidence of speech; skip it
            # so one bad entry cannot abort annotation of the others.
            continue
        if not (math.isfinite(vs) and math.isfinite(ve)):
            continue
        if e >= vs and s <= ve:
            return False
    return True


def _entry(text: str) -> str:
    text = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    left, right = 0, len(text)
    while left < right and (text[left] == " " or unicodedata.category(text[left])[0] == "P"):
        left += 1
    while right > left and (text[right-1] == " " or unicodedata.category(text[right-1])[0] == "P"):
        right -= 1
    return text[left:right]


_EchoSpan = tuple[tuple[float | None, str, float], ...]


def hint_echo(row: dict[str, Any], hints: str, raw_words: Any = None) -> _EchoSpan:
    """Review only an ordered list whose lexical scores map to the exact tail."""
    text = row.get("text")
    words = row.get("words")
    if not isinstance(text, str) or not isinstance(words, list):
        return ()
    if raw_words is not None and len(raw_words) != len(words):
        return ()
    expected = [_entry(s) for s in hints.split(",")]
    if len(expected) < 4 or not all(expected):
        return ()
    starts = [0] + [m.end() for m in re.finditer(r"[.!?。！？؟।۔]+", text)]
    for start in starts:
        entries = [_entry(s) for s in re.split("[,،，、;؛；]", text[start:])]
        if (entries != expected[:len(entries)] or len(set(entries)) < 4
                or sum(c.isalpha() for entry in entries for c in entry) < 20):
            continue
        span: list[tuple[float | None, str, float]] = []
        end = len(text.rstrip())
        for index, word in enumerate(reversed(words), 1):
            token = word.get("word") if isinstance(word, dict) else None
            if not isinstance(token, str) or not token.strip() or not text.endswith(token.strip(), 0, end):
                return ()
            end -= len(token.strip())
            if end < start:
                if end + len(token.strip()) > start:
                    return ()
            elif any(c.isalnum() for c in token):
                # The ordinary payload substitutes 0.0 for an absent score.
                if raw_words is not None:
                    raw = getattr(raw_words[-index], "probability", None)
                    if raw is None or isinstance(raw, bool):
                        return ()
                score = word.get("probability")
                if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 1:
                    return ()
                span.append((word.get("start"), token, score))
            while end > 0 and text[end-1].isspace():
                end -= 1
        if end == 0 and span and math.fsum(item[2] for item in span) < .60 * len(span):
            return tuple(span)
        return ()
    return ()


class HintCapture:
    """One fresh decode. Any ambiguous admission disables review until the job ends."""

    def __init__(self) -> None:
        self.hints: str | None = None
        self._matches: set[_EchoSpan] = set()

    def observe(self, hints: str | None) -> None:
        if not hints or (self.hints is not None and hints != self.hints):
            self.clear()
        else:
            self.hints = hints

    def clear(self) -> None:
        self.hints = ""
        self._matches.clear()

    def consider(self, row: dict[str, Any], raw_words: Any = None) -> None:
        # Decide before alignment and corrections can replace words or scores.
        if self.hints and (span := hint_echo(row, self.hints, raw_words)):
            self._matches.add(span)

    def mark(self, rows: list[dict[str, Any]]) -> None:
        if not self._matches or not self.hints:
            return
        # A pause can split off the introduction. Follow only the original scored words.
        for row in rows:
            if (not row.get("suspect") and not row.get("suspect_reason")
                    and hint_echo(row, self.hints) in self._matches):
                row.update(suspect=True, suspect_reason="hint-echo")


def annotate_segments(
    segments: list[dict[str, Any]],
    *,
    vad_segments: Iterable[tuple[float, float]] | None = None,
) -> int:
    """Tag each suspect segment with ``suspect=True`` + ``suspect_reason``.

    Already-flagged segments are left alone so a downstream re-run is
    idempotent. Returns the number of newly flagged segments.
    """
    flagged = 0
    vad_list = list(vad_segments) if vad_segments else None
    # Four consecutive copies of a two- or three-line cycle. Include
    # already marked lines in the pattern, preserving their original reason.
    recent: list[str] = []
    for i, seg in enumerate(segments):
        raw = seg.get("text")
        recent.append(raw.strip().casefold() if isinstance(raw, str) else "")
        recent = recent[-12:]
        for width in (2, 3):
            cycle = recent[-width:]
            if (len(recent) >= 4 * width and all(cycle) and len(set(cycle)) > 1
                    and recent[-4 * width:] == cycle * 4):
                for line in segments[i + 1 - 4 * width:i + 1]:
                    if not line.get("suspect"):
                        line.update(suspect=True, suspect_reason="repetition")
                        flagged += 1
        if seg.get("suspect"):
            continue
        raw_text = seg.get("text")
        if not isinstance(raw_text, str):
            # Non-string text (None, a number from a malformed
            # backend payload) carries no words to judge -- skip it
            # rather than crashing on .strip() below.
            continue
        text = raw_text.strip()
        if not text:
            continue
        reason: str | None = None
        if detect_boh(text):
            reason = "bag-of-hallucinations"
        elif detect_repetition(text):
            reason = "repetition"
        elif detect_vad_disagreement(seg, vad_list):
            reason = "vad-disagreement"
        if reason:
            seg["suspect"] = True
            seg["suspect_reason"] = reason
            flagged += 1
    return flagged

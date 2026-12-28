"""Rescue speech that Whisper dropped: collapsed windows and silent-looking gaps (ADR 0017).

Whisper sometimes ends a 30-second window after a couple of words: the segment then spans the whole
window ("0:00 -> 0:30  two words") and the rest of its speech is gone. Measured on a real Persian
phone call with large-v3 on a CPU: the same two words in every setting tried (VAD on or off, previous
text as a prompt or not, one temperature). Reading that stretch again in pieces of at most 15 seconds,
cut at the quietest points, gave 47 words; 10-second pieces and very short pieces invited invented
text ("music" repeated), so pieces are short but not tiny.

This module finds the suspect stretches in a finished transcript (a long segment with almost no
words, or a long gap between segments), checks that there is speech in them, reads them again
through a caller-supplied ``transcribe_piece`` function, and replaces the stretch only when the new
text is clearly longer and is not a repetition loop. Everything outside a replaced stretch stays
exactly as it was. The detection and the splice are pure (no model, no audio) and unit-tested; the
engine wiring lives in ``core.transcriber``.
"""
from __future__ import annotations

import math
from statistics import median
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .loop_guard import SUSPECT_REASON, repeat_tokens
from .text_metrics import count_cjk, count_words
from .writers.base import coerce_seconds

SAMPLE_RATE = 16000
#: A segment at least this long with fewer than :data:`MAX_UNITS_PER_S` words per second is suspect.
MIN_COLLAPSED_S = 20.0
MAX_UNITS_PER_S = 0.25
#: A gap between segments (or before the first / after the last) at least this long is suspect.
MIN_GAP_S = 15.0
#: Short interior gaps need four continuous seconds of voice beyond the usual padding.
MIN_INTERIOR_GAP_S = 5.0
#: The stretch is read again only when Silero VAD hears at least this much speech in it.
MIN_SPEECH_S = 8.0
#: Less speech than that in a gap is too little to read again safely, but from here on it is named in the
#: log. Counted without the 0.8 s of padding in each speech run: music and noise then give next to nothing.
MIN_NAMED_SPEECH_S = 2.0
RUN_PADDING_S = 0.8
MIN_RUN_S = 4.0 + RUN_PADDING_S
#: Pieces of the stretch: speech runs up to this long, grouped up to the same length.
PIECE_MAX_S = 15.0
#: Pieces shorter than this are joined to a neighbour (very short pieces invite invented text)
#: when the pause between them is at most MAX_JOIN_PAUSE_S; a lone piece under MIN_PIECE_KEEP_S is dropped.
PIECE_MIN_S = 3.0
MAX_JOIN_PAUSE_S = 2.0
MIN_PIECE_KEEP_S = 1.0
#: A stretch longer than this is not read again (a long gap is music or silence far more often).
MAX_SPAN_S = 600.0
#: A gap is filled only with at least this many words per second of heard speech.
MIN_GAP_UNITS_PER_SPEECH_S = 0.3
#: A rescue must add at least this many words and at least double the stretch's words.
MIN_GAINED_UNITS = 5
#: Upper bounds per file, so a long noisy recording cannot turn into a second full pass.
#: MAX_SPANS limits speech checks; collapsed text takes priority over speculative gaps, and a long
#: gap over a short one: in time order, the pauses of a slow reading used up the checks.
MAX_SPANS = 60
MAX_RESCUED_FRACTION = 0.3
#: ... but a short file may always have this much read again (one lost window of a phone call).
MIN_BUDGET_S = 120.0


@dataclass(frozen=True)
class Span:
    """A suspect stretch ``[start, end)`` seconds; ``first``/``last`` index the segments it replaces
    (``first == last`` for a gap: nothing is replaced, the new segments are inserted at ``first``)."""

    start: float
    end: float
    first: int
    last: int
    kind: str  # "collapsed" or "gap"


@dataclass
class Report:
    """What the rescue did, for the log."""

    found: int = 0
    rescued: list[tuple[float, float, int, int]] = field(default_factory=list)  # start, end, old, new words
    kept: list[tuple[float, float, str]] = field(default_factory=list)  # start, end, why the old text stayed

    def lines(self) -> list[str]:
        out = []
        for start, end, old, new in self.rescued:
            out.append(f"Read {_fmt(start)}-{_fmt(end)} again in shorter pieces: {old} -> {new} words")
        for start, end, why in self.kept:
            out.append(f"WARN: {_fmt(start)}-{_fmt(end)} may be missing speech ({why}); check it by ear")
        return out


def _fmt(seconds: float) -> str:
    m, s = divmod(int(max(0.0, seconds)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _units(segments: Iterable[dict[str, Any]]) -> int:
    # Standalone punctuation is a whitespace token in general statistics,
    # but it provides no evidence of recovered speech.
    total = 0
    for segment in segments:
        tokens = str(segment.get("text") or "").split()
        total += count_words(" ".join(t for t in tokens if any(ch.isalnum() for ch in t)))
    return total


def filtered_loop(segments: list[dict[str, Any]], duration: float) -> bool:
    """A marked loop dominates a short recording and leaves most of it unread."""
    return (bool(segments) and 0 < duration <= MIN_BUDGET_S
            and 2 * coerce_seconds(segments[-1].get("end"), duration) < duration
            and 2 * sum(s.get("suspect_reason") == SUSPECT_REASON for s in segments) > len(segments)
            # Only an anchor immediately followed by its marked copy may be unmarked.
            and all(s.get("suspect_reason") == SUSPECT_REASON or (
                i + 1 < len(segments) and segments[i + 1].get("suspect_reason") == SUSPECT_REASON
                and repeat_tokens(str(s.get("text"))) == repeat_tokens(str(segments[i + 1].get("text")))
            ) for i, s in enumerate(segments)))


def find_suspect_spans(segments: list[dict[str, Any]], duration: float, origin: float = 0.0,
                       audio_end: float | None = None) -> list[Span]:
    """The collapsed segments and long gaps of a finished transcript, in time order.

    ``segments`` are the transcript's dicts (``start``/``end``/``text``), sorted by start; a segment
    with an unusable time is skipped. ``duration`` is the media length (0 = unknown: no tail gap).
    """
    # Compare like scripts: a character rate must not make normal English look sparse.
    # Require five substantial cues for a median.
    rates: dict[bool, list[float]] = {True: [], False: []}
    shorter: dict[bool, list[float]] = {True: [], False: []}
    for seg in segments:
        start = coerce_seconds(seg.get("start"), float("nan"))
        end = coerce_seconds(seg.get("end"), float("nan"))
        text = str(seg.get("text") or "")
        if math.isfinite(start) and math.isfinite(end) and start >= 0 and end - start >= 4:
            units = count_words(text)
            if units:
                script = count_cjk(text) > units / 2
                shorter[script].append(units / (end - start))
                if end - start >= 8:
                    rates[script].append(units / (end - start))
    baselines = {script: median(values) for script, values in rates.items() if len(values) >= 5}
    # Short recordings may have only the merged cues above eight seconds.
    # Keep the five-cue minimum and use shorter peers only for long suspects.
    fallback = {script: median(values) for script, values in shorter.items()
                if script not in baselines and len(values) >= 5}
    # On a short selection several merged cues can depress even the median.
    # Only check below 0.55 units/s if a substantial same-script cue reaches
    # two units/s. A uniformly slow speaker should not trigger this check.
    sparse = {script for script, values in shorter.items() if 3 <= len(values) < 5 and max(values) >= 2}
    spans: list[Span] = []
    previous_end = origin
    for i, seg in enumerate(segments):
        start = coerce_seconds(seg.get("start"), float("nan"))
        end = coerce_seconds(seg.get("end"), float("nan"))
        if not (math.isfinite(start) and math.isfinite(end) and 0.0 <= start <= end):
            continue
        minimum = MIN_INTERIOR_GAP_S if previous_end > origin else MIN_GAP_S
        if start - previous_end >= minimum:
            spans.append(Span(previous_end, start, i, i, "gap"))
        length = end - start
        text = str(seg.get("text") or "")
        units = count_words(text)
        script = count_cjk(text) > units / 2
        baseline = baselines.get(script, 0.0)
        if not baseline and length >= MIN_COLLAPSED_S:
            baseline = fallback.get(script, 1.0 if script in sparse else 0.0)
        partial = length >= PIECE_MAX_S and units < length * baseline * 0.55
        if partial or (length >= MIN_COLLAPSED_S and units < length * MAX_UNITS_PER_S):
            spans.append(Span(start, end, i, i + 1, "collapsed"))
        previous_end = max(previous_end, end)
    # A decoded endpoint can confirm a short tail. Container duration alone
    # can include extra video frames or credits with no audio track.
    end = min(origin + duration, audio_end) if audio_end is not None else origin + duration
    minimum = MIN_INTERIOR_GAP_S if audio_end is not None and previous_end > origin else MIN_GAP_S
    if duration > 0 and end - previous_end >= minimum:
        spans.append(Span(previous_end, end, len(segments), len(segments), "gap"))
    return spans


def enough_speech(speech: list[tuple[float, float]], *, short_gap: bool, tail: bool = False) -> bool:
    """Use the same voice test on the vocal track and the original recording."""
    if tail:
        return _tail_voice(speech)
    if short_gap:
        return any(round((b - a) * SAMPLE_RATE) >= MIN_RUN_S * SAMPLE_RATE for a, b in speech)
    return sum(b - a for a, b in speech) >= MIN_SPEECH_S


def _tail_voice(speech: list[tuple[float, float]]) -> bool:
    """Ignore padding. Singing can leave brief, scattered hits rather than a single long run."""
    heard = sum(max(0.0, b - a - RUN_PADDING_S) for a, b in speech)
    if heard >= MIN_NAMED_SPEECH_S:
        return True
    # Instrumental music can give isolated hits at VAD window boundaries,
    # or a cluster at the start. Require both a phrase and distant evidence.
    if heard < 1 or len(speech) < 4:
        return False
    return (speech[-1][0] - speech[0][0] >= 2 * PIECE_MAX_S
            and any(c - b <= MAX_JOIN_PAUSE_S and b - a + d - c >= 2 * RUN_PADDING_S + 0.5
                    for (a, b), (c, d) in zip(speech, speech[1:])))


def group_pieces(speech: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Join speech runs (seconds, in order) into pieces of at most :data:`PIECE_MAX_S`, none shorter
    than :data:`PIECE_MIN_S` unless it is the only one."""
    runs: list[tuple[float, float]] = []
    for start, end in speech:
        if end <= start:
            continue
        # A run longer than a piece (no pause found in it) is cut into equal parts.
        parts = max(1, math.ceil((end - start) / PIECE_MAX_S - 1e-9))
        step = (end - start) / parts
        runs.extend((start + k * step, start + (k + 1) * step) for k in range(parts))
    pieces: list[list[float]] = []
    for start, end in runs:
        if pieces and end - pieces[-1][0] <= PIECE_MAX_S:
            pieces[-1][1] = end
        else:
            pieces.append([start, end])
    # A short piece joins a neighbour only when both stay within PIECE_MAX_S and the pause
    # between them is short; one that cannot join is kept if it holds a second of speech or more.
    merged: list[list[float]] = []
    for piece in pieces:
        if merged:
            last = merged[-1]
            short = piece[1] - piece[0] < PIECE_MIN_S or last[1] - last[0] < PIECE_MIN_S
            if short and piece[1] - last[0] <= PIECE_MAX_S and piece[0] - last[1] <= MAX_JOIN_PAUSE_S:
                last[1] = piece[1]
                continue
        merged.append(piece)
    return [(a, b) for a, b in merged if b - a >= MIN_PIECE_KEEP_S or len(merged) == 1]


def is_loop(segments: list[dict[str, Any]]) -> bool:
    """True when the new text is mostly one line said again and again (an invented-text loop)."""
    keys = [repeat_tokens(str(s.get("text") or "")) for s in segments]
    keys = [k for k in keys if k]
    if len(keys) <= 2:
        # A decoder can split a loop between cues. Require the entire
        # reading to repeat, so a stutter inside a sentence is harmless.
        words = tuple(word for key in keys for word in key)
        return any(len(words) >= 3 * n and words == words[:n] * (len(words) // n)
                   for n in (1, 2, 3))
    most = max(keys.count(k) for k in set(keys))
    return most >= 3 and most * 2 >= len(keys)


def accept(old: list[dict[str, Any]], new: list[dict[str, Any]], *, kind: str = "collapsed",
           speech_s: float = 0.0) -> tuple[bool, str]:
    """Whether ``new`` should replace ``old`` for a stretch, and why not when it should not.

    A gap (nothing there before) also needs :data:`MIN_GAP_UNITS_PER_SPEECH_S` words per second
    of heard speech: a few words over a long noisy stretch are more likely invented than lost.
    """
    old_units, new_units = _units(old), _units(new)
    original = repeat_tokens(" ".join(str(s.get("text") or "") for s in old))
    # Two equal lines are a gain only when one of them alone already is (a chorus, not a doubled line).
    repeated_pair = (len(new) == 2 and _units(new[:1]) < 2 * max(1, old_units) and repeat_tokens(str(new[0].get("text") or ""))
                     == repeat_tokens(str(new[1].get("text") or "")))
    if is_loop(new) or (original and (repeated_pair or repeat_tokens(
            " ".join(str(s.get("text") or "") for s in new)) == original * 2)):
        return False, "the second reading repeats itself"
    if new_units < MIN_GAINED_UNITS or new_units < 2 * max(1, old_units):
        return False, f"the second reading found only {new_units} words"
    if kind == "gap" and new_units < MIN_GAP_UNITS_PER_SPEECH_S * speech_s:
        return False, f"the second reading found only {new_units} words in {speech_s:.0f} s of sound"
    return True, ""


def splice(segments: list[dict[str, Any]], span: Span, new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``segments`` with ``segments[span.first:span.last]`` replaced by ``new`` (kept in time order)."""
    return segments[: span.first] + sorted(new, key=lambda s: float(s.get("start", 0.0))) + segments[span.last:]


class OriginalUnavailable(Exception):
    """Discard all pieces of a gap if its optional original recording changed."""


def rescue(
    segments: list[dict[str, Any]],
    duration: float,
    speech_in: Callable[[float, float], list[tuple[float, float]]],
    transcribe_piece: Callable[[float, float], list[dict[str, Any]]],
    cancelled: Callable[[], bool] = lambda: False,
    before_piece: Callable[[], None] = lambda: None,
    origin: float = 0.0,
    spans: list[Span] | None = None,
) -> tuple[list[dict[str, Any]], Report]:
    """Read the suspect stretches again; returns the new segment list and a report.

    ``speech_in(start, end)`` returns the speech runs inside a stretch (absolute seconds);
    ``transcribe_piece(start, end)`` returns segment dicts on the file's timeline. Spans are
    processed from the last to the first so earlier indexes stay valid. ``before_piece`` runs
    before each piece is read (the caller waits there while the job is paused).
    """
    report = Report()
    if spans is None:
        spans = find_suspect_spans(segments, duration, origin)
    report.found = len(spans)
    budget = max(MAX_RESCUED_FRACTION * duration, MIN_BUDGET_S) if duration > 0 else float("inf")
    used = 0.0
    # Check collapsed segments first, then rank confirmed speech for rereading.
    # Keep speech checks bounded while preventing early silence from consuming
    # every opportunity to recover a later collapsed window.
    chosen: list[tuple[Span, list[tuple[float, float]]]] = []
    candidates: list[tuple[Span, list[tuple[float, float]]]] = []
    checked = 0
    priority = sorted(spans, key=lambda span: (
        (False, span.start) if span.kind == "collapsed" else (True, span.start - span.end), span.first))
    for span in priority:
        if cancelled():
            break
        length = span.end - span.start
        # Checked before any audio is decoded: a long gap is not read into memory.
        if length > MAX_SPAN_S:
            if span.kind == "collapsed":
                report.kept.append((span.start, span.end, "too long to read again here"))
            continue
        if checked >= MAX_SPANS:
            report.kept.append((span.start, span.end, "the rescue speech-check limit was reached"))
            continue
        checked += 1
        speech = speech_in(span.start, span.end)
        tail = span.kind == "gap" and span.first == len(segments) and bool(segments)
        short_gap = span.kind == "gap" and length < MIN_GAP_S
        if not enough_speech(speech, short_gap=short_gap, tail=tail):
            if short_gap:
                continue
            heard = sum(max(0.0, b - a - RUN_PADDING_S) for a, b in speech)
            if span.kind == "gap" and heard >= MIN_NAMED_SPEECH_S:
                report.kept.append((span.start, span.end, f"about {heard:.0f} s of a voice was heard there"))
            continue  # otherwise music, silence or noise: nothing was lost
        candidates.append((span, speech))

    # Prefer stretches with the most voice per second and the fewest words already present.
    def priority_score(item: tuple[Span, list[tuple[float, float]]]) -> float:
        span, speech = item
        return (sum(b - a for a, b in speech) - _units(segments[span.first:span.last])) / (span.end - span.start)

    for span, speech in sorted(candidates, key=priority_score, reverse=True):
        length = sum(b - a for a, b in group_pieces(speech))
        if used + length > budget:
            report.kept.append((span.start, span.end, "too long for the remaining rescue budget"))
            continue
        used += length
        chosen.append((span, speech))
    # Priority changes evaluation order, not splice order: old indexes are
    # valid only while replacements run from the end of the original list.
    chosen.sort(key=lambda item: (item[0].first, item[0].start, item[0].last))
    result = list(segments)
    for span, speech in reversed(chosen):
        if cancelled():
            break
        new: list[dict[str, Any]] = []
        for start, end in group_pieces(speech):
            before_piece()
            if cancelled():
                break
            try:
                new.extend(s for s in transcribe_piece(start, end) if str(s.get("text") or "").strip())
            except OriginalUnavailable:
                new.clear()
                break
        if cancelled():
            break
        old = result[span.first:span.last]
        ok, why = accept(old, new, kind=span.kind, speech_s=sum(b - a for a, b in speech))
        if ok and span.kind == "gap":
            for s in new:  # nothing was there before: flag for review in the viewer
                s.setdefault("suspect", True)
                s.setdefault("suspect_reason", "read again: Whisper had skipped this stretch")
        if ok:
            report.rescued.append((span.start, span.end, _units(old), _units(new)))
            result = splice(result, span, new)
            if span.kind == "gap" and span.first == len(segments):
                # A good last cue can still hide a failed earlier piece.
                cursor = span.start
                for cue in sorted(new, key=lambda s: s["start"]) + [{"start": span.end, "end": span.end}]:
                    stop = float(cue["start"])
                    if stop - cursor >= MIN_INTERIOR_GAP_S and _tail_voice(
                            [(max(a, cursor), min(b, stop)) for a, b in speech if b > cursor and a < stop]):
                        report.kept.append((cursor, stop, "the second reading skipped part of the ending"))
                        break
                    cursor = max(cursor, float(cue["end"]))
        else:
            report.kept.append((span.start, span.end, why))
    report.rescued.reverse()
    report.kept.sort(key=lambda item: (item[0], item[1]))
    return result, report

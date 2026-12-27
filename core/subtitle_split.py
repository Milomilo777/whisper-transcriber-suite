"""Lossless cue division. Layout is a separate, optional display operation."""
from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass

from core import segment_ops, subtitle_qc as qc
from core.writers.base import karaoke_tokens, speaker_prefix

_SENTENCE = ".!?…。！？؟।"
_CLAUSE = ",;:،؛、，；："
_CLOSING = _SENTENCE + _CLAUSE + ")]}»”’」』】）ぁぃぅぇぉっゃゅょァィゥェォッャュョー"
_JOIN = "\u200c\u200d"
_NUMBER_SEPARATORS = ".,:،٫٬，．：'’＇"
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\U00020000-\U0003134f]")
# Timed Thai words can abut. Never cut after a leading vowel, and only
# start the next word on a consonant or leading vowel.
_THAI_EDGE = re.compile(r"[\u0e01-\u0e3a\u0e45-\u0e4e][\u0e01-\u0e2e\u0e40-\u0e44]")


@dataclass(frozen=True)
class SplitResult:
    segments: list[dict]
    changed: int
    estimated: int
    skipped: int
    language: str | None

    def wrapped(self) -> list[dict]:
        return [_wrap(row, self.language) for row in self.segments]


def _width(text: str, language: str | None) -> int:
    return qc.limits_for_language(language or ("zh" if _CJK.search(text) else None)).max_line_chars


def _safe(left: str, right: str) -> bool:
    return (left not in _JOIN and right not in _JOIN + _CLOSING
            and not unicodedata.category(right).startswith("M")
            and not "\U0001f3fb" <= right <= "\U0001f3ff")


def _wrap(row: dict, language: str | None) -> dict:
    text = row.get("text")
    if (not isinstance(text, str) or row.get("translation")
            or not 0 <= _clock(row.get("start")) < _clock(row.get("end"))):
        return row
    lines = qc.suggest_line_break(text, _width(text, language),
                                  prefix_length=qc.visible_length(speaker_prefix(row)))
    if lines and _safe(lines[0][-1], lines[1][0]):
        return qc._wrapped_cue(row, lines) or row
    return row


def _clock(value: object) -> float:
    try:
        t = float(str(value))
    except (ValueError, OverflowError):
        return -1
    return t if math.isfinite(t) else -1


def _word_edges(row: dict, text: str, start: float, end: float) -> dict[int, tuple[int, float, float]] | None:
    """Map original string offsets to word index, preceding end and following start."""
    tokens = karaoke_tokens(row)
    if not tokens or len(tokens) != len(row["words"]):
        return None
    edges = {}
    offset, previous = 0, start
    for i, (word, token, _) in enumerate(tokens):
        a, b = _clock(word.get("start")), _clock(word.get("end"))
        # ASR punctuation often has a zero-width timestamp. Keep the useful
        # clocks on either side and reject empty *pieces* when choosing cuts.
        if not previous <= a <= b <= end:
            return None
        while offset < len(text) and text[offset].isspace():
            offset += 1
        if i:
            edges[offset] = (i, previous, a)
        for char in token:
            if char.isspace():
                continue
            while offset < len(text) and text[offset].isspace():
                offset += 1
            if offset >= len(text) or text[offset] != char:
                return None
            offset += 1
        previous = b
    return None if text[offset:].strip() or previous == start else edges


def _inside_number(text: str, i: int) -> bool:
    # A timed token can end on either side of a decimal or time separator.
    if text[i - 1].isdigit() and text[i].isdigit():
        return True
    j, k = i - 1, i
    while j and (text[j].isspace() or text[j] in "\u061c\u200e\u200f"):
        j -= 1
    while k + 1 < len(text) and text[k] in "\u061c\u200e\u200f":
        k += 1
    left, right = text[j], text[k]
    if left.isdigit() and right.isdigit() and any(c in "\u00a0\u202f" for c in text[j + 1:k]):
        return True
    signs = "+-−＋－"
    currency_left = unicodedata.category(left) == "Sc"
    currency_right = unicodedata.category(right) == "Sc"
    if ((right.isdigit() and (left in signs or currency_left))
            or (left.isdigit() and (right in "%％٪‰‱°℃℉" or currency_right))
            or (left in signs and currency_right) or (currency_left and right in signs)):
        return True
    point = i - 1 if text[i - 1] in _NUMBER_SEPARATORS else i
    return (0 < point < len(text) - 1 and text[point] in _NUMBER_SEPARATORS
            and text[point - 1].isdigit() and text[point + 1].isdigit())


def _cuts(text: str, edges: dict | None) -> list[list[int]]:
    groups: list[list[int]] = [[], [], [], []]
    positions = edges if edges is not None else range(1, len(text))
    for i in positions:
        if i >= len(text) or text[i].isspace():
            continue
        a, b = text[i - 1], text[i]
        if not (a.isspace() or a in _SENTENCE + _CLAUSE or qc._is_cjk(a) or qc._is_cjk(b)
                or edges is not None and _THAI_EDGE.match(text, i - 1)):
            continue
        if _inside_number(text, i):
            continue
        if not _safe(a, b):
            continue
        last = i - 1
        while last >= 0 and text[last].isspace():
            last -= 1
        if last >= 0:
            ch = text[last]
            rank = 0 if ch in _SENTENCE else 1 if ch in _CLAUSE else 3
            groups[rank].append(i)
    return groups


# In ASCII a cut follows whitespace or punctuation and cannot precede
# whitespace or closing punctuation. Consume the whitespace just once.
_ASCII_BREAK = re.compile(r"([.!?]|[,;:])\s*|\s+")


def _ascii_cuts(text: str) -> list[list[int]]:
    groups: list[list[int]] = [[], [], [], []]
    first = len(text) - len(text.lstrip())
    for match in _ASCII_BREAK.finditer(text):
        i = match.end()
        if i > first and i < len(text) and text[i] not in _CLOSING:
            p = match[1]
            if _inside_number(text, i):
                continue
            groups[3 if not p else 0 if p in _SENTENCE else 1].append(i)
    return groups


def _candidates(groups: list[list[int]], lo: int, hi: int, timed: bool):
    for rank, cuts in enumerate(groups):
        if not cuts:
            continue
        if timed:
            for i in cuts[bisect_right(cuts, lo):bisect_left(cuts, hi)]:
                yield i, rank
        else:
            # On a linear clock, moving away from the midpoint on either
            # side only worsens balance and shortens the shorter piece.
            mid = bisect_left(cuts, (lo + hi + 1) // 2)
            if mid and cuts[mid - 1] > lo:
                yield cuts[mid - 1], rank
            if mid < len(cuts) and cuts[mid] < hi:
                yield cuts[mid], rank


def _visible(text: str) -> int:
    if text.isascii() and "\n" not in text and "\r" not in text:
        return len(text.strip())
    return qc.visible_length(text.strip())


def _divide(row: dict, start: float, end: float, limit: int, line: int) -> tuple[list[dict], bool]:
    """Bisect long ranges near the middle, preferring punctuation and pauses.

    All offsets and estimated clocks refer to the original cue. Keeping only
    ranges on the stack avoids copying word lists at each intermediate cut.
    """
    text = row["text"]
    edges = _word_edges(row, text, start, end)
    groups = _ascii_cuts(text) if edges is None and text.isascii() else _cuts(text, edges)
    pending = [(0, len(text), start, end)]
    pieces: list[dict] = []
    while pending:
        lo, hi, a, b = pending.pop()
        chunk = text[lo:hi]
        width = _visible(chunk)
        if width > limit or (b - a > 7 and width > line):
            best = None
            for i, rank in _candidates(groups, lo, hi, edges is not None):
                if edges is not None:
                    _, left, right = edges[i]
                else:
                    left = right = a + (b - a) * ((i - lo) / (hi - lo))
                if not (a < left <= right < b and round(a * 1000) < round(left * 1000)
                        and round(right * 1000) < round(b * 1000)):
                    continue
                if rank == 3 and right - left >= .3:
                    rank = 2
                balance = abs(2 * i - lo - hi) / (hi - lo)
                # Discourage a tiny fragment even at a sentence boundary.
                cost = rank + 8 * balance**2 + 5 * (min(left - a, b - right) < .833)
                candidate = (cost, i, left, right)
                if best is None or candidate < best:
                    best = candidate
            if best is not None:
                _, i, left, right = best
                pending.extend(((i, hi, right, b), (lo, i, a, left)))
                continue
        if lo == 0 and hi == len(text):
            return [row], False
        part = dict(row, text=chunk, start=a, end=b)
        if edges is not None:
            first = edges[lo][0] if lo else 0
            stop = edges[hi][0] if hi < len(text) else len(row["words"])
            part["words"] = row["words"][first:stop]
        else:
            part.pop("words", None)
        if lo:
            part.pop("marked", None)
            part.pop("space_before", None)
            prev = pieces[-1]["text"]
            segment_ops._remember_split(part, prev + chunk, prev.rstrip(), chunk)
        if hi < len(text):
            part.pop("space_after", None)
        pieces.append(part)
    if "".join(piece["text"] for piece in pieces) != text:
        return [row], False
    return pieces, edges is None


def split_long_cues(segments: list[dict], language: str | None = None, *,
                    preserve_timing: bool = False) -> SplitResult:
    """Preserve input records except where a cue actually splits."""
    out: list[dict] = []
    changed = estimated = skipped = 0
    for index, row in enumerate(segments):
        text = row.get("text")
        start, end = _clock(row.get("start")), _clock(row.get("end"))
        if (not isinstance(text, str) or not text.strip() or row.get("translation")
                or row.get("unspaced_break") or not 0 <= start < end):
            skipped += 1
            out.append(row)
            continue
        line = _width(text, language)
        limit = 2 * line - qc.visible_length(speaker_prefix(row))
        width = _visible(text)
        if width <= limit and (end - start <= 7 or width <= line):
            out.append(row)
            continue
        if index + 1 < len(segments):
            following = _clock(segments[index + 1].get("start"))
            if following >= 0:
                # Never compress known speech into a shorter gap. Burns
                # also keep the selected file's bounds without word clocks.
                if following < end and (preserve_timing or row.get("words")):
                    skipped += 1
                    out.append(row)
                    continue
                end = min(end, following)
        if end <= start:
            skipped += 1
            out.append(row)
            continue
        parts, approximate = _divide(row, start, end, limit, line)
        if len(parts) > 1:
            changed += 1
            estimated += int(approximate)
        elif width > limit or (end - start > 7 and width > line):
            skipped += 1
        out.extend(parts)
    return SplitResult(out, changed, estimated, skipped, language)

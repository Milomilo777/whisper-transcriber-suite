"""Lossless cue division. Layout is a separate, optional display operation."""
from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from itertools import accumulate

from core import segment_ops, subtitle_qc as qc
from core.writers.base import MAX_SECONDS, coerce_seconds, karaoke_tokens, normalize_subtitle_text, speaker_prefix

_SENTENCE = ".!?…。！？؟।"
_CLAUSE = ",;:،؛、，；："
_CLOSING = _SENTENCE + _CLAUSE + ")]}»”’」』】）ぁぃぅぇぉっゃゅょァィゥェォッャュョー"
_JOIN = "\u200c\u200d"
_ORDINAL_LANGS = set("bs cs da de et fi hr hu is lv nn no pl sk sl sr tr".split())
_ORDINAL = re.compile(r"(?<!\S)\d{1,3}\.")
_CONJUNCTIONS = {"en": {"and", "but", "because"}, "fa": {"و", "اما", "چون", "اگر"}}
_SHORT_WORD = re.compile(r"\S{1,7}(?!\S)")
_CLOCK_EPSILON = 1e-9  # Independently rounded word times can straddle an inclusive cutoff.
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
                                  language=language, segment=row, prefix_length=qc.visible_length(speaker_prefix(row)))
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


def _display_break(text: str, groups: list[list[int]], lo: int, hi: int, line: int, prefix: int,
                   starts: dict[int, int], ends: dict[int, int], titles: dict[int, int]) -> int | None:
    """Balance two lines at an aligned edge, including in unspaced speech."""
    choices = {}
    for i, rank in _candidates(groups, lo, hi, True):
        left = prefix + ends[i] - starts[lo]
        right = ends[hi] - starts[i]
        if left <= line and right <= line:
            choices[i] = abs(left - right) + rank
    if not choices:
        return None
    best = min(choices, key=lambda i: (choices[i], i))
    return qc._prefer_title(text, best, choices, titles)


def _base_language(row: dict, language: str | None) -> str:
    tag = row.get("language")
    if not isinstance(tag, str) or not tag.strip():
        tag = language or ""
    return tag.strip().lower().replace("_", "-").partition("-")[0]


def _divide(row: dict, start: float, end: float, limit: int, line: int,
            auto: qc.QcLimits | None = None, *, language: str = "") -> tuple[list[dict], bool]:
    """Bisect long ranges near the middle, preferring punctuation and pauses.

    All offsets and estimated clocks refer to the original cue. Keeping only
    ranges on the stack avoids copying word lists at each intermediate cut.
    """
    text = row["text"]
    edges = _word_edges(row, text, start, end)
    if auto and not edges:
        return [row], False
    groups = _ascii_cuts(text) if edges is None and text.isascii() else _cuts(text, edges)
    titles = qc._title_breaks(text, row, language)
    limits = auto or qc.limits_for_language(language)
    breaks = {}
    prefix = 2 * line - limit
    # Count once per word, not once per possible cut in a long recording.
    starts = {0: 0}
    ends = {}
    conjunctions = _CONJUNCTIONS.get(language)
    if (auto or conjunctions or titles) and edges:
        last = 0
        for pos in [*edges, len(text)]:
            # A separator disappears at a line or cue boundary.
            token = text[last:pos]
            ends[pos] = starts[last] + _visible(token)
            separator = token[len(token.rstrip()):]
            starts[pos] = ends[pos] + len(separator) - separator.count("\n") - separator.count("\r")
            last = pos

    def two_lines(lo: int, hi: int) -> bool:
        part = {"text": text[lo:hi]}
        if edges:
            first = edges[lo][0] if lo else 0
            stop = edges[hi][0] if hi < len(text) else len(row["words"])
            part["words"] = row["words"][first:stop]
        lines = qc.suggest_line_break(text[lo:hi], line, prefix_length=prefix, language=language, segment=part)
        return bool(lines and _safe(lines[0][-1], lines[1][0]))

    def fits(lo: int, hi: int, duration: float) -> bool:
        size = ends[hi] - starts[lo] if edges else _visible(text[lo:hi])
        if size + prefix > duration * limits.max_cps:
            return False
        if size + prefix <= line:
            return True
        if auto:
            return _display_break(text, groups, lo, hi, line, prefix, starts, ends, titles) is not None
        return two_lines(lo, hi)

    pending = [(0, len(text), start, end)]
    pieces: list[dict] = []
    while pending:
        lo, hi, a, b = pending.pop()
        chunk = text[lo:hi]
        width = _visible(chunk)
        divide = width > limit or (b - a > 7 and width > line)
        wrap = None
        if not auto and not divide and edges and line < width + prefix and len(chunk.splitlines()) == 1:
            # Two lines can hold the length, yet no word ends where the line must.
            divide = not two_lines(lo, hi)
        if auto:
            if line < width + prefix:
                wrap = _display_break(text, groups, lo, hi, line, prefix, starts, ends, titles)
            divide = b - a > auto.max_duration or (width + prefix > line and wrap is None)
        if divide:
            # A replacement must fit in two cues. Keep midpoint pruning
            # for long estimated ranges that still require subdivision.
            reconsider = titles and b - a <= 2 * limits.max_duration and width <= 2 * limit + 1
            alternatives = {}
            best = None
            for i, rank in _candidates(groups, lo, hi, edges is not None or bool(reconsider)):
                if edges is not None:
                    _, left, right = edges[i]
                else:
                    left = right = a + (b - a) * ((i - lo) / (hi - lo))
                if not (a < left <= right < b and round(a * 1000) < round(left * 1000)
                        and round(right * 1000) < round(b * 1000)):
                    continue
                if (edges and rank == 0 and language in _ORDINAL_LANGS
                        and right - left <= 1.25 + _CLOCK_EPSILON and text[i].isalpha()):
                    dot_end = i
                    while text[dot_end - 1].isspace():
                        dot_end -= 1
                    if _ORDINAL.search(text, max(0, dot_end - 4), dot_end):
                        rank = 3
                if rank == 3 and right - left >= .3:
                    rank = 2
                elif (edges and rank == 3 and conjunctions and text[i - 1] == " "
                      and min(left - a, b - right) >= .833 - _CLOCK_EPSILON
                      and min(ends[i] - starts[lo], ends[hi] - starts[i]) >= 20
                      and (word := _SHORT_WORD.match(text, i)) and word[0].casefold() in conjunctions):
                    rank = 2.5
                balance = abs(2 * i - lo - hi) / (hi - lo)
                # Discourage a tiny fragment even at a sentence boundary.
                cost = rank + 8 * balance**2 + 5 * (min(left - a, b - right) < .833)
                if auto:
                    if min(left - a, b - right) < auto.min_duration:
                        continue
                    # A new label and the lost inter-word gap both cost reading time.
                    speed = max((prefix + ends[i] - starts[lo]) / (left - a),
                                (prefix + ends[hi] - starts[i]) / (b - right))
                    cost += 10 * max(0., speed / auto.max_cps - 1)
                if reconsider and i not in titles and min(left - a, b - right) >= limits.min_duration:
                    if max(left - a, b - right) <= limits.max_duration:
                        alternatives[i] = (cost, left, right)
                candidate = (cost, i, left, right)
                if best is None or candidate < best:
                    best = candidate
            if best is not None:
                _, i, left, right = best
                if i in titles:
                    # Moving an otherwise valid cut must leave two readable cues.
                    before = titles[i]
                    for pos in sorted(alternatives, key=lambda j: (j != before, alternatives[j][0], j)):
                        _, x, y = alternatives[pos]
                        if qc._safe_title_alternative(text, pos) and fits(lo, pos, x - a) and fits(pos, hi, b - y):
                            i, left, right = pos, x, y
                            break
                pending.extend(((i, hi, right, b), (lo, i, a, left)))
                continue
        if wrap is not None:
            breaks[lo] = wrap - lo
        if lo == 0 and hi == len(text) and not breaks:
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
    if breaks:
        offset = 0
        for index, piece in enumerate(pieces):
            chunk = piece["text"]
            cut = breaks.get(offset)
            if cut:
                lines = [chunk[:cut].rstrip(" \t"), chunk[cut:]]
                pieces[index] = qc._wrapped_cue(piece, lines) or piece
            offset += len(chunk)
    return pieces, edges is None


#: Seconds of a second voice that one change of speaker inside a line must explain, by the place of
#: the cut: after a sentence, after a clause, in a pause, between two words of one sentence.
#: A shorter stretch is more often an overlap or an error of the speaker model than a reply.
SPEAKER_CHANGE_COST_S = (.35, .7, .7, 1.1)


def divide_at_speaker_changes(
    segments: list[dict], turns: list, *, keep: Callable[[str], Iterable[tuple[int, int]]] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Divide each line whose words belong to several speakers, and name the parts.

    Returns all lines in order, and those that stay whole and still need a label. A line without
    usable word times stays whole. ``keep`` gives the ranges of a text that no cut may divide.
    """
    spans: list = []
    if len({turn.speaker for turn in turns}) > 1:
        from core.diarization import _speech_spans

        spans = _speech_spans(turns)
    if len({span.speaker for span in spans}) < 2:
        return list(segments), list(segments)
    starts = [span.start for span in spans]
    reach = list(accumulate((span.end for span in spans), max))  # an enclosing turn ends after later ones
    out: list[dict] = []
    whole: list[dict] = []
    for row in segments:
        parts = _speaker_parts(row, spans, starts, reach, keep)
        out.extend(parts or [row])
        if not parts:
            whole.append(row)
    return out, whole


def _speaker_parts(row: dict, spans: list, starts: list[float], reach: list[float],
                   keep: Callable[[str], Iterable[tuple[int, int]]] | None) -> list[dict]:
    key = "words" if row.get("words") else "_subtitle_words"
    words, text = row.get(key), row.get("text")
    lo, hi = _clock(row.get("start")), _clock(row.get("end"))
    if (not isinstance(words, list) or len(words) < 2 or not isinstance(text, str) or "\n" in text or "\r" in text
            or "recognized_text" in row or row.get("translation") or row.get("unspaced_break") or not 0 <= lo < hi):
        return []
    near = spans[bisect_right(reach, lo):bisect_left(starts, hi)]
    speakers = list(dict.fromkeys(span.speaker for span in near if span.end > lo))
    if len(speakers) < 2:
        return []
    clocks = [(max(lo, min(hi, _clock(w.get("start")))), max(lo, min(hi, _clock(w.get("end")))))
              if isinstance(w, dict) else (-1., -1.) for w in words]
    edges = _word_edges({"text": text, "words": [dict(w, start=a, end=b) if isinstance(w, dict) else w
                                                  for w, (a, b) in zip(words, clocks)]}, text, lo, hi)
    if not edges:
        return []
    kept = list(keep(text)) if keep else []
    cuts: dict[int, tuple[int, float]] = {}  # the word after the cut: its place in the text, the cost
    for rank, places in enumerate(_cuts(text, edges)):
        for at in places:
            index, left, right = edges[at]
            if (round(lo * 1000) < round(left * 1000) and round(right * 1000) < round(hi * 1000)
                    and not any(a < at < b for a, b in kept)):
                cuts[index] = at, SPEAKER_CHANGE_COST_S[2 if rank == 3 and right - left >= .3 else rank]
    # The best path through the words: the speech that each word shares with its speaker, less
    # the cost of every change. So a cut moves to a near sentence end, and a blip is no reply.
    score = [0.] * len(speakers)
    passed = list(accumulate((span.end for span in near), max))
    came: list[list[int]] = []
    first = 0
    for index, (a, b) in enumerate(clocks):
        best = max(range(len(speakers)), key=score.__getitem__)
        back = list(range(len(speakers)))
        if index in cuts:
            changed = score[best] - cuts[index][1]
            for s in back:
                if changed > score[s]:
                    score[s], back[s] = changed, best
        came.append(back)
        while first < len(near) and passed[first] <= a:
            first += 1
        for span in near[first:]:
            if span.start >= b:
                break
            if span.end > a:
                score[speakers.index(span.speaker)] += min(b, span.end) - max(a, span.start)
    speaker = max(range(len(speakers)), key=score.__getitem__)
    labels, places = [speakers[speaker]], []
    for index in range(len(words) - 1, 0, -1):
        if came[index][speaker] != speaker:
            speaker = came[index][speaker]
            labels.append(speakers[speaker])
            places.append(cuts[index][0])
    if not places:
        return []
    labels.reverse()
    places.reverse()
    plain = {k: v for k, v in row.items() if k != "_subtitle_words"}
    try:
        parts = _cut_at({**plain, "words": words}, places, 0)
    except segment_ops.SegmentOpError:
        return []
    if any(round(part["start"] * 1000) >= round(part["end"] * 1000) for part in parts):
        return []
    for part, label in zip(parts, labels):
        if key != "words":
            part[key] = part.pop("words")
        part["speaker"] = label
    return parts


def _cut_at(cue: dict, places: list[int], offset: int) -> list[dict]:
    """Divide at every place of the original text; ``offset`` is where the text of this cue begins."""
    if not places:
        return [cue]
    middle = len(places) // 2
    left, right = segment_ops.split_viewer_cue(cue, places[middle] - offset)
    return _cut_at(left, places[:middle], offset) + _cut_at(right, places[middle + 1:], places[middle])


def subtitle_cues(segments: list[dict], language: str | None) -> list[dict]:
    """Display copies for transcription exports. Never infer a word's time."""
    out = []
    segments = [s for s in segments if isinstance(s, dict)]
    previous_visible = None
    for index, row in enumerate(segments):
        text = row.get("text")
        # ASS uses even a blank record to bound a preceding start-only cue.
        if not normalize_subtitle_text(text):
            out.append(row)
            continue
        prev, previous_visible = previous_visible, row
        start, end = _clock(row.get("start")), _clock(row.get("end"))
        following = _clock(segments[index + 1].get("start")) if index + 1 < len(segments) else -1
        # A correction can spread one word's duration over several new words.
        if ("recognized_text" in row or not row.get("words")
                or not isinstance(text, str) or "\n" in text or "\r" in text
                or row.get("translation") or row.get("unspaced_break")
                or not 0 <= start < end <= MAX_SECONDS or 0 <= following < end):
            out.append(row)
            continue
        tag = row.get("language")
        if not isinstance(tag, str) or not tag:
            tag = language
        if not isinstance(tag, str) or not tag:
            tag = "zh" if _CJK.search(text) else None
        limits = qc.limits_for_language(tag)
        line = limits.max_line_chars
        limit = 2 * line - qc.visible_length(speaker_prefix(row))
        if end - start <= limits.max_duration and _visible(text) <= limit - line:
            out.append(row)
            continue
        # prepare_cues may merge a zero-length predecessor and discard a
        # matching prefix as a duplicate. Keep the original cue in that case.
        if prev is not None:
            a = max(0, round(coerce_seconds(prev.get("start")) * 1000))
            b = round(coerce_seconds(prev.get("end")) * 1000)
            if b <= a and round(start * 1000) - a < 100:
                out.append(row)
                continue
        parts, _ = _divide(row, start, end, limit, line, limits, language=_base_language(row, language))
        out.extend(parts)
    return out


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
        if width <= limit and (end - start <= 7 or width <= line) and (
                width <= limit - line or not row.get("words") or len(text.splitlines()) > 1
                or _wrap(row, language) is not row):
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
        parts, approximate = _divide(row, start, end, limit, line, language=_base_language(row, language))
        if len(parts) > 1:
            changed += 1
            estimated += int(approximate)
        elif width > limit or (end - start > 7 and width > line):
            skipped += 1
        out.extend(parts)
    return SplitResult(out, changed, estimated, skipped, language)


@dataclass(frozen=True)
class CueLayout:
    """How a saved subtitle divides one segment. Positions count the characters that are not spaces."""

    text: str
    start: float
    end: float
    cuts: tuple[tuple[int, float, float], ...]  # position, end of the cue before, start of the next
    breaks: tuple[int, ...]


_ESCAPED = re.compile(r"[<>&{}\\\x00-\x1f\x7f-\x9f\u2060]")  # what a subtitle format may write otherwise
_LAYOUT_TOLERANCE = .006  # ASS keeps hundredths of a second.
_LAYOUT_MAX_COMPARISON = 4_000_000  # characters of one text by the other


def _layout_key(row: dict) -> tuple[float, float]:
    return _clock(row.get("start")), _clock(row.get("end"))


def _ink(text: str) -> str:
    return "".join(text.split())


def _can_lay_out(row: dict) -> bool:
    text = row.get("text")
    return (isinstance(text, str) and bool(text.strip())
            and "\n" not in text and "\r" not in text
            and not row.get("translation") and not row.get("unspaced_break"))


def _read_segment_layout(row: dict, shown: str, cues: list[dict], first: int) -> CueLayout | None:
    start, end = _layout_key(row)
    target, prefix = _ink(shown), speaker_prefix(row).strip()
    cuts: list[tuple[int, float, float]] = []
    breaks: list[int] = []
    at, previous = 0, None
    for cue in cues[first:]:
        a, b, text = _clock(cue.get("start")), _clock(cue.get("end")), str(cue.get("text") or "")
        if a < start - _LAYOUT_TOLERANCE or b > end + _LAYOUT_TOLERANCE:
            return None
        if prefix and not cue.get("speaker"):
            if not text.startswith(prefix):
                return None
            text = text[len(prefix):]
        if previous is not None:
            cuts.append((at, _clock(previous.get("end")), a))
        for i, line in enumerate(text.strip().split("\n")):
            if i:
                breaks.append(at)
            piece = _ink(line)
            if not piece or not target.startswith(piece, at):
                return None
            at += len(piece)
        previous = cue
        if at == len(target):
            layout = CueLayout(shown, _clock(cues[first].get("start")), b, tuple(cuts), tuple(breaks))
            return _follow_edit(layout, row["text"])
    return None


def read_layout(
    segments: list[dict], cues: list[dict], shown: Callable[[dict], str] | None = None,
) -> dict[tuple[float, float], CueLayout | None]:
    """Find the segments that ``cues`` (a parsed subtitle, by time) show divided or wrapped.

    ``shown`` gives a segment's text as it comes back from that format, which may drop a tag.
    """
    starts = [_clock(cue.get("start")) for cue in cues]
    found: dict[tuple[float, float], CueLayout | None] = {}
    for row in segments:
        key = _layout_key(row)
        if key in found:
            found[key] = None  # Two segments with one clock cannot be told apart later.
            continue
        layout = None
        if _can_lay_out(row) and 0 <= key[0] < key[1]:
            text = shown(row) if shown is not None and _ESCAPED.search(row["text"]) else row["text"]
            for first in range(bisect_left(starts, key[0] - _LAYOUT_TOLERANCE), bisect_left(starts, key[1])):
                layout = _read_segment_layout(row, text, cues, first)
                if layout is not None:
                    break
        found[key] = layout
    return found


def _spaced(text: str) -> list[bool]:
    """For each character that is not a space: does a space precede it?"""
    return [i > 0 and text[i - 1].isspace() for i, char in enumerate(text) if not char.isspace()]


def _can_cut(text: str, at: int) -> bool:
    """May a cue end before character ``at`` of ``text``, which has no spaces?"""
    left, right = text[at - 1], text[at]
    return (_safe(left, right) and not _inside_number(text, at)
            and not (left.isalnum() and right.isalnum() and max(left, right) < "\u0250")
            and (not "\u0e00" <= left <= "\u0e7f" or not "\u0e00" <= right <= "\u0e7f"
                 or _THAI_EDGE.match(left + right) is not None))


def _follow_edit(layout: CueLayout, text: str) -> CueLayout:
    """Move the divisions to the corrected ``text``; drop those whose place is gone."""
    if text == layout.text:
        return layout
    old, new = _ink(layout.text), _ink(text)
    before, after = _spaced(layout.text), _spaced(text)
    shorter = min(len(old), len(new))
    head = next((i for i in range(shorter) if old[i] != new[i]), shorter)
    tail = next((i for i in range(shorter - head) if old[-1 - i] != new[-1 - i]), shorter - head)
    blocks = [(0, 0, head), (len(old) - tail, len(new) - tail, tail)]
    middle = old[head:len(old) - tail], new[head:len(new) - tail]
    if 0 < len(middle[0]) * len(middle[1]) <= _LAYOUT_MAX_COMPARISON:
        matcher = SequenceMatcher(None, *middle, autojunk=False)
        blocks += [(a + head, b + head, size) for a, b, size in matcher.get_matching_blocks()]
    elif middle[0] and middle[1]:
        # Whole words are quick enough for many corrections in one very long segment.
        words = layout.text.split(), text.split()
        if len(words[0]) * len(words[1]) <= _LAYOUT_MAX_COMPARISON:
            starts = [[0, *accumulate(map(len, side))] for side in words]
            for a, b, size in SequenceMatcher(None, *words, autojunk=False).get_matching_blocks():
                blocks.append((starts[0][a], starts[1][b], starts[0][a + size] - starts[0][a]))

    def moved(at: int) -> int | None:
        for a, b, size in blocks:
            place = b + at - a
            if size and a <= at <= a + size and 0 < place < len(new):
                if after[place] or not before[at] and (
                        old[at - 1:at + 1] == new[place - 1:place + 1] or _can_cut(new, place)):
                    return place
        return None

    cuts: list[tuple[int, float, float]] = []
    for at, left, right in layout.cuts:
        place = moved(at)
        if place is not None and (not cuts or place > cuts[-1][0]):
            cuts.append((place, left, right))
    taken = {cut[0] for cut in cuts}
    breaks = {place for at in layout.breaks if (place := moved(at)) is not None and place not in taken}
    return CueLayout(text, layout.start, layout.end, tuple(cuts), tuple(sorted(breaks)))


def _follow_clock(layout: CueLayout, old: tuple[float, float], new: tuple[float, float]) -> CueLayout:
    """Move the cues with their segment, or keep those that still lie inside it."""
    shift = new[0] - old[0]
    if abs(shift - (new[1] - old[1])) < .001:
        cuts = tuple((at, left + shift, right + shift) for at, left, right in layout.cuts)
        return replace(layout, start=max(new[0], layout.start + shift), end=min(new[1], layout.end + shift), cuts=cuts)
    start = layout.start if new[0] == old[0] else new[0]
    end = layout.end if new[1] == old[1] else new[1]
    cuts = tuple(cut for cut in layout.cuts if start + .1 <= cut[1] <= cut[2] <= end - .1)
    return replace(layout, start=start, end=end, cuts=cuts)


def _lay_out(row: dict, layout: CueLayout) -> list[dict]:
    text = layout.text
    places = [i for i, char in enumerate(text) if not char.isspace()]
    edges = [0, *(cut[0] for cut in layout.cuts), len(places)]
    clocks = [layout.start, *(t for cut in layout.cuts for t in cut[1:]), layout.end]
    words: list[list[dict]] | None = [[] for _ in edges[1:]]
    at = 0
    for word, token, _ in karaoke_tokens(row) or ():
        size = len(_ink(token))
        n = bisect_right(edges, at) - 1
        if words is None or n >= len(words) or at + size > edges[n + 1]:
            words = None  # A word lies across a division: show the text without word times.
            break
        words[n].append(word)
        at += size
    parts = []
    for n, (lo, hi) in enumerate(zip(edges, edges[1:])):
        marks = [lo, *(b for b in layout.breaks if lo < b < hi), hi]
        lines = [text[places[a]:places[b - 1] + 1] for a, b in zip(marks, marks[1:])]
        part: dict[str, object] = dict(row, text="\n".join(lines), start=clocks[2 * n], end=clocks[2 * n + 1])
        part.pop("words", None)
        if words is not None and words[n]:
            part["words"] = words[n]
        parts.append(part)
    return parts


def apply_layout(
    segments: list[dict], layout: dict[tuple[float, float], CueLayout | None],
) -> tuple[list[dict], dict[tuple[float, float], CueLayout | None]]:
    """Divide ``segments`` as the saved subtitle does, corrected words included.

    Cues move with their segment. A segment the subtitle showed whole stays whole. The second
    value is the layout of the result, for the next correction.
    """
    rows: list[dict] = []
    kept: dict[tuple[float, float], CueLayout | None] = {}
    keys = {_layout_key(row) for row in segments}
    gone: dict[object, tuple[float, float] | None] = {}  # by text, start or end of a clock no longer used
    for old, saved in layout.items():
        if old not in keys and saved is not None:
            for mark in (saved.text, ("start", old[0]), ("end", old[1])):
                gone[mark] = None if mark in gone else old
    for row in segments:
        key = _layout_key(row)
        saved = None
        if key not in kept and _can_lay_out(row) and 0 <= key[0] < key[1]:
            saved = layout.get(key)
            if key not in layout:
                old = gone.get(row["text"]) or gone.get(("start", key[0])) or gone.get(("end", key[1]))
                if old is not None and (found := layout[old]) is not None:
                    saved = _follow_clock(found, old, key)
        kept[key] = saved = _follow_edit(saved, row["text"]) if saved is not None else None
        rows.extend([row] if saved is None else _lay_out(row, saved))
    return rows, kept

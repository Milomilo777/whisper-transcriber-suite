"""Subtitle quality checks.

Pure functions for light subtitle QC, without I/O.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from core.completeness import INVISIBLE_CONTROLS
from core.loop_guard import is_number_punctuation, repeat_words
from core.writers.base import coerce_seconds, karaoke_tokens, normalize_text, speaker_prefix


@dataclass(frozen=True)
class QcLimits:
    """Quality control limits for subtitles.

    These are common broadcast/streaming style-guide values, adjustable by the caller.
    """
    max_cps: float = 20.0
    max_line_chars: int = 42
    max_lines: int = 2
    min_duration: float = 0.833
    max_duration: float = 7.0
    min_gap: float = 0.083


def limits_for_language(language: str | None) -> QcLimits:
    """Returns QcLimits appropriate for the given language.

    For CJK scripts (zh, ja, ko and variants), uses conservative defaults
    (max_line_chars=16, max_cps=9.0) documented as such, not attributed
    to any specific style guide.
    """
    if language:
        base_lang = language.lower().replace('_', '-').split('-')[0]
        if base_lang in ('zh', 'ja', 'ko', 'yue'):
            return QcLimits(max_cps=9.0, max_line_chars=16)
    return QcLimits()


_CJK_BREAK_PUNCTUATION = frozenset("、。，！？；")


def _line_content(ch: str) -> bool:
    return (not ch.isspace() and ord(ch) not in INVISIBLE_CONTROLS
            and not unicodedata.category(ch).startswith(("M", "Cf", "Cc")))


def has_visible_text(text: str) -> bool:
    """Require some content beyond whitespace, format controls and marks."""
    return any(map(_line_content, text))


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (0x4E00 <= cp <= 0x9FFF) or \
           (0x3040 <= cp <= 0x309F) or \
           (0x30A0 <= cp <= 0x30FF) or \
           (0xAC00 <= cp <= 0xD7AF) or \
           (0x3400 <= cp <= 0x4DBF) or \
           (0x20000 <= cp <= 0x2A6DF)


def visible_length(text: str) -> int:
    """Returns the visible length of a string.

    Normalizes to NFC. Excludes newlines, specific zero-width/bidi control characters,
    and combining marks. Every other character counts as 1.
    """
    text_nfc = unicodedata.normalize('NFC', text)
    length = 0
    for ch in text_nfc:
        if ch in ('\n', '\r'):
            continue
        if ord(ch) in INVISIBLE_CONTROLS:
            continue
        # Unicode category Mn (Mark, Nonspacing), Me (Mark, Enclosing), Mc (Mark, Spacing Combining)
        # Spec says: do not count combining marks (unicodedata.combining(ch) != 0)
        if unicodedata.combining(ch) != 0:
            continue
        length += 1
    return length


@dataclass(frozen=True)
class QcIssue:
    index: int
    code: str
    severity: str
    message: str
    value: float | None
    limit: float | None
    suggestion: tuple[str, ...] | None = None
    seek: float | None = None


_TITLE = re.compile(r"(?<!\S)(?:Dr|Mr|Mrs|Ms|Prof)\.[^\S\r\n]+(?=(\S)(\S))")


def _title_breaks(text: str, row: dict, language: str | None) -> dict[int, int]:
    """Map name starts to the preferred title starts in explicitly English cues."""
    tag = row.get("language")
    if not isinstance(tag, str) or not tag.strip():
        tag = language or ""
    if tag.strip().lower().replace("_", "-").partition("-")[0] != "en" or "." not in text:
        return {}
    titles = {m.end(): m.start() for m in _TITLE.finditer(text)
              if unicodedata.category(m[1]) == "Lu" and (m[2].isalpha() or unicodedata.category(m[2]).startswith("M"))}
    if titles and row.get("words"):
        hard = set()
        offset = 0
        previous = None
        for word, token, space in karaoke_tokens(row) or ():
            if previous and space and (previous.get("speaker") != word.get("speaker")
                    or coerce_seconds(word.get("start")) - coerce_seconds(previous.get("end")) >= 1.25 - 1e-9):
                hard.add(offset)
            offset += len(token) + int(space)
            previous = word
        if hard:
            last = offset = 0
            for pos in list(titles):
                offset += len(normalize_text(text[last:pos])) + int(last > 0)
                if offset in hard:
                    del titles[pos]
                last = pos
    return titles


def _safe_title_alternative(text: str, pos: int) -> bool:
    left = pos - 1
    while left >= 0 and text[left].isspace():
        left -= 1
    return (left >= 0 and text[left] not in "\u200c\u200d" and text[pos] not in "\u200c\u200d"
            and not unicodedata.category(text[pos]).startswith("M")
            and not "\U0001f3fb" <= text[pos] <= "\U0001f3ff")


def _prefer_title(text: str, best: int, choices: dict[int, float], titles: dict[int, int]) -> int:
    if best not in titles:
        return best
    choices = {i: cost for i, cost in choices.items() if _safe_title_alternative(text, i)}
    before = titles[best]
    if before in choices and before not in titles:
        return before
    return min((i for i in choices if i not in titles), key=lambda i: (choices[i], i), default=best)


def suggest_line_break(
    text: str, max_line_chars: int, max_lines: int = 2,
    *, language: str | None = None, segment: dict | None = None,
    word_boundaries: set[int] | None = None, prefix_length: int = 0,
) -> list[str] | None:
    """Suggests breaking a single line into two lines."""
    if max_lines < 2 or "\n" in text or "\r" in text:
        return None

    full_len = visible_length(text)
    if full_len + prefix_length <= max_line_chars:
        return None
    # Both lines must have content, including when the cue ends with Unicode
    # whitespace that counts toward its visible length.
    first_content = next((i for i, ch in enumerate(text) if _line_content(ch)), len(text))
    content_end = next((i + 1 for i in reversed(range(len(text))) if _line_content(text[i])), 0)

    # Early exit: a break drops one run of spaces between two lines of at most max_line_chars, so
    # no break can exist when the text is longer than both lines plus its longest space run.
    longest_space_run = max((len(m) for m in re.findall(r"[ \t]+", text)), default=0)
    if full_len > max_line_chars * 2 + longest_space_run:
        return None

    titles = _title_breaks(text, segment or {}, language)
    if titles and segment and word_boundaries is None:
        word_boundaries = _timed_word_boundaries(segment)
    splits = []
    for i in range(1, len(text)):
        if not first_content < i < content_end:
            continue
        if text[i] in " \t" and text[i - 1] not in " \t":
            splits.append((i, True))
        elif _is_cjk(text[i]) and not unicodedata.category(text[i]).startswith("M"):
            # Keep combining marks and variation selectors on the preceding base.
            prev_base = i - 1
            while prev_base >= 0 and unicodedata.category(text[prev_base]).startswith("M"):
                prev_base -= 1

            if prev_base >= 0 and (
                text[prev_base] in _CJK_BREAK_PUNCTUATION
                or (_is_cjk(text[prev_base]) and (word_boundaries is None or word_boundaries))
            ):
                splits.append((i, False))

    # Separators can be inside an aligned timed token too.
    if word_boundaries:
        splits = [(i, is_space) for i, is_space in splits
                  if len(normalize_text(text[:i])) in word_boundaries]
    if not splits:
        return None

    # Pre-calculate chunk lengths to avoid O(N^2) visible_length calls
    prev = 0
    chunk_lens = []
    end_spaces = []

    for i, is_space in splits:
        chunk_lens.append(visible_length(text[prev:i]))
        prev = i

        if is_space:
            end_space = i
            while end_space < len(text) and text[end_space] in " \t":
                end_space += 1
            end_spaces.append(end_space)
            prev = end_space
        else:
            end_spaces.append(i)

    chunk_lens.append(visible_length(text[prev:]))

    choices = {}
    len_l = 0
    for idx, (i, _) in enumerate(splits):
        len_l += chunk_lens[idx]

        skipped_len = end_spaces[idx] - i
        len_r = full_len - len_l - skipped_len

        # end_spaces[idx] == len(text): only trailing spaces follow, the second line would be empty
        if 0 < len_l <= max_line_chars - prefix_length and 0 < len_r <= max_line_chars:
            choices[end_spaces[idx]] = abs(len_l + prefix_length - len_r)

        len_l += skipped_len

    if not choices:
        return None
    best = _prefer_title(text, min(choices, key=choices.__getitem__), choices, titles)
    return [text[:best].rstrip(" \t"), text[best:]]


def _timed_word_boundaries(segment: dict) -> set[int]:
    """Word ends in normalized text when the timestamps still align."""
    tokens = karaoke_tokens(segment)
    boundaries: set[int] = set()
    end = 0
    for _word, token, space_before in tokens or ():
        end += len(token) + int(space_before)
        boundaries.add(end)
    return boundaries


def _normalize_text_for_repeated(text: str) -> str:
    nfc = unicodedata.normalize('NFC', text.casefold())
    res = []
    for i, ch in enumerate(nfc):
        cat = unicodedata.category(ch)
        if ch.isspace():
            continue
        if not cat.startswith('P') or is_number_punctuation(nfc, i):
            res.append(ch)
    return "".join(res)


def valid_word_times(seg: dict, *, positive: bool = False) -> bool:
    """Require a complete, aligned clock before trusting word durations."""
    def valid(value: Any) -> bool:
        return (type(value) in (int, float) and 0 <= value < math.inf)

    words = seg.get("words")
    previous, stop = seg.get("start", math.nan), seg.get("end", math.nan)
    if not (valid(previous) and valid(stop) and previous < stop and isinstance(words, list)):
        return False
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get("word"), str) or not word["word"].strip():
            return False
        start, end = word.get("start", math.nan), word.get("end", math.nan)
        if not (valid(start) and valid(end) and previous <= start <= end <= stop):
            return False
        if positive and start == end:
            return False
        previous = end
    return bool(karaoke_tokens(seg))


def _instant_majority(seg: dict) -> bool:
    # Adapted from stable-ts (https://github.com/jianfch/stable-ts) — zero-duration ratio.
    total = instant = 0
    for word in seg["words"]:
        if any(c.isalnum() for c in word["word"]):
            total += 1
            instant += word["start"] == word["end"]
    return total >= 3 and 2 * instant > total


def _word_edge(seg: dict, index: int) -> QcIssue | None:
    """Inspect lexical edges only after checking for a majority of instant words."""
    words = [w for w in seg["words"] if any(c.isalnum() for c in w["word"])]
    if len(words) < 5:
        return None
    spans = [Decimal(str(w["end"])) - Decimal(str(w["start"])) for w in words]
    positive = [i for i, span in enumerate(spans) if span > 0]
    if len(positive) < 3:
        return None

    def seek(i: int) -> float | None:
        target = max(0.0, words[i]["start"] - 0.25)
        return target if target < (2**63 - 1) / 1000 else None

    last = positive[-1]
    if len(words) - last > 2:
        return QcIssue(index, "collapsed_tail", "warning", "Check the last word times.",
                       None, None, seek=seek(last + 1))
    # Adapted from stable-ts (https://github.com/jianfch/stable-ts) — median-relative edge length.
    if max(spans[positive[0]], spans[last]) > 2:
        median = sorted(spans[i] for i in positive)[len(positive) // 2]
        limit = max(Decimal(2), median * Decimal("2.5"))
        for i in (positive[0], last):
            if spans[i] > limit:
                return QcIssue(index, "stretched_word", "warning", "Check this unusually long word.",
                               float(spans[i]), float(limit), seek=seek(i))
    return None


def _loop_starts(segments: list[dict]) -> list[int]:
    """Track matching suffixes for four periods, including partial cycles."""
    history: deque[tuple[str, int]] = deque(maxlen=4)
    matches = [0] * 5
    first = [0] * 5
    previous = None
    position = 0
    hits: list[tuple[int, int, int, int]] = []
    for i, cue in enumerate(segments):
        start = coerce_seconds(cue.get("start"), math.nan)
        end = coerce_seconds(cue.get("end"), math.nan)
        text = cue.get("text")
        if not (0 <= start < end < math.inf and isinstance(text, str)):
            previous = None
            continue
        identity = (cue.get("speaker"), cue.get("language"))
        if (previous is None or previous[2] != identity or start < previous[0]
                or not Decimal("-0.2") <= Decimal(str(start)) - Decimal(str(previous[1])) <= 2):
            history.clear()
            matches = [0] * 5
        previous = None
        for token in repeat_words(text):
            if not any(c.isalnum() for c in token):
                continue
            previous = (start, end, identity)
            position += 1
            for p in range(1, len(history) + 1):
                if token != history[-p][0]:
                    matches[p] = 0
                    continue
                if not matches[p]:
                    first[p] = history[-p][1]
                matches[p] += 1
                if matches[p] < 11 * p or first[p] == i:
                    continue
                left = position - matches[p] - p + 1
                # Later discovery of a longer period can join earlier hits.
                origin = (left, p, first[p])
                while hits and hits[-1][3] >= origin[0]:
                    origin = min(origin, hits.pop()[:3])
                hits.append((*origin, position))
            history.append((token, i))
    return [hit[2] for hit in hits]


_SPACE_BEFORE = re.compile(r"([^\W_]) {1,2}([,.،؟])")
_FORMATTED = re.compile(r"[<>{}\t]|://|www\.|\w\.\w{2,}\b", re.I)


_NEXT_CHAR = re.compile(r"\S")


def _punctuation_space(text: str) -> bool:
    for line in text.splitlines():
        # Longer runs may be deliberate alignment.
        if not _SPACE_BEFORE.search(line) or _FORMATTED.search(line):
            continue
        for match in _SPACE_BEFORE.finditer(line):
            following = _NEXT_CHAR.search(line, match.end())
            tail = following[0] if following else ""
            if match[2] == "." and (tail in (".", "…") or line[match.end():match.end() + 1].isalnum()):
                continue
            if match[1].isdigit() and tail.isdigit():
                continue
            return True
    return False


def _mismatched_quotes(text: str, row: dict, language: str | None) -> bool:
    line = text.strip(" ")
    if len(line) < 3 or line[0] + line[-1] not in ("'\"", "\"'"):
        return False
    tag = row.get("language")
    if not isinstance(tag, str) or not tag.strip():
        tag = language or ""
    if not re.fullmatch(r"en(?:[-_][a-z0-9]{2,8})*", tag.strip(), re.I):
        return False
    body = line[1:-1]
    # Only plain English words, including contractions. Leave dialogue,
    # measurements, quoted phrases and mixed scripts to the editor.
    if not re.fullmatch(r"[A-Za-z][A-Za-z ,.!?;:']*", body):
        return False
    if re.search(r"(?<![A-Za-z])'|'(?![A-Za-z])", body):
        return False
    if line[0] == "'" and re.match(
        r"(?:scuse|tis|twas|twere|twill|twould|em|cause|cos|cuz|bout|round|til|till|fore|cept|gainst|neath|n)\b",
        body, re.I,
    ):
        return False
    return not (line[-1] == "'" and body.lower().endswith(("in", "s")))


def check_segments(segments: list[dict], limits: QcLimits | None = None, language: str | None = None) -> list[QcIssue]:
    """Checks segments for quality issues.

    Segments must be a list of dicts. Non-dict segments will raise TypeError or AttributeError.
    """
    if limits is None:
        limits = limits_for_language(language)

    issues: list[QcIssue] = []
    prev_valid_start = None
    prev_valid_end = None
    prev_norm_text = None

    for i, seg in enumerate(segments):
        start = coerce_seconds(seg.get('start'), math.nan)
        end = coerce_seconds(seg.get('end'), math.nan)
        text = seg.get('text', "")
        if text is None:
            text = ""
        elif not isinstance(text, str):
            text = str(text)
        prefix_length = visible_length(speaker_prefix(seg)) if text.strip() else 0
        raw = seg.get("_qc_markup")
        plain = raw if isinstance(raw, str) else text
        if _mismatched_quotes(plain, seg, language):
            issues.append(QcIssue(i, "mismatched_quotes", "warning",
                                  "Check the opening and closing quotation marks.", None, None))
        if _punctuation_space(plain):
            issues.append(QcIssue(i, "punctuation_space", "warning",
                                  "Check the space before punctuation.", None, None))

        if not (math.isfinite(start) and math.isfinite(end) and start >= 0 and end >= 0):
            issues.append(QcIssue(
                index=i, code='bad_timing', severity='error',
                message='Segment timing is missing, negative, or invalid.',
                value=None, limit=None
            ))
            # skip other timing checks
        else:
            # Decimal cue boundaries must survive subtraction at large offsets.
            duration = float(Decimal(str(end)) - Decimal(str(start)))
            if duration <= 0:
                issues.append(QcIssue(
                    index=i, code='non_positive_duration', severity='error',
                    message=f'Duration is non-positive: {duration:.3f}s.',
                    value=duration, limit=0.0
                ))
            else:
                words = seg.get("words")
                if isinstance(words, list) and any(
                    isinstance(w, dict) and w.get("timing_estimated") is True for w in words
                ):
                    issues.append(QcIssue(i, "estimated_word", "warning", "Estimated word time", None, None))
                if valid_word_times(seg):
                    if _instant_majority(seg):
                        issues.append(QcIssue(i, "instant_words", "warning",
                                              "Most words in this cue have no duration.", None, None))
                    elif edge := _word_edge(seg, i):
                        issues.append(edge)
                vis_len = prefix_length + visible_length(text)
                cps = vis_len / duration
                if cps > limits.max_cps and not math.isclose(cps, limits.max_cps, rel_tol=1e-14):
                    issues.append(QcIssue(
                        index=i, code='reading_speed', severity='warning',
                        message=f'Reading speed {cps:.1f} characters per second (limit {limits.max_cps}).',
                        value=cps, limit=limits.max_cps
                    ))
                if duration > 0 and duration < limits.min_duration:
                    issues.append(QcIssue(
                        index=i, code='too_short', severity='warning',
                        message=f'Duration {duration:.3f}s is too short (minimum {limits.min_duration}s).',
                        value=duration, limit=limits.min_duration
                    ))
                elif duration > limits.max_duration:
                    issues.append(QcIssue(
                        index=i, code='too_long', severity='warning',
                        message=f'Duration {duration:.3f}s is too long (maximum {limits.max_duration}s).',
                        value=duration, limit=limits.max_duration
                    ))

            if prev_valid_start is not None and prev_valid_end is not None:
                if start < prev_valid_start:
                    issues.append(QcIssue(
                        index=i, code='out_of_order', severity='error',
                        message='Segment starts before the previous segment.',
                        value=start, limit=prev_valid_start
                    ))
                if start < prev_valid_end - 0.001:
                    issues.append(QcIssue(
                        index=i, code='overlap', severity='error',
                        message='Segment overlaps with the previous segment.',
                        value=start, limit=prev_valid_end
                    ))

                gap = float(Decimal(str(start)) - Decimal(str(prev_valid_end)))
                if 0 <= gap < limits.min_gap:
                    issues.append(QcIssue(
                        index=i, code='gap_too_small', severity='warning',
                        message=f'Gap between segments {gap:.3f}s is too small (minimum {limits.min_gap}s).',
                        value=gap, limit=limits.min_gap
                    ))

            prev_valid_start = start
            prev_valid_end = end

        # text checks
        norm_text = ""
        if not has_visible_text(text):
            issues.append(QcIssue(
                index=i, code='empty_text', severity='error',
                message='Text has no visible characters.',
                value=None, limit=None
            ))
        else:
            lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
            non_empty_lines = [line for line in lines if line.strip()]
            if len(non_empty_lines) > limits.max_lines:
                issues.append(QcIssue(
                    index=i, code='too_many_lines', severity='warning',
                    message=f'Segment has {len(non_empty_lines)} lines (limit {limits.max_lines}).',
                    value=len(non_empty_lines), limit=limits.max_lines
                ))

            longest_line = max(visible_length(line) + (0 if idx else prefix_length)
                               for idx, line in enumerate(lines))
            if longest_line > limits.max_line_chars:
                msg = f'Line is too long: {longest_line} characters (limit {limits.max_line_chars}).'
                suggestion: tuple[str, ...] | None = None
                if len(lines) == 1 and isinstance(seg.get("text"), str):
                    # Without usable word data, offer CJK breaks at punctuation
                    # or spaces rather than guessing a break inside a word.
                    suggested = suggest_line_break(
                        text, limits.max_line_chars, limits.max_lines,
                        language=language, segment=seg, word_boundaries=_timed_word_boundaries(seg),
                        prefix_length=prefix_length,
                    )
                    if suggested is not None:
                        msg += ' (a 2-line break fits)'
                        suggestion = tuple(suggested)

                issues.append(QcIssue(
                    index=i, code='line_too_long', severity='warning',
                    message=msg,
                    value=longest_line, limit=limits.max_line_chars,
                    suggestion=suggestion,
                ))

            norm_text = _normalize_text_for_repeated(text)
            if norm_text and prev_norm_text == norm_text:
                issues.append(QcIssue(
                    index=i, code='repeated', severity='warning',
                    message='Text is identical to the previous segment.',
                    value=None, limit=None
                ))

        prev_norm_text = norm_text

    for index in _loop_starts(segments):
        issues.append(QcIssue(index, "cross_cue_loop", "warning",
                              "A phrase repeats across several cues. Check the audio.", None, None))
    # Sort by index, then code
    issues.sort(key=lambda iss: (iss.index, iss.code))
    return issues


def summarize(issues: list[QcIssue]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for iss in issues:
        counts[iss.code] = counts.get(iss.code, 0) + 1

    # Sort keys
    return {k: counts[k] for k in sorted(counts.keys())}


def _wrapped_cue(cue: dict[str, Any], suggestion: Sequence[str]) -> dict[str, Any] | None:
    """Validate that the preview still only replaces a separator in this cue."""
    source = cue.get("text")
    if not isinstance(source, str) or "\r" in source or "\n" in source or len(suggestion) != 2:
        return None
    left, right = suggestion
    if (not has_visible_text(left) or not has_visible_text(right)
            or len(left) + len(right) > len(source)
            or not source.startswith(left) or not source.endswith(right)):
        return None
    separator = source[len(left):len(source) - len(right)]
    if separator.strip(" \t"):
        return None
    updated = {**cue, "text": "\n".join(suggestion)}
    if separator:
        updated.pop("unspaced_break", None)
    else:
        updated["unspaced_break"] = {"offset": len(left.lstrip()), "edge": left[-1] + right[0]}
    return updated


def apply_line_break(
    segments: Sequence[dict[str, Any]],
    index: int,
    suggestion: Sequence[str],
) -> list[dict[str, Any]]:
    """Return a new segment list with ``suggestion`` applied to ``segments[index]``.

    Joins non-empty lines with a single ``"\\n"``. Input segments are never
    mutated; ``start``, ``end``, ``words``, and all other metadata on the
    segment are preserved unchanged.
    """
    if not 0 <= index < len(segments):
        raise IndexError(f"Segment index {index} out of range.")
    updated = _wrapped_cue(segments[index], suggestion)
    if updated is None:
        raise ValueError("Line-break suggestion does not match the cue text.")
    result = list(segments)
    result[index] = updated
    return result


def apply_line_breaks(
    segments: Sequence[dict[str, Any]],
    issues: Sequence[QcIssue],
) -> tuple[list[dict[str, Any]], int]:
    """Apply all line-break suggestions from ``issues`` in one pass.

    Returns ``(new_segments, applied_count)``. Input segments are never
    mutated; timings and ``words`` are preserved unchanged.
    """
    result = list(segments)
    applied = 0
    seen: set[int] = set()
    for issue in issues:
        if issue.code != "line_too_long" or not issue.suggestion:
            continue
        idx = issue.index
        if idx in seen or not 0 <= idx < len(result):
            continue
        updated = _wrapped_cue(result[idx], issue.suggestion)
        if updated is None:
            continue
        result[idx] = updated
        seen.add(idx)
        applied += 1
    return result, applied


def gap_repairs(rows: list[dict], limits: QcLimits) -> tuple[dict[int, float], int]:
    """Plan end-only edits. Count short gaps rejected by the safety checks."""
    changes: dict[int, float] = {}
    skipped = 0
    clocks = []
    for row in rows:
        a, b = row.get("start", math.nan), row.get("end", math.nan)
        if (any(type(t) not in (int, float) for t in (a, b)) or not 0 <= a < b < 2**53 / 1000
                or (clocks and a < clocks[-1][0]) or row.get("locked")
                or "translation" in row or "recognized_text" in row):
            return {}, len(rows)
        clocks.append((Decimal(str(a)), Decimal(str(b))))
    previous = Decimal(0)
    for i, (start, end) in enumerate(clocks[:-1]):
        following = clocks[i + 1][0]
        overlap = start < previous
        previous = max(previous, end)
        if not 0 <= following - end < Decimal("0.083"):
            continue
        target = (int(following * 1000) - 83) / Decimal(1000)
        duration = target - start
        row = rows[i]
        text = row.get("text")
        if (overlap or not isinstance(text, str) or not has_visible_text(text)
                or not Decimal(str(limits.min_duration)) <= duration <= Decimal(str(limits.max_duration))
                or visible_length(speaker_prefix(row)) + visible_length(text) > duration * Decimal(str(limits.max_cps))
                or ("words" in row and (not valid_word_times(row) or row["words"][-1]["end"] > float(target)))):
            skipped += 1
            continue
        changes[i] = float(target)
    return changes, skipped

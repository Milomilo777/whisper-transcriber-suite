"""Transcript editing operations as pure functions."""

from __future__ import annotations

import copy
import math
import re
import string
import struct
import sys
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from core.subtitle_qc import has_visible_text, valid_word_times
from core.writers.base import coerce_seconds, normalize_text, unwrapped_text, words_match_text

class SegmentOpError(ValueError):
    """Raised when a segment operation is rejected."""

def shift(segments: list[dict], seconds: float, *, start_index: int = 0, end_index: int | None = None) -> list[dict]:
    """Shift segments[start_index:end_index] (and their words) by `seconds`. The input is never mutated."""
    if not math.isfinite(seconds):
        raise SegmentOpError(f"Shift amount {seconds} is not finite.")

    if end_index is None:
        end_index = len(segments)

    if not (0 <= start_index <= end_index <= len(segments)):
        raise SegmentOpError("Index out of range.")

    res = copy.deepcopy(segments)

    for i in range(start_index, end_index):
        seg = res[i]
        new_start = seg["start"] + seconds
        new_end = seg["end"] + seconds

        if new_start < 0 or new_end < 0:
            raise SegmentOpError("Shift resulted in negative time.")

        seg["start"] = new_start
        seg["end"] = new_end

        if "words" in seg:
            # "words": null from a hand-edited transcript means no records,
            # like split_at and merge_with_next already treat it.
            for w in seg["words"] or []:
                new_w_start = w["start"] + seconds
                new_w_end = w["end"] + seconds
                if new_w_start < 0 or new_w_end < 0:
                    raise SegmentOpError("Shift resulted in negative word time.")
                w["start"] = new_w_start
                w["end"] = new_w_end

    return res

def linear_sync(segments: list[dict], a: tuple[float, float], b: tuple[float, float]) -> list[dict]:
    """Two-point sync. Input is never mutated."""
    old_a, new_a = a
    old_b, new_b = b

    if old_a == old_b:
        raise SegmentOpError("old_a == old_b in linear_sync.")

    scale = (new_b - new_a) / (old_b - old_a)
    if not (math.isfinite(scale) and scale > 0):
        raise SegmentOpError("Scale must be finite and positive.")

    res = copy.deepcopy(segments)

    for seg in res:
        new_start = new_a + (seg["start"] - old_a) * scale
        new_end = new_a + (seg["end"] - old_a) * scale

        if not math.isfinite(new_start) or not math.isfinite(new_end) or new_start < 0 or new_end < 0:
            raise SegmentOpError("Mapped time is negative or not finite.")

        seg["start"] = new_start
        seg["end"] = new_end

        if "words" in seg:
            # "words": null from a hand-edited transcript means no records,
            # like split_at and merge_with_next already treat it.
            for w in seg["words"] or []:
                new_w_start = new_a + (w["start"] - old_a) * scale
                new_w_end = new_a + (w["end"] - old_a) * scale
                if not math.isfinite(new_w_start) or not math.isfinite(new_w_end) or new_w_start < 0 or new_w_end < 0:
                    raise SegmentOpError("Mapped word time is negative or not finite.")
                w["start"] = new_w_start
                w["end"] = new_w_end

    return res

def _is_cjk(char: str) -> bool:
    if not char:
        return False
    cp = ord(char)
    return (
        0x4E00 <= cp <= 0x9FFF or   # CJK Unified Ideographs
        0x3400 <= cp <= 0x4DBF or   # CJK Unified Ideographs Extension A
        0x3040 <= cp <= 0x309F or   # Hiragana
        0x30A0 <= cp <= 0x30FF      # Katakana
    )

def _hangul(ch: str) -> bool:
    return 0xAC00 <= ord(ch) <= 0xD7A3 or 0x1100 <= ord(ch) <= 0x11FF


def valid_hangul_continuation(marker: object, right: str, left: str | None = None) -> bool:
    """Check the recorded cut against all available cue edges."""
    return (isinstance(marker, str) and len(marker) == 2 and all(_hangul(ch) for ch in marker)
            and right.lstrip().startswith(marker[1])
            and (left is None or left.rstrip().endswith(marker[0])))


def _remember_split(right: dict, text: str, left_part: str, right_part: str,
                    *, translation: bool = False) -> None:
    """Record non-default separators and shared originals of corrected halves."""
    key = "translation_boundary" if translation else "split_boundary"
    legacy = "translation_continuation" if translation else "hangul_continuation"
    right.pop(key, None)
    right.pop(legacy, None)
    separator = " " if len(left_part) + len(right_part) < len(text) else ""
    if separator != cue_separator(left_part, right_part) or (not translation and right.get("recognized_text")):
        edge = left_part[-1] + right_part[0]
        if not separator and all(map(_hangul, edge)):
            right[legacy] = edge
        else:
            right[key] = {"edge": edge, "separator": separator}


def discard_stale_split_edges(segments: list[dict]) -> None:
    """Remove obsolete text copied into the next cue of a new edit revision."""
    for index, cue in enumerate(segments):
        for key, legacy, field in (("split_boundary", "hangul_continuation", "text"),
                                   ("translation_boundary", "translation_continuation", "translation")):
            if key not in cue and legacy not in cue:
                continue
            left = str(segments[index - 1].get(field) or "").rstrip() if index else ""
            right = str(cue.get(field) or "").lstrip()
            for name in (key, legacy):
                if name in cue and not _has_matching_boundary(cue[name], left, right):
                    if segments[index] is cue:
                        segments[index] = cue.copy()
                    segments[index].pop(name)


def _has_matching_boundary(boundary: object, left: str, right: str) -> bool:
    """Return True when a recorded split boundary matches the joined edge."""
    if not left or not right:
        return False
    edge = left[-1] + right[0]
    if isinstance(boundary, dict):
        return boundary.get("edge") == edge and boundary.get("separator") in ("", " ")
    return boundary == edge and _hangul(left[-1]) and _hangul(right[0])


def merge_with_next(segments: list[dict], index: int) -> list[dict]:
    """Merges a segment with the next one. Returns a new list of deep-copied segments."""
    if index < 0 or index >= len(segments) - 1:
        raise SegmentOpError("Index out of range for merge (must not be last segment).")

    left = segments[index]
    right = segments[index + 1]

    if "speaker" in left and "speaker" in right and left["speaker"] != right["speaker"]:
        raise SegmentOpError("Cannot merge segments with different speakers.")

    res = copy.deepcopy(segments)
    new_seg = copy.deepcopy(left)

    new_seg["start"] = min(left["start"], right["start"])
    new_seg["end"] = max(left["end"], right["end"])

    for k, v in right.items():
        if k not in new_seg and k not in ("hangul_continuation", "translation_continuation",
                                          "split_boundary", "translation_boundary", "space_before"):
            new_seg[k] = copy.deepcopy(v)

    new_seg.pop("unspaced_break", None)
    l_text, r_text = unwrapped_text(left), unwrapped_text(right)

    # Join on the whitespace-stripped edges: whisper texts carry a leading
    # space, and stacking it on the joiner made "hello " + " world" come out
    # with three spaces (and hid the Han char from the CJK rule below).
    l_join = l_text.rstrip()
    r_join = r_text.lstrip()

    boundary = right.get("split_boundary", right.get("hangul_continuation"))
    sep = cue_separator(l_join, r_join, continuation=boundary)
    if ((left.get("space_after") is True or right.get("space_before") is True)
            and not _has_matching_boundary(boundary, l_join, r_join)):
        sep = " "
    if right.get("space_after") is not True:
        new_seg.pop("space_after", None)
    new_seg["text"] = l_join + sep + r_join

    if "words" in left or "words" in right:
        # A hand-edited transcript can carry "words": null; merge it like a
        # missing list instead of raising TypeError, as split_at already does.
        new_seg["words"] = copy.deepcopy(left.get("words") or []) + copy.deepcopy(right.get("words") or [])

    has_suspect = False
    suspect_val = False
    suspect_reason = None
    if "suspect" in left:
        has_suspect = True
        suspect_val = suspect_val or left["suspect"]
        if left["suspect"] and "suspect_reason" in left:
            suspect_reason = left["suspect_reason"]
    if "suspect" in right:
        has_suspect = True
        suspect_val = suspect_val or right["suspect"]
        if right["suspect"] and suspect_reason is None and "suspect_reason" in right:
            suspect_reason = right["suspect_reason"]

    if has_suspect:
        new_seg["suspect"] = suspect_val
    if suspect_reason is not None:
        new_seg["suspect_reason"] = suspect_reason
    elif "suspect_reason" in new_seg and not suspect_val:
        del new_seg["suspect_reason"]


    res[index] = new_seg
    del res[index + 1]

    return res

def split_at(segments: list[dict], index: int, char_offset: int) -> list[dict]:
    """Splits a segment text at char_offset. Returns a new list of deep-copied segments."""
    if index < 0 or index >= len(segments):
        raise SegmentOpError("Index out of range.")

    seg = segments[index]
    text = unwrapped_text(seg)

    if char_offset <= 0 or char_offset >= len(text):
        raise SegmentOpError("char_offset out of bounds.")
    if unicodedata.combining(text[char_offset]) != 0:
        raise SegmentOpError("Cannot split before a combining mark.")

    left_text_raw = text[:char_offset]
    right_text_raw = text[char_offset:]

    left_text_stripped = left_text_raw.strip()
    right_text_stripped = right_text_raw.strip()

    if not left_text_stripped or not right_text_stripped:
        raise SegmentOpError("Split would result in empty text part.")

    has_words = "words" in seg and seg["words"]
    words = seg.get("words", [])

    left_end_time = None
    right_start_time = None
    left_words = None
    right_words = None

    if has_words and len(words) > 0:
        words_concat = "".join(w["word"].strip() for w in words)
        text_stripped_concat = text.replace(" ", "")

        covers_text = (words_concat == text_stripped_concat)

        if covers_text:
            char_idx = 0
            word_split_idx = 0
            inside_word = False

            for w_idx, w in enumerate(words):
                w_text = w["word"].strip()
                pos = text.find(w_text, char_idx)
                if pos != -1:
                    end_pos = pos + len(w_text)
                    if pos < char_offset < end_pos:
                        inside_word = True
                        break
                    if end_pos <= char_offset:
                        word_split_idx = w_idx + 1
                    char_idx = end_pos

            if not inside_word:
                if word_split_idx > 0 and word_split_idx < len(words):
                    left_end_time = words[word_split_idx - 1]["end"]
                    right_start_time = words[word_split_idx]["start"]
                    left_words = words[:word_split_idx]
                    right_words = words[word_split_idx:]
                elif word_split_idx == len(words):
                    left_end_time = words[-1]["end"]
                    right_start_time = words[-1]["end"]
                    left_words = words
                    right_words = []
                elif word_split_idx == 0:
                    left_end_time = words[0]["start"]
                    right_start_time = words[0]["start"]
                    left_words = []
                    right_words = words

    if left_end_time is None or right_start_time is None:
        len_l = len(left_text_stripped)
        len_r = len(right_text_stripped)
        ratio = len_l / (len_l + len_r)

        split_point = seg["start"] + (seg["end"] - seg["start"]) * ratio

        if seg["start"] < seg["end"]:
            # Clamp to an interior split point. A duration below the 1e-9
            # slack must share that slack instead of chaining the two 1e-9
            # clamps: the second clamp then pushed the split back before the
            # segment start and the left cue ended before it began.
            slack = min(1e-9, (seg["end"] - seg["start"]) / 2)
            if split_point <= seg["start"]:
                split_point = seg["start"] + slack
            elif split_point >= seg["end"]:
                split_point = seg["end"] - slack

        left_end_time = split_point
        right_start_time = split_point

        if has_words:
            left_words = []
            right_words = []
            for w in words:
                w_mid = (w["start"] + w["end"]) / 2
                if w_mid < left_end_time:
                    left_words.append(w)
                else:
                    right_words.append(w)


    left_seg = copy.deepcopy(seg)
    right_seg = copy.deepcopy(seg)
    left_seg.pop("unspaced_break", None)
    right_seg.pop("unspaced_break", None)
    left_seg.pop("space_after", None)
    right_seg.pop("space_before", None)

    left_seg["text"] = left_text_raw.rstrip()
    right_seg["text"] = right_text_raw.lstrip()
    _remember_split(right_seg, text, left_seg["text"], right_seg["text"])

    left_seg["end"] = left_end_time
    right_seg["start"] = right_start_time

    if "words" in seg:
        left_seg["words"] = copy.deepcopy(left_words) if left_words is not None else []
        right_seg["words"] = copy.deepcopy(right_words) if right_words is not None else []

    res = copy.deepcopy(segments)
    res[index] = left_seg
    res.insert(index + 1, right_seg)

    return res

def delete(segments: list[dict], index: int) -> list[dict]:
    """Deletes the segment at the index. Returns a new list of deep-copied segments."""
    if index < 0 or index >= len(segments):
        raise SegmentOpError("Index out of range.")
    res = copy.deepcopy(segments)
    del res[index]
    return res

def set_text(segments: list[dict], index: int, text: str) -> list[dict]:
    """Sets the text for a segment. Returns a new list of deep-copied segments."""
    if index < 0 or index >= len(segments):
        raise SegmentOpError("Index out of range.")
    res = copy.deepcopy(segments)
    res[index].pop("unspaced_break", None)
    if not valid_hangul_continuation(res[index].get("hangul_continuation"), text or ""):
        res[index].pop("hangul_continuation", None)
    res[index]["text"] = (text or "").rstrip()
    return res

def set_times(segments: list[dict], index: int, start: float, end: float) -> list[dict]:
    """Sets start and end times for a segment. The result is NOT re-sorted; the caller decides."""
    if index < 0 or index >= len(segments):
        raise SegmentOpError("Index out of range.")
    if not math.isfinite(start) or not math.isfinite(end):
        raise SegmentOpError("Times must be finite.")
    if start < 0:
        raise SegmentOpError("Start time must be >= 0.")
    if end <= start:
        raise SegmentOpError("End time must be > start time.")

    res = copy.deepcopy(segments)
    res[index]["start"] = start
    res[index]["end"] = end
    return res


def _cue_clocks(cue: dict) -> tuple[float, float]:
    try:
        start, end = float(cue["start"]), float(cue["end"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise SegmentOpError("Invalid cue timing.") from None
    if not (0 <= start < end < math.inf):
        raise SegmentOpError("Invalid cue timing.")
    return start, end


def retime_viewer_cue(cue: dict, start: float, end: float) -> dict:
    """Move valid word clocks with the cue, clearing timings that cannot be mapped."""
    updated = {**cue, "start": start, "end": end}
    if "words" not in cue:
        return updated
    try:
        old_start, old_end = _cue_clocks(cue)
        if (start, end) == (old_start, old_end):
            return updated
        words = cue["words"]
        if not isinstance(words, list):
            raise SegmentOpError("Invalid word records.")
        mapped = []
        old_duration, new_duration = old_end - old_start, end - start
        for word in words:
            if not isinstance(word, dict):
                raise SegmentOpError("Invalid word record.")
            first, last = float(word["start"]), float(word["end"])
            if not old_start <= first <= last <= old_end:
                raise SegmentOpError("Word timing is outside its cue.")
            mapped.append({
                **word,
                "start": min(end, start + ((first - old_start) / old_duration) * new_duration),
                "end": min(end, start + ((last - old_start) / old_duration) * new_duration),
            })
    except (KeyError, TypeError, ValueError, OverflowError):
        del updated["words"]
    else:
        updated["words"] = mapped
    return updated


def _split_text(text: str, offset: int) -> tuple[str, str]:
    if not 0 < offset < len(text):
        raise SegmentOpError("Choose a boundary inside the text.")
    if (unicodedata.category(text[offset]).startswith("M")
            or text[offset] in "\u200c\u200d" or text[offset - 1] in "\u200c\u200d"):
        raise SegmentOpError("Choose a boundary between characters.")
    left, right = text[:offset].rstrip(), text[offset:].lstrip()
    if not has_visible_text(left) or not has_visible_text(right):
        raise SegmentOpError("Choose a boundary inside the text.")
    return left, right


def mark(segments: list[dict], indices: Iterable[int], marked: bool = True) -> list[dict]:
    """A new list with the cues at *indices* marked as important, or no longer marked.

    The mark is the cue field ``marked: true``. The JSON writer keeps it and the Markdown writer
    puts a star before the line; subtitles and the other formats do not change. The live tab can
    set it the same way on the cue being spoken before it saves its JSON.
    """
    out = list(segments)
    for index in indices:
        cue = {key: value for key, value in out[index].items() if key != "marked"}
        out[index] = {**cue, "marked": True} if marked else cue
    return out


def split_viewer_cue(cue: dict, offset: int, translation_offset: int | None = None) -> list[dict]:
    """Split one cue without copying neighboring cues or losing word records."""
    start, end = _cue_clocks(cue)
    text = unwrapped_text(cue)
    left_text, right_text = _split_text(text, offset)
    ratio = len(left_text.strip()) / (len(left_text.strip()) + len(right_text.strip()))
    left_end = right_start = start + (end - start) * ratio
    left, right = {**cue, "text": left_text}, {**cue, "text": right_text}
    left.pop("unspaced_break", None)
    right.pop("unspaced_break", None)
    left.pop("space_after", None)
    right.pop("space_before", None)
    right.pop("marked", None)
    _remember_split(right, text, left_text, right_text)
    words = cue.get("words")
    if words:
        if not isinstance(words, list) or any(not isinstance(w, dict) for w in words):
            raise SegmentOpError("Invalid word records.")
        labels = ["".join(str(w.get("word") or "").split()) for w in words]
        if not all(labels) or "".join(labels) != "".join(text.split()):
            raise SegmentOpError("Word records do not match cue text.")
        boundary = len("".join(left_text.split()))
        split_index = 0
        length = 0
        for index, label in enumerate(labels, 1):
            length += len(label)
            if length >= boundary:
                if length != boundary:
                    raise SegmentOpError("Choose a boundary between timed words.")
                split_index = index
                break
        left["words"], right["words"] = words[:split_index], words[split_index:]
        try:
            timed_end = float(left["words"][-1]["end"])
            timed_start = float(right["words"][0]["start"])
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        else:
            # Word clocks win only while they keep the halves in order:
            # word records that overlap across the boundary would start the
            # right cue before the left cue ends, so fall back to the
            # character-ratio boundary instead.
            if start < timed_end <= timed_start < end:
                left_end, right_start = timed_end, timed_start
    if left_end <= start or right_start >= end:
        raise SegmentOpError("This cue is too short to split.")
    left.update(start=start, end=left_end)
    right.update(start=right_start, end=end)
    translation = cue.get("translation")
    if translation:
        if not isinstance(translation, str) or translation_offset is None:
            raise SegmentOpError("Choose a boundary in both texts.")
        left["translation"], right["translation"] = _split_text(translation, translation_offset)
        _remember_split(right, translation, left["translation"], right["translation"], translation=True)
    return [left, right]


#: Seconds without a word that divide a decoded cue; a shorter pause is ordinary slow speech.
LONG_PAUSE_S = 5.0
SHORT_LINE_S = 0.5


def tidy_decoded_times(segments: list[dict], *, protected: Callable[[str, int], bool] | None = None) -> list[dict]:
    """Decoded cues that leave the screen when the speech stops: a new list, every word kept in order.

    A cue whose word times show a pause of :data:`LONG_PAUSE_S` is divided there, and a cue that ends
    after the next one begins (a guessed end behind the decoded window) ends where that one begins.
    """
    try:
        divided = [part for cue in segments for part in _split_at_pauses(cue, protected)]
        out = []
        for cue, following in zip(divided, [*divided[1:], None]):
            limit = math.inf if following is None else following["start"]
            out.append(_within(cue, cue["start"], limit) if cue["start"] < limit < cue["end"] else cue)
        return out
    except (AttributeError, KeyError, TypeError, OverflowError):  # a damaged checkpoint: its text matters more
        return list(segments)


def _within(cue: dict, first: float, last: float) -> dict:
    cue = {**cue, "start": max(cue["start"], first), "end": min(cue["end"], last)}
    if cue.get("words"):
        cue["words"] = [{**w, "start": min(max(w["start"], first), last), "end": min(max(w["end"], first), last)}
                        for w in cue["words"]]
    return cue


def _split_at_pauses(cue: dict, protected: Callable[[str, int], bool] | None) -> list[dict]:
    words = list(cue.get("words") or [])
    done: list[dict] = []
    first = 0  # of the words in ``cue``, which is what is left of the decoded one
    for index in range(1, len(words)):
        word, following = words[index - 1], words[index]
        if following["start"] - word["end"] < LONG_PAUSE_S:
            continue
        # A word without a length takes some of the pause: a line needs a length.
        if word["end"] <= cue["start"]:
            word = {**word, "end": cue["start"] + SHORT_LINE_S}
        if cue["end"] <= following["start"]:
            following = {**following, "start": cue["end"] - SHORT_LINE_S}
        timed = [*words[:index - 1], word, following, *words[index + 1:]]
        whole = {**cue, "words": timed[first:]}
        # A mark alone stays with its words.
        if not _spoken(words[index:]):
            return [*done, _within(whole, cue["start"], word["end"])]
        if not _spoken(words[first:index]):
            cue = _within(whole, following["start"], cue["end"])
            words = [*timed[:first], *cue["words"]]
            continue
        text, letters = str(cue["text"]), sum(len("".join(w["word"].split())) for w in words[first:index])
        offset = next((at for at in range(len(text)) if len("".join(text[:at].split())) == letters), 0)
        if protected and protected(text, offset):
            continue
        try:
            left, right = split_viewer_cue(whole, offset)
        except SegmentOpError:
            continue  # the words do not spell the text
        if (left["end"], right["start"]) != (word["end"], following["start"]):
            continue
        done.append(left)
        cue, words, first = right, timed, index
    return [*done, cue]


def _spoken(words: list[dict]) -> bool:
    return any(ch.isalnum() for w in words for ch in w["word"])


def join_viewer_cues(left: dict, right: dict) -> dict:
    """Join a pair if a single cue can represent their metadata."""
    changing = {"start", "end", "text", "words", "translation", "suspect", "suspect_reason",
                "unspaced_break", "hangul_continuation", "translation_continuation",
                "split_boundary", "translation_boundary", "recognized_text", "marked"}
    for field in {"speaker", "language"} | ((left.keys() & right.keys()) - changing):
        if left.get(field) != right.get(field):
            raise SegmentOpError("Cue metadata differs.")
    pair = []
    for cue in (left, right):
        start, end = _cue_clocks(cue)
        if not isinstance(cue.get("translation", ""), str):
            raise SegmentOpError("Invalid paired text.")
        words = cue.get("words")
        if words is not None and not isinstance(words, list):
            raise SegmentOpError("Invalid word records.")
        normalized = {**cue, "start": start, "end": end}
        if words is None:
            normalized.pop("words", None)
        pair.append(normalized)
    joined = merge_with_next(pair, 0)[0]
    if "recognized_text" in joined:
        # Both halves of a split cue carry the whole recognised line: keep it once.
        first, second = (str(cue.get("recognized_text") or unwrapped_text(cue)).strip() for cue in pair)
        boundary = right.get("split_boundary", right.get("hangul_continuation"))
        shared = (left.get("recognized_text") and left.get("recognized_text") == right.get("recognized_text")
                  and _has_matching_boundary(boundary, unwrapped_text(left).rstrip(), unwrapped_text(right).lstrip()))
        joined["recognized_text"] = first if shared else first + cue_separator(first, second) + second
    if left.get("marked") is True or right.get("marked") is True:
        joined["marked"] = True
    if "words" in joined and not words_match_text(joined):
        del joined["words"]
    if "translation" in left or "translation" in right:
        translations = [{"start": 0, "end": 1, "text": cue.get("translation", ""),
                         "split_boundary": cue.get("translation_boundary", cue.get("translation_continuation"))}
                        for cue in pair]
        joined["translation"] = merge_with_next(translations, 0)[0]["text"]
    return joined


@dataclass(frozen=True)
class ReadingParagraph:
    start: float
    speaker: str
    text: str
    #: (where it begins in ``text``, its number) of each cue in the paragraph.
    lines: tuple[tuple[int, int], ...] = field(default=(), compare=False)

    def display_text(self) -> str:
        return f"{self.speaker}: {self.text}" if self.speaker else self.text


_PARAGRAPH_LIMIT = 420
_SENTENCE_ENDS = ".!?\u061f\u3002\uff01\uff1f"
_MARKDOWN_ESCAPES = str.maketrans({char: "\\" + char for char in string.punctuation})


_UNSPACED_RANGES = {
    "th": (0x0E00, 0x0E7F), "lo": (0x0E80, 0x0EFF),
    "km": (0x1780, 0x17FF), "my": (0x1000, 0x109F),
}


def remember_edge_spaces(cue: dict, raw: str) -> None:
    """Remember explicit separators where the script otherwise joins without a space."""
    text = raw.strip()
    if not text or text == raw:
        return
    for key, edge, char in (("space_before", raw[0], text[0]), ("space_after", raw[-1], text[-1])):
        if edge.isspace() and (_is_cjk(char) or any(lo <= ord(char) <= hi for lo, hi in _UNSPACED_RANGES.values())):
            cue[key] = True


def cue_separator(left: str, right: str, language: object = None, *, continuation: object = None) -> str:
    """Separator between two cues whose outer whitespace has been stripped."""
    def east_asian(char: str) -> bool:
        return _is_cjk(char) or (unicodedata.category(char).startswith("P")
                                 and (0x3000 <= ord(char) <= 0x303F or 0xFF01 <= ord(char) <= 0xFF60))

    if not left or not right:
        return ""
    if (isinstance(continuation, dict) and continuation.get("edge") == left[-1] + right[0]
            and continuation.get("separator") in ("", " ")):
        return continuation["separator"]
    if left[-1].isdecimal() and right[0].isdecimal():
        return " "
    if continuation == left[-1] + right[0] and _hangul(left[-1]) and _hangul(right[0]):
        return ""
    if east_asian(left[-1]) and east_asian(right[0]):
        return ""
    # Only provide a language when the original edges are available. Viewer
    # splits trim the explicit spaces that can separate Thai phrases.
    if isinstance(language, str):
        bounds = _UNSPACED_RANGES.get(language.lower().replace("_", "-").split("-", 1)[0])
        if bounds and all(bounds[0] <= ord(ch) <= bounds[1] for ch in (left[-1], right[0])):
            return ""
    return " "


def _reading_chunks(text: str):
    while len(text) > _PARAGRAPH_LIMIT:
        boundary = text.rfind(" ", _PARAGRAPH_LIMIT // 2, _PARAGRAPH_LIMIT + 1)
        if boundary < 0:
            boundary = _PARAGRAPH_LIMIT
            while boundary > 1 and unicodedata.category(text[boundary]).startswith("M"):
                boundary -= 1
        yield text[:boundary].rstrip()
        text = text[boundary:].lstrip()
    if text:
        yield text


def reading_paragraphs(segments: list[dict]) -> list[ReadingParagraph]:
    """Group transcript text once for both the viewer and paragraph exports."""
    paragraphs: list[ReadingParagraph] = []
    text = speaker = ""
    start = last_end = 0.0
    sentences = 0
    space_after = False
    lines: list[tuple[int, int]] = []
    for number, cue in enumerate(segments):
        cue_start = coerce_seconds(cue.get("start"))
        cue_end = max(cue_start, coerce_seconds(cue.get("end"), cue_start))
        cue_speaker = normalize_text(cue.get("speaker"))
        for index, chunk in enumerate(_reading_chunks(normalize_text(unwrapped_text(cue)))):
            boundary = cue.get("split_boundary", cue.get("hangul_continuation")) if index == 0 else None
            sep = cue_separator(text, chunk, continuation=boundary)
            if (index == 0 and (space_after or cue.get("space_before") is True)
                    and not _has_matching_boundary(boundary, text, chunk)):
                sep = " "
            space_after = cue.get("space_after") is True
            combined = text + sep + chunk
            if text and (cue_speaker != speaker or cue_start - last_end > 2.0
                         or sentences >= 4 or len(combined) > _PARAGRAPH_LIMIT):
                paragraphs.append(ReadingParagraph(start, speaker, text, tuple(lines)))
                text, sentences, lines = "", 0, []
            if not text:
                start, speaker, last_end = cue_start, cue_speaker, cue_end
            if not lines or lines[-1][1] != number:
                lines.append((len(text + sep) if text else 0, number))
            text = combined if text else chunk
            last_end = max(last_end, cue_end)
            sentences += sum(char in _SENTENCE_ENDS for char in chunk)
    if text:
        paragraphs.append(ReadingParagraph(start, speaker, text, tuple(lines)))
    return paragraphs


def render_reading(paragraphs: list[ReadingParagraph], format_key: str) -> str:
    rows = [p.display_text() for p in paragraphs]
    if format_key == "md":
        rows = [row.translate(_MARKDOWN_ESCAPES) for row in rows]
    return "\n\n".join(rows) + ("\n" if rows else "")


@dataclass(frozen=True)
class ComparisonBlock:
    start: float
    original: str
    result: str


_TimedText = tuple[float, str]


def _comparison_rows(left: list[_TimedText], right: list[_TimedText]) -> list[ComparisonBlock]:
    """Split a connected overlap only where both revisions agree on cue order."""
    def span(a: list[_TimedText], b: list[_TimedText]) -> ComparisonBlock:
        start = min(side[0][0] for side in (a, b) if side)
        return ComparisonBlock(start, "\n".join(t for _, t in a), "\n".join(t for _, t in b))

    if min(len(left), len(right)) < 3 or len(left) * len(right) > 250_000:
        return [span(left, right)]

    def unique(side: list[_TimedText]) -> dict[str, int]:
        positions: dict[str, int] = {}
        for index, (_, text) in enumerate(side):
            positions[text] = -1 if text in positions else index
        return {text: i for text, i in positions.items() if i >= 0}

    other = unique(right)
    pairs = [(i, other[t]) for t, i in unique(left).items() if t in other]
    # Exclude both ends of every crossing, including nested crossings.
    later_min = [len(right)] * len(pairs)
    for k in range(len(pairs) - 2, -1, -1):
        later_min[k] = min(later_min[k + 1], pairs[k + 1][1])
    earlier_max = -1
    offsets: dict[tuple[int, int], float] = {}
    for k, (i, j) in enumerate(pairs):
        if earlier_max < j < later_min[k]:
            offsets[i, j] = right[j][0] - left[i][0]
        earlier_max = max(earlier_max, j)

    rows: list[ComparisonBlock] = []
    a = b = 0
    # Decimal timestamps can round just above either inclusive limit.
    epsilon = 1e-9
    for (i, j), offset in offsets.items():
        if abs(offset) > 10 + epsilon and not any(
            abs(offset - offsets.get((i + step, j + step), math.inf)) <= 3 + epsilon
            for step in (-1, 1)
        ):
            continue
        if a < i or b < j:
            rows.append(span(left[a:i], right[b:j]))
        rows.append(span(left[i:i + 1], right[j:j + 1]))
        a, b = i + 1, j + 1
    if a < len(left) or b < len(right):
        rows.append(span(left[a:], right[b:]))
    if any(prev.start > cur.start for prev, cur in zip(rows, rows[1:])):
        return [span(left, right)]
    return rows


def compare_time_blocks(original: list[dict], result: list[dict]) -> list[ComparisonBlock]:
    """Align overlapping cues from different versions without dropping any cue."""
    entries: list[tuple[float, float, int, str]] = []
    for side, segments in enumerate((original, result)):
        for cue in segments:
            text = normalize_text(unwrapped_text(cue))
            if text:
                start = coerce_seconds(cue.get("start"))
                end = max(start, coerce_seconds(cue.get("end"), start))
                entries.append((start, end, side, text))
    entries.sort(key=lambda entry: entry[0])
    blocks: list[ComparisonBlock] = []
    start = end = 0.0
    sides: tuple[list[_TimedText], list[_TimedText]] = ([], [])
    for cue_start, cue_end, side, text in entries:
        if not any(sides):
            start, end = cue_start, cue_end
        elif cue_start >= end and cue_start != start:
            blocks.extend(_comparison_rows(*sides))
            sides = ([], [])
            start, end = cue_start, cue_end
        sides[side].append((cue_start, text))
        end = max(end, cue_end)
    if any(sides):
        blocks.extend(_comparison_rows(*sides))
    return blocks


class History:
    """Bounded undo and redo for cue-list revisions.

    Defaults to detached copies. A copy-on-write caller may share revisions
    using an identity copier if it never mutates a committed revision.
    An optional byte budget limits retained undo data, always allowing
    one undo of an oversized edit if capacity permits.
    """

    def __init__(self, initial: list[dict], capacity: int = 200, *,
                 max_bytes: int | None = None,
                 copy_state: Callable[[list[dict]], list[dict]] = copy.deepcopy):
        self._capacity = capacity
        self._max_bytes = max_bytes
        self._copy_state = copy_state
        self._undo_stack: list[tuple[list[dict], str | None, int]] = [(copy_state(initial), None, 0)]
        self._redo_stack: list[tuple[list[dict], str | None, int]] = []

    @staticmethod
    def _undo_bytes(previous: list[dict], current: list[dict]) -> int:
        """Estimate the cost of keeping the older side of this edit.

        Count occupied list slots, copied rows and their common payloads.
        Insertions and deletions can move shared rows to different indices.
        """
        size = len(previous) * struct.calcsize("P")
        moved = {id(row) for row in current} if len(previous) != len(current) else set()
        for i, row in enumerate(previous):
            new = current[i] if i < len(current) else {}
            if row is new or id(row) in moved:
                continue
            size += sys.getsizeof(row)
            text = row.get("text")
            if isinstance(text, str) and text is not new.get("text"):
                size += sys.getsizeof(text)
            words = row.get("words")
            if isinstance(words, list) and words is not new.get("words"):
                size += sys.getsizeof(words) + sum(map(sys.getsizeof, words))
        return size

    def push(self, segments: list[dict], label: str):
        """Records a new state. Input is never mutated."""
        state = self._copy_state(segments)
        stack = self._undo_stack
        if self._max_bytes is not None:
            # A branch replaces the cost of the discarded redo path.
            previous, action, _ = stack[-1]
            stack[-1] = previous, action, self._undo_bytes(previous, state)
        stack.append((state, label, 0))
        self._redo_stack.clear()
        if len(stack) > self._capacity + 1:
            stack.pop(0)
        if self._max_bytes is not None:
            total = sum(cost for _, _, cost in stack)
            while len(stack) > 2 and total > self._max_bytes:
                total -= stack.pop(0)[2]

    def undo(self) -> list[dict]:
        """Undo the last operation and return the restored revision."""
        if not self.can_undo:
            raise SegmentOpError("Nothing to undo.")
        self._redo_stack.append(self._undo_stack.pop())
        return self._copy_state(self._undo_stack[-1][0])

    def redo(self) -> list[dict]:
        """Redo the last operation and return its revision."""
        if not self.can_redo:
            raise SegmentOpError("Nothing to redo.")
        self._undo_stack.append(self._redo_stack.pop())
        return self._copy_state(self._undo_stack[-1][0])

    @property
    def can_undo(self) -> bool:
        return len(self._undo_stack) > 1

    @property
    def can_redo(self) -> bool:
        return len(self._redo_stack) > 0

    @property
    def undo_label(self) -> str | None:
        if self.can_undo:
            return self._undo_stack[-1][1]
        return None

    @property
    def redo_label(self) -> str | None:
        if self.can_redo:
            return self._redo_stack[-1][1]
        return None



def repair_word_times(cue: dict) -> dict | None:
    """Preview one internal clock repair without changing the source revision."""
    from statistics import median

    words = cue.get("words")
    if (cue.get("translation") or cue.get("recognized_text") or not isinstance(words, list)
            or len(words) < 3 or not words_match_text(cue)):
        return None

    def valid(t: object) -> bool:
        return isinstance(t, (float, int)) and not isinstance(t, bool) and 0 <= t < math.inf

    low, high = cue.get("start", math.nan), cue.get("end", math.nan)
    if not valid(low) or not valid(high) or low >= high:
        return None
    speakers = set()
    missing = []
    durations = []
    for i, word in enumerate(words):
        if (not isinstance(word, dict) or word.get("timing_estimated")
                or not isinstance(word.get("word"), str) or not any(c.isalnum() for c in word["word"])):
            return None
        for speaker in (cue.get("speaker"), word.get("speaker")):
            if speaker:
                if not isinstance(speaker, str):
                    return None
                speakers.add(speaker.strip())
        for key in ("start", "end"):
            if word.get(key) is None:
                missing.append((i, key))
            elif not valid(word[key]) or not low <= word[key] <= high:
                return None
        if word.get("start") is not None and word.get("end") is not None:
            if word["end"] <= word["start"]:
                return None
            durations.append(word["end"] - word["start"])
    if len(speakers) > 1 or len(durations) < 3 or len(missing) > 1:
        return None

    result = dict(cue, words=words.copy())

    def replace(index: int, key: str, time: float) -> None:
        updated: dict = dict(words[index], timing_estimated=True)
        updated[key] = time
        updated.pop("probability", None)
        updated.pop("confidence", None)
        result["words"][index] = updated

    if missing:
        i, key = missing[0]
        if not 0 < i < len(words) - 1:
            return None
        replace(i, key, words[i-1]["end"] if key == "start" else words[i+1]["start"])
        repaired = result["words"][i]
        duration = repaired["end"] - repaired["start"]
        if not .04 - 1e-9 <= duration <= min(1., 2 * median(durations)) + 1e-9:
            return None
    else:
        overlaps = [i for i in range(1, len(words)) if words[i-1]["end"] > words[i]["start"]]
        if len(overlaps) != 1:
            return None
        i = overlaps[0]
        left, right = words[i-1], words[i]
        if (left["end"] - right["start"] > .08 + 1e-9
                or left["start"] >= right["start"] or left["end"] >= right["end"]):
            return None
        middle = round((left["end"] + right["start"]) / 2, 3)
        if min(middle - left["start"], right["end"] - middle) < .04 - 1e-9:
            return None
        replace(i-1, "end", middle)
        replace(i, "start", middle)
    return result if valid_word_times(result, positive=True) else None


def corrected_words(seg: dict, text: str) -> list[dict] | None:
    """Retain measured spans for one unambiguous manual correction."""
    old = seg.get("text")
    if (not isinstance(old, str) or seg.get("unspaced_break")
            or "translation" in seg or "recognized_text" in seg
            or not valid_word_times(seg, positive=True)):
        return None
    words = seg["words"]
    before, after = old.split(), text.split()
    if (len(words) < 2 or len(words) != len(after)
            or before != [w["word"].strip() for w in words]
            or re.split(r"\S+", old) != re.split(r"\S+", text)):
        return None
    changes = [i for i, pair in enumerate(zip(before, after)) if pair[0] != pair[1]]
    if len(changes) != 1:
        return None
    i = changes[0]
    for token in (before[i], after[i]):
        if not any(c.isalnum() for c in token) or token in before[max(0, i-1):i] + before[i+1:i+2]:
            return None
    result = words.copy()
    record = result[i] = words[i].copy()
    record["word"] = record["word"].replace(before[i], after[i], 1)
    for key in ("probability", "confidence", "tokens", "token_ids", "token_id", "token"):
        record.pop(key, None)
    return result if words_match_text(dict(seg, text=text, words=result)) else None

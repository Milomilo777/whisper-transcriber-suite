"""Join the saved lines of an interrupted transcription to the newly decoded rest.

A saved position is the end of a line as Whisper timed it, often a fraction of a second before the
last word is over. Decoding exactly from there gives the model a stray syllable without context, and
near the end of a file it then writes a stock phrase nobody said ("Thanks for watching").

A resume therefore starts a few saved lines earlier, so the model hears whole sentences, and
:func:`new_lines` leaves out what is saved already. The text decides where the new part begins; the
times settle a tie, forbid dropping words that begin clearly after the saved position and forbid
keeping words that are over before it. When
the two readings do not agree, the caller decodes from the saved position itself.
"""
# Adapted from ufal/whisper_streaming (https://github.com/ufal/whisper_streaming) — repeated audio
# before the last confirmed word, whose text is matched and dropped from the new reading.
from __future__ import annotations

import copy
import math
import re
import unicodedata
from functools import lru_cache
from typing import Any, Callable, Iterable, Iterator, Sequence

#: Seconds of saved speech heard again. One short line is too little context for the model.
OVERLAP_S = 5.0
#: Never go back further than one long Whisper line.
MAX_OVERLAP_S = 35.0
#: How long after the saved position a repeated word may still begin.
_LATE_S = 1.0
#: How long after the saved position a word that began before it may end and still count as old.
_OLD_S = 0.1
#: What a second between a word and the side of the saved position it is put on counts, in words:
#: engine times, estimated times.
_TIME_COST = (1.0, 0.3)
#: Below one word: the times never outvote the text.
_MAX_TIME_COST = 0.9
#: A word that one reading writes as two, in words.
_JOIN_COST = 0.5
#: A cut inside a line whose words the engine did not time: its place is an estimate, a line's end is not.
_DIVIDE_COST = 0.2
#: Another word in the place of a saved one: a little more than a saved word that was not heard again, so
#: that a new word is not taken for it.
_OTHER_WORD = 1.1
#: Share of the saved words that may differ between the two readings.
MAX_DIFFERENCE = 0.6
#: The second reading may miss the start of the saved words; then the rest must agree better and be this long.
_MAX_REST_DIFFERENCE = 0.3
_MIN_REST_WORDS = 4
#: Punctuation that belongs to the word after it.
_OPENING = ("Ps", "Pi", "Pd", "Sc", "Sm")
_MEASURES = "%％٪‰‱°℃℉"

# Scripts written without spaces between words: every character may start the new part.
_UNSPACED = re.compile("[\u0e00-\u0eff\u0f00-\u0fff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")

# A number or a Latin word inside them stays whole.
_CHARACTERS = re.compile(r"[\dA-Za-z]+(?:[.,:]\d+)*|.", re.DOTALL)
_STOPS = ".!?\u2026\u3002\uff01\uff1f\u061f\u06d4\u0964\u0965"
_SENTENCE_END = re.compile(rf"[{_STOPS}]\W*$")
#: "30%." and "$5." at the end of the saved text: the other reading may write the unit as a word.
#: Percent, per mille, degree and currency signs only, not brackets, quotes or a hyphen.
_UNIT = "%\u066a\u2030\u2031\u00b0$\u00a2-\u00a5\u20a0-\u20cf\ufdfc\uff05\uff04"
_SPELT_OUT = re.compile(rf"(?:\d\s*([{_UNIT}])|([{_UNIT}])\s*\d[\d.,]*)\W*$")
_CLAUSE_END = re.compile(rf"[{_STOPS},:;\u060c\u061b\u3001\uff0c\uff1a\uff1b]\W*$")


def _letters(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in norm if ch.isalnum() or unicodedata.category(ch).startswith("M"))


def _words(text: str) -> list[str]:
    """The words of ``text`` for a comparison. Engines cut "plaira-t-il" and "l'air" in different places,
    so a hyphen or an apostrophe always ends a word here."""
    return [word for part in _split(text) for piece in re.split(r"[-\u2010\u2011'\u2019]", part)
            if (word := _letters(piece))]


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def overlap(saved: Sequence[Any], cursor: float) -> tuple[float, str]:
    """Where to start decoding for a resume at ``cursor``, and the saved text from there on.

    ``(cursor, "")`` means that there is nothing to recognise again.
    """
    begin, text = cursor, ""
    for line in reversed(saved):
        start = _number(line.get("start")) if isinstance(line, dict) else None
        if start is None or start < 0 or cursor - start > MAX_OVERLAP_S:
            break
        begin, text = min(begin, start), f"{line.get('text') or ''} {text}"
        if cursor - begin >= OVERLAP_S and _letters(text):
            break
    return (begin, text) if begin < cursor and _letters(text) else (cursor, "")


def _clocked(item: Any) -> bool:
    start, end = _number(getattr(item, "start", None)), _number(getattr(item, "end", None))
    return start is not None and end is not None and 0 <= start <= end


def _opens(text: str) -> bool:
    """A detached prefix must survive the cut, including a directional mark before a sign."""
    ch = (text.strip() or " ")[0]
    return (unicodedata.category(ch) in _OPENING
            or ch in _MEASURES + "'’＇\u200c\u200d\u061c\u200e\u200f")


def _split(text: str) -> list[str]:
    """``text`` in words, or in characters where the script has no spaces; nothing is dropped."""
    parts: list[str] = []
    for token in re.findall(r"\s*\S+\s*$|\s*\S+", text):
        if not _UNSPACED.search(token):
            parts.append(token)
            continue
        for part in _CHARACTERS.findall(token):
            ch = part[0]
            if parts and not ch.isspace() and not ch.isalnum() and not _opens(ch):
                parts[-1] += part
            else:
                parts.append(part)
    return parts


#: Text, start, and the engine's own limits for both ends: those of the word, or of its line when the
#: engine timed no words and the start is an estimate.
_Piece = tuple[str, float, float, float]


def _pieces(segment: Any) -> list[_Piece]:
    words = getattr(segment, "words", None)
    if words:
        return [(str(w.word or ""), float(w.start), float(w.start), float(w.end)) for w in words]
    text, start = str(getattr(segment, "text", "") or ""), float(segment.start)
    end = float(segment.end)
    step = (end - start) / max(1, len(text))
    out, at = [], 0
    for part in _split(text):
        # A checkpoint can end just before a Persian half-space.
        for chunk in re.split(r"(?<=\w)(?=\u200c)", part):
            out.append((chunk, start + at * step, start, end))
            at += len(chunk)
    return out


@lru_cache(maxsize=65536)
def _difference(a: str, b: str) -> float:
    """0 for the same word, up to 0.5 for a similar one, ``_OTHER_WORD`` for another one."""
    if a == b:
        return 0.0
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        diagonal, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            diagonal, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, diagonal + (x != y))
    share = row[-1] / max(len(a), len(b))
    return share if share <= 0.5 else _OTHER_WORD


def _is_over(piece: _Piece, cursor: float) -> bool:
    """Whether the engine's times put ``piece`` before the saved position."""
    _text, _start, earliest, latest = piece
    return latest <= cursor or (latest <= cursor + _OLD_S and earliest < cursor - _OLD_S)


def _exact_prefix(saved: str, pieces: Sequence[_Piece], cursor: float) -> int | None:
    """Don't let estimated times or a missing full stop swallow words after a complete match."""
    def wording(text: str) -> str:
        # Ignore punctuation and spacing, but keep symbols. "30%" read as
        # "30" may still need "percent" and belongs in the fuzzy match below.
        text = unicodedata.normalize("NFKC", text).casefold()
        return "".join(ch for ch in text if ch.isalnum() or unicodedata.category(ch)[0] in "MS"
                       or ch in "%\u066a\u2030\u2031")

    wanted, at = wording(saved), 0
    for count, (text, _, earliest, _) in enumerate(pieces, 1):
        word = wording(text)
        if earliest > cursor + _LATE_S or not wanted.startswith(word, at):
            break
        at += len(word)
        if word and at == len(wanted):
            return count
    return None


def _sentence_end(count: int, pieces: Sequence[_Piece], cursor: float) -> int:
    """The end of the sentence or line that a cut after ``count`` pieces divides, if that is nearer to the
    saved position: "30 percent." for a saved "30%." would leave "percent." as a new line."""
    def ends(at: int) -> bool:
        return bool(at >= len(pieces) or pieces[at][2:] != pieces[at - 1][2:] or _CLAUSE_END.search(pieces[at - 1][0]))

    end = count
    while end and not ends(end):
        end += 1
    if end == count:
        return count
    at = pieces[end][1] if end < len(pieces) and pieces[end][2:] == pieces[end - 1][2:] else pieces[end - 1][3]
    return end if abs(at - cursor) < abs(pieces[count][1] - cursor) else count


def _saved_pieces(
    saved_text: str, pieces: Sequence[_Piece], cursor: float, estimated: bool,
) -> int | None:
    """How many of ``pieces`` repeat ``saved_text``; None when the two readings do not agree."""
    saved = _words(saved_text)
    count, edits = _aligned(saved, pieces, cursor, estimated)
    if edits <= MAX_DIFFERENCE * len(saved):
        return count
    # Steps small enough that one of them stays within the allowed difference.
    size = len(saved) * 5 // 6
    while size >= _MIN_REST_WORDS:
        count, edits = _aligned(saved[-size:], pieces, cursor, estimated)
        if edits <= _MAX_REST_DIFFERENCE * size:
            return count
        size = size * 5 // 6
    return None


def _aligned(
    saved: Sequence[str], pieces: Sequence[_Piece], cursor: float, estimated: bool,
) -> tuple[int, float]:
    """The likeliest number of ``pieces`` that repeat all the ``saved`` words, and how many words differ."""
    pairs = ["", *map("".join, zip(saved, saved[1:]))]
    # row[i] = cost of turning the first i saved words into the words read so far.
    before: list[float] = []
    row = [float(i) for i in range(len(saved) + 1)]
    heard, read = "", 0
    edits = [row[-1]]

    def time_cost(count: int) -> float:
        late = pieces[count - 1][1] - cursor if count else 0.0
        early = cursor - pieces[count][1] if count < len(pieces) else 0.0
        # Pieces of one line share its limits.
        divided = estimated and 0 < count < len(pieces) and pieces[count - 1][2:] == pieces[count][2:]
        return min(_MAX_TIME_COST, _TIME_COST[estimated] * max(0.0, late, early)) + _DIVIDE_COST * divided

    for text, _start, earliest, _latest in pieces:
        if earliest > cursor + _LATE_S:
            break
        # Each word more than the saved ones costs at least _JOIN_COST, so no later cut can be better.
        if (read - len(saved)) * _JOIN_COST > min(edits) + _MAX_TIME_COST + _DIVIDE_COST:
            break
        for word in _words(text):
            read += 1
            new = [row[0] + 1]
            for i, wanted in enumerate(saved, 1):
                # A single character (text without spaces) is the same or not; two of them are never joined.
                single = len(word) == 1 == len(wanted)
                if single:
                    other = 0.0 if wanted == word else _OTHER_WORD
                else:
                    other = _difference(wanted, word)
                cost = min(row[i] + 1, new[i - 1] + 1, row[i - 1] + other)
                # One reading may write as two words what the other joins.
                joined = _difference(pairs[i - 1], word) if i > 1 and not single else 1.0
                if joined < 1:
                    cost = min(cost, row[i - 2] + _JOIN_COST + joined)
                joined = _difference(wanted, heard + word) if before and not single else 1.0
                if joined < 1:
                    cost = min(cost, before[i - 1] + _JOIN_COST + joined)
                new.append(cost)
            before, row, heard = row, new, word
        # A mark alone is no place to cut.
        edits.append(row[-1] if _letters(text) else math.inf)
    best = min(range(len(edits)), key=lambda count: (edits[count] + time_cost(count), count))
    return best, edits[best]


def _changed(item: Any, **changes: Any) -> Any:
    if hasattr(item, "_replace"):
        return item._replace(**changes)
    result = copy.copy(item)
    for name, value in changes.items():
        setattr(result, name, value)
    return result


def _rest(segment: Any, skip: int, pieces: Sequence[_Piece], cursor: float) -> Any | None:
    """``segment`` without its first ``skip`` pieces, starting no earlier than ``cursor``."""
    # A mark goes with the word before it, unless it opens the next one.
    while 0 < skip < len(pieces) and not _letters(pieces[skip][0]) and not _opens(pieces[skip][0]):
        skip += 1
    text = "".join(piece[0] for piece in pieces[skip:])
    if skip and not _letters(text) and not any(ch in _MEASURES for ch in text):
        return None
    start = max(cursor, pieces[skip][1] if skip else float(segment.start))
    if not skip and start == segment.start:
        return segment
    changes: dict[str, Any] = {"start": start, "end": max(start, float(segment.end))}
    if skip:
        changes["text"] = text
    words = getattr(segment, "words", None)
    if words:
        changes["words"] = [
            w if w.start >= start else _changed(w, start=start, end=max(start, float(w.end))) for w in words[skip:]
        ]
    return _changed(segment, **changes)


def new_lines(
    segments: Iterable[Any], saved_text: str, cursor: float, again: Callable[[], Iterable[Any]],
) -> Iterator[Any]:
    """Yield what ``segments`` say after ``saved_text``, which ends at ``cursor`` on their timeline.

    ``again()`` decodes from ``cursor`` itself; it is used when the saved text is not recognised.
    """
    source = iter(segments)
    if not saved_text:
        yield from source
        return
    held: list[Any] = []
    pieces: list[list[_Piece]] = []
    failure: Exception | None = None
    try:
        for segment in source:
            held.append(segment)
            if not all(map(_clocked, (segment, *(getattr(segment, "words", None) or ())))):
                pieces.append([])  # Broken times: the caller's own check decides about this line.
                break
            pieces.append(_pieces(segment))
            if float(segment.start) > cursor + _LATE_S:
                break
    except Exception as error:  # noqa: BLE001 - raised again below, after the finished lines
        failure = error
    heard = [piece for group in pieces for piece in group]
    if heard and heard[0][2] >= cursor:
        saved_text = ""  # Nothing before the saved position was heard, so nothing was heard again.
    estimated = not all(getattr(segment, "words", None) for segment in held)
    skip = _exact_prefix(saved_text, heard, cursor) if estimated and saved_text else None
    if skip is None:
        skip = _saved_pieces(saved_text, heard, cursor, estimated)
        if skip and estimated and _SENTENCE_END.search(saved_text):
            spelt = _SPELT_OUT.search(saved_text)
            if spelt and (spelt[1] or spelt[2]) in "".join(word for word, *_ in heard[:skip]):
                spelt = None  # this reading has the sign too
            end = _sentence_end(skip, heard, cursor) if spelt else skip
            # "percent" is one more word, "five dollars" for "$5" are two. Anything longer may be new:
            # said twice is better than lost.
            sign_first = spelt and not spelt[0][0].isdigit() and not any(map(str.isdigit, heard[skip - 1][0]))
            if end - skip <= (2 if sign_first else 1):
                skip = end
    if skip is None:
        if failure is not None:
            raise failure
        close = getattr(source, "close", None)
        if callable(close):
            close()
        yield from again()
        return
    # A timed unit or closing quote can have its own piece after the last saved word.
    if skip and skip < len(heard) and heard[skip][2] <= cursor + _LATE_S:
        mark = heard[skip][0].strip().rstrip(_STOPS)
        if (len(mark) == 1 and mark in _MEASURES + "'’＇" and saved_text.rstrip().rstrip(_STOPS).endswith(mark)
                and not heard[skip - 1][0].rstrip().rstrip(_STOPS).endswith(mark)):
            skip += 1
    # A word or a line that only this reading has, but that belongs to the time of the saved lines.
    matched = skip
    while skip < len(heard) and _is_over(heard[skip], cursor):
        skip += 1
    # A sign at the cut may have zero duration and may even end the
    # preceding line. Only recover unmatched prefixes, never saved units.
    prefix: list[Any] = []
    saved_tail = saved_text.rstrip().rstrip(_STOPS).rstrip()
    heard_tail = heard[matched - 1][0].rstrip().rstrip(_STOPS).rstrip() if matched else ""
    for segment, group in zip(held, pieces):
        words = getattr(segment, "words", None)
        if skip and words and group:
            for word, (text, _, start, end) in zip(words[matched:skip], group[matched:skip]):
                mark = text.strip().strip("\u061c\u200e\u200f")
                if (start == end and abs(start - cursor) < 1e-8 and mark
                        and all(unicodedata.category(ch) in ("Pd", "Sc", "Sm") for ch in mark)
                        and (not saved_tail.endswith(mark) or heard_tail.endswith(mark))):
                    prefix.append(word)
                else:
                    prefix.clear()
        elif skip:
            prefix.clear()
        if skip and skip >= len(group):
            skip -= len(group)
            matched = max(0, matched - len(group))
            continue
        rest = _rest(segment, skip, group, cursor) if group else segment
        skip = 0
        if rest is not None:
            if prefix and words and rest.start <= cursor + _LATE_S:
                signs = [_changed(w, start=rest.start, end=rest.start) for w in prefix]
                rest = _changed(rest, text="".join(w.word for w in signs) + rest.text,
                                words=signs + list(rest.words))
            yield rest
        prefix.clear()
    if failure is not None:
        raise failure
    yield from source

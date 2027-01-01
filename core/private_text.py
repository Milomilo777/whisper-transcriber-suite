"""One in-memory review of a frozen transcript. No search index or history."""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Iterator
from datetime import date
from threading import Event

from core.search import normalize_search_text

Span = tuple[int, int]
_WINDOW = 16384
_LOCAL = r"[\w.!#$%&'*+/=?^{}|~-]{1,64}"
_LABEL = r"[\w-]{1,63}"
_EMAIL = re.compile(
    rf"(?<![\w.+%@-])(?:(?!\d{{7,}}\n){_LOCAL}\n)?{_LOCAL}\s{{0,4}}@\s{{0,4}}"
    rf"(?:{_LABEL}(?:\n{_LABEL})?\n?\.\n?)+{_LABEL}"
)
_NUMBER = re.compile(r"(?:\+\s?)?\(?\d(?:[\s().,،\-–‑]{0,5}\d){6,}")
_DATE = re.compile(r"(\d{1,4})[-.](\d{1,2})[-.](\d{1,4})")
_GAP = re.compile(r"\.?\s+")
_GROUPED = re.compile(r"\d{4}(?:\s\d{4}){3}")


class TooMany(ValueError):
    """A partial result would look like a complete review."""


def _date(value: str) -> bool:
    match = _DATE.fullmatch(value)
    if not match:
        return False
    first, middle, last = match.groups()
    if len(first) != 4:
        first, last = last, first
    if len(first) != 4 or len(last) > 2:
        return False
    try:
        date(int(first), int(middle), int(last))
        return True
    except ValueError:
        return False


def _numbers(value: str) -> Iterator[Span]:
    for hit in _NUMBER.finditer(value):
        # Do not make people hide a whole list of unrelated numbers together.
        start, end = hit.span()
        remaining = sum(c.isdecimal() for c in hit[0])
        if _GROUPED.fullmatch(hit[0]):
            yield start, end
            continue
        for gap in _GAP.finditer(value, start, end):
            if remaining < 14:
                break
            part = value[start:gap.start()]
            count = sum(c.isdecimal() for c in part)
            if count >= 7 and remaining - count >= 7:
                if not _date(part):
                    yield start, gap.start()
                start = gap.end()
                remaining -= count
        if not _date(value[start:end]):
            yield start, end


def merge(spans: Iterable[Span]) -> list[Span]:
    result: list[Span] = []
    for a, b in sorted(spans):
        if result and result[-1][1] > a:
            a = result[-1][0]
            b = max(b, result.pop()[1])
        result.append((a, b))
    return result


def _fold(text: str) -> tuple[str, list[int]]:
    # Only the stateless normalizer. Even a cached needle could disclose a name.
    chars: list[str] = []
    offsets: list[int] = []
    for i, ch in enumerate(text):
        if ch.isspace():
            folded = "\n" if ch in "\r\n" else " "
            if chars and chars[-1].isspace():
                if folded == "\n":
                    chars[-1] = folded
                continue
        else:
            folded = ch.lower() if ch.isascii() else normalize_search_text(ch)
        chars.extend(folded)
        offsets.extend([i] * len(folded))
    return "".join(chars), offsets


def _matches(value: str, term: str | None) -> Iterator[Span]:
    if term is None:
        for hit in _EMAIL.finditer(value):
            yield hit.span()
        yield from _numbers(value)
    else:
        # A cue break may fall inside a word or between words, even in one phrase.
        # Locate the letters first, then check only the intervening boundaries.
        indices = [i for i, c in enumerate(value) if not c.isspace()]
        letters = "".join(value[i] for i in indices)
        needle = term.replace(" ", "")
        spaces = set()
        for i, c in enumerate(term):
            if c == " ":
                spaces.add(i - len(spaces))
        pos = letters.find(needle)
        while pos >= 0:
            first, last = indices[pos], indices[pos + len(needle) - 1]
            if last - first + 1 == len(needle):
                if not spaces:
                    yield first, last + 1
            elif all((indices[pos + i] > indices[pos + i - 1] + 1 if i in spaces else
                      value[indices[pos + i] - 1] != " ") for i in range(1, len(needle))):
                yield first, last + 1
            pos = letters.find(needle, pos + 1)


def scan(text: str, term: str | None = None, cancel: Event | None = None) -> list[Span]:
    """Search across cues, with or without a word break, returning raw offsets."""
    if term is not None:
        term = _fold(term.strip())[0].strip().replace("\n", " ")
        if not term:
            return []
        if len(term) > 512:
            raise TooMany
    overlap = max(512, 2 * len(term or ""))
    hits: list[Span] = []
    for start in range(0, len(text), _WINDOW):
        if cancel and cancel.is_set():
            return []
        base = max(0, start - overlap)
        block = text[base:start + _WINDOW + overlap]
        value, offsets = _fold(block)
        for a, b in _matches(value, term):
            if cancel and cancel.is_set():
                return []
            if len(hits) >= 50000:
                raise TooMany
            end = offsets[b - 1] + 1
            # Include trailing vowel marks belonging to the last matched letter.
            while end < len(block) and not normalize_search_text(block[end]):
                end += 1
            hits.append((base + offsets[a], base + end))
    return merge(hits)


class Review:
    """Decisions belong to raw spans. A later Keep cannot undo an earlier Hide."""

    def __init__(self, text: str, cancel: Event | None = None):
        self.text = text
        self.pending = deque(scan(text, cancel=cancel))
        self.hidden: list[Span] = []

    def add(self, spans: Iterable[Span]) -> None:
        self.pending = deque(merge([*self.pending, *spans]))

    def decide(self, hide: bool) -> None:
        span = self.pending.popleft()
        if hide:
            self.hidden.append(span)

    def hide_all(self) -> None:
        self.hidden.extend(self.pending)
        self.pending.clear()

    def preview(self) -> str:
        if self.pending:
            raise ValueError("Unresolved suggestions")
        parts = []
        pos = 0
        for a, b in merge(self.hidden):
            parts.extend((self.text[pos:a], "[…]"))
            pos = b
        parts.append(self.text[pos:])
        return "".join(parts)

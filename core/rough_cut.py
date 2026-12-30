"""Reversible decisions in source time. The viewer never edits a cue in place."""
from __future__ import annotations

import bisect
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from core.subtitle_qc import valid_word_times

Interval = tuple[float, float]
Row = dict[str, Any]
PERSIAN_FILLERS = ("اِم", "اِمم", "اممم", "آآ")


@dataclass(frozen=True)
class Item:
    start: float
    end: float
    text: str
    row: int = -1  # pauses are editable too
    word: int = -1
    before: str = ""


def merge(intervals: list[Interval]) -> list[Interval]:
    result: list[Interval] = []
    for a, b in sorted(intervals):
        if result and result[-1][1] >= a:
            result[-1] = result[-1][0], max(b, result[-1][1])
        else:
            result.append((a, b))
    return result


def _items(row: Row, i: int) -> list[Item]:
    a, b, text = row.get("start", math.nan), row.get("end", math.nan), row.get("text")
    if (not isinstance(a, (float, int)) or not isinstance(b, (float, int))
            or isinstance(a, bool) or isinstance(b, bool)
            or not 0 <= a < b < math.inf or not isinstance(text, str)):
        raise ValueError("Invalid transcript clock or text")
    line = [Item(a, b, text.strip(), i)]
    if not valid_word_times(row, positive=True):
        return line
    result = []
    pos = 0
    for j, word in enumerate(row["words"]):
        token = word["word"].strip()
        left = pos
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if word.get("timing_estimated") or not text.startswith(token, pos):
            return line
        result.append(Item(word["start"], word["end"], token, i, j, text[left:pos]))
        pos += len(token)
    return line if text[pos:].strip() else result


def _key(token: str) -> str:
    token = unicodedata.normalize("NFC", token.strip().casefold())
    while token and unicodedata.category(token[-1]).startswith("P"):
        token = token[:-1]
    return token


class Clock:
    """Map absolute boundaries once, without accumulating rounded cue lengths."""

    def __init__(self, cuts: list[Interval]):
        self.ends = []
        self.removed = [0.]
        for a, b in cuts:
            self.ends.extend((a, b))
            self.removed.extend((a - self.removed[-1], self.removed[-1] + b - a))

    def __call__(self, t: float) -> float:
        i = bisect.bisect_right(self.ends, t)
        return round(self.removed[i] if i % 2 else t - self.removed[i], 6)


class Script:
    def __init__(self, rows: list[Row], duration: float):
        self.rows = list(rows)
        self.duration = duration
        self.items: list[Item] = []
        self.lines: list[list[int]] = []
        groups: list[list[Item]] = []
        self.repaired: set[int] = set()
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                row = {}
            try:
                group = _items(row, i)
                if group[-1].end > duration + .1 or group[-1].start >= duration:
                    raise ValueError
            except ValueError:
                # Preserve an isolated line for review, without trusting its word clock.
                a, b = row.get("start"), row.get("end")
                previous = groups[-1][-1].end if groups else 0.
                if not isinstance(a, (int, float)) or isinstance(a, bool) or not -math.inf < a < duration:
                    a = min(previous, max(0., duration - 1.))
                a = max(0., a)
                if not isinstance(b, (int, float)) or isinstance(b, bool) or not a < b < math.inf:
                    b = a + 2.
                text = row.get("text")
                fixed = dict(row, start=a, end=min(duration, b), marked=True, words=None,
                             text=text if isinstance(text, str) else "?")
                self.rows[i] = fixed
                self.repaired.add(i)
                group = _items(fixed, i)
            groups.append(group)
        # Only suggest silence in the complement of ALL voices, including overlaps.
        occupied = merge([(w.start, w.end) for group in groups for w in group])
        if len(self.repaired) == len(rows):
            raise ValueError("Transcript does not fit the recording")
        gaps = {a: Item(a, b, f"[{b-a:.2f} s]") for a, b in zip(
            [0.] + [b for _, b in occupied], [a for a, _ in occupied] + [duration]
        ) if b - a >= .25}
        if 0 in gaps:
            self.items.append(gaps.pop(0))
        for group in groups:
            line = []
            for w in group:
                line.append(len(self.items))
                self.items.append(w)
                if w.end in gaps:
                    self.items.append(gaps.pop(w.end))
            self.lines.append(line)

    def fillers(self, words: str, language: str = "") -> set[int]:
        """A cue marked with another language keeps its words: "um" is a filler in English only."""
        wanted: dict[str, set[tuple[str, ...]]] = {}
        for entry in re.split("[,،，、;؛]", words):
            phrase = tuple(_key(w) for w in entry.split())
            if phrase and all(phrase):
                wanted.setdefault(phrase[0], set()).add(phrase)
        matches = set()
        for i, indices in enumerate(self.lines):
            row = self.rows[i]
            tag = str(row.get("language") or "").lower().replace("_", "-").split("-")[0]
            if i in self.repaired or language and tag and tag != language:
                continue
            if self.items[indices[0]].word < 0:
                line = tuple(_key(w) for w in row["text"].split())
                if line and line in wanted.get(line[0], ()):
                    matches.update(indices)
                continue
            keys = tuple(_key(self.items[j].text) for j in indices)
            for pos, key in enumerate(keys):
                for phrase in wanted.get(key, ()):
                    if keys[pos:pos + len(phrase)] == phrase:
                        matches.update(indices[pos:pos + len(phrase)])
        return matches

    def pauses(self, length: float) -> set[int]:
        return {i for i, w in enumerate(self.items) if w.row < 0 and w.end-w.start >= length}

    def cuts(self, omitted: set[int]) -> list[Interval]:
        return merge([(self.items[i].start, min(self.duration, self.items[i].end))
                      for i in omitted if self.items[i].row not in self.repaired])

    def adjust(self, omitted: set[int], snapped: list[Interval], rate: int) -> list[Interval]:
        """Snap without erasing a short neighbour. Use the encoder's exact sample clock."""
        original = self.cuts(omitted)
        if len(snapped) != len(original):
            snapped = original
        centres = sorted((w.start + w.end) / 2 for i, w in enumerate(self.items)
                         if i not in omitted and w.row >= 0)
        cuts = []
        for (a, b), (start, stop) in zip(original, snapped):
            if bisect.bisect_left(centres, start) < bisect.bisect_left(centres, a):
                start = a
            if bisect.bisect_right(centres, stop) > bisect.bisect_right(centres, b):
                stop = b
            cuts.append((round(start * rate) / rate, min(self.duration, round(stop * rate) / rate)))
        return merge(cuts)

    def overlap(self, omitted: set[int]) -> bool:
        clock = Clock(self.cuts(omitted))
        return any(i not in omitted and w.row >= 0 and
                   clock(w.end) - clock(w.start) < w.end - w.start - .000001
                   for i, w in enumerate(self.items))

    def transcript(self, omitted: set[int], cuts: list[Interval]) -> list[Row]:
        clock = Clock(cuts)
        duration = clock(self.duration)
        if duration <= 0:
            return []
        result = []
        for number, (row, indices) in enumerate(zip(self.rows, self.lines)):
            if number in self.repaired:
                kept = [self.items[indices[0]]]
            else:
                kept = [self.items[i] for i in indices if i not in omitted and
                        clock(self.items[i].start) < clock(min(self.duration, self.items[i].end))]
            if not kept:
                continue
            out = {key: row[key] for key in ("speaker", "language", "marked") if key in row}
            start, end = clock(row["start"]), clock(min(row["end"], self.duration))
            if number in self.repaired and start >= end:
                # A guessed time inside a cut says nothing about where the speech was.
                end = min(duration, round(start + .001, 6))
                start = max(0., round(end - .001, 6))
            out.update(start=start, end=end,
                       text=row["text"] if len(kept) == len(indices)
                       else "".join(w.before + w.text for w in kept).strip())
            if kept[0].word >= 0:
                out["words"] = [dict(word=w.text, start=clock(w.start), end=clock(min(w.end, self.duration))) for w in kept]
            result.append(out)
        return result

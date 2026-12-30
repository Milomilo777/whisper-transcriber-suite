"""Map unique, ordered runs of recognized characters to script lines."""
from __future__ import annotations

from collections import Counter
import unicodedata

Span = tuple[float, float]
K = 6


def key(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold()
                   if c.isalnum()).translate(str.maketrans("يك", "یک"))


def phrases(s: str):
    for i in range(len(s) - K + 1):
        yield s[i:i + K]


def match(lines: list[str], words: list[dict]) -> list[Span | None]:
    times: list[Span] = []
    chunks = []
    for w in words:
        t = key(w["word"])
        a, b = float(w["start"]), float(w["end"])
        if not 0 <= a <= b < 1e9 or times and a < times[-1][1] - .001:
            return [None] * len(lines)
        chunks.append(t)
        times.extend([(a, b)] * len(t))
    speech = "".join(chunks)
    where: dict[str, int] = {}
    for j, p in enumerate(phrases(speech)):
        where[p] = -1 if p in where else j
    keys = list(map(key, lines))
    counts = Counter(phrases("".join(keys)))

    def locate(s: str) -> Span | None:
        if len(s) < K * 2:
            return None
        hits = [(i, where[p]) for i, p in enumerate(phrases(s))
                if counts[p] == 1 and where.get(p, -1) >= 0]
        if not hits or hits[0][0] or hits[-1][0] != len(s) - K:
            return None
        first, last = hits[0][1], hits[-1][1] + K - 1
        if first and times[first] == times[first-1] or last+1 < len(times) and times[last] == times[last+1]:
            return None
        if any(not 0 < y-x <= 16 or b-a > 16 or abs(y-x-(b-a)) > 5
               for (a, x), (b, y) in zip(hits, hits[1:])):
            return None
        # A jump exactly between two matching runs can hide a whole
        # inserted word. Small substitutions inside an anchored gap are OK.
        if any(b-a == K and y-x != K or y-x == K and b-a != K
               for (a, x), (b, y) in zip(hits, hits[1:])):
            return None
        if any(end - start > 1.5 for start, end in times[first:last+1]):
            return None
        if any(times[j][0] - times[j-1][1] > 2 for j in range(first+1, last+1)):
            return None
        start, end = times[first][0], times[last][1]
        if not (0 < times[first][1]-start <= .60 and 0 < end-times[last][0] <= .84):
            return None
        return start, end

    result = list(map(locate, keys))
    # Veto both sides of any inversion, including nested spans.
    original = result.copy()
    for order, sign in ((range(len(lines)), 1), (reversed(range(len(lines))), -1)):
        edge = float("-inf")
        for i in order:
            pair = original[i]
            if pair:
                left, right = sorted(t*sign for t in pair)
                if left < edge:
                    result[i] = None
                edge = max(edge, right)
    return result


# Milliseconds. A missing pair means an explicit omission, missing edges need review.
Mark = tuple[int | None, int | None] | None


def parse(raw: bytes) -> list[str]:
    text = raw.decode("utf-8-sig")
    if "\x00" in text or len(text) > 1_000_000:
        raise ValueError
    lines = [s for s in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if s.strip()]
    if not lines or len(lines) > 50000 or max(map(len, lines)) > 8192:
        raise ValueError
    return lines


def unresolved(marks: list[Mark], duration: int) -> list[int]:
    pending = []
    edge = 0
    for i, mark in enumerate(marks):
        if mark is None:
            continue
        start, end = mark
        if type(start) is not int or type(end) is not int or not edge <= start < end <= duration:
            pending.append(i)
        else:
            edge = end
    return pending


def render(lines: list[str], marks: list[Mark], duration: int) -> bytes:
    from .writers import srt

    if len(lines) != len(marks) or unresolved(marks, duration):
        raise ValueError
    cues = []
    for line, mark in zip(lines, marks):
        if mark is not None:
            start, end = mark
            assert start is not None and end is not None
            cues.append(dict(text=line, start=start/1000, end=end/1000))
    if not cues:
        raise ValueError
    return srt.write(cues, literal=True).encode("utf-8")

"""Align comparison text on the recording's word clock, preserving literal lines."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import accumulate
import re
from threading import Event
import unicodedata

Span = tuple[float, float]
_FOLD = str.maketrans("يكأإآىؤئۀة۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "یکااایویهه01234567890123456789")


@dataclass
class Placement:
    span: Span | None = None
    accepted: bool = False


def key(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold().translate(_FOLD)
                   if c.isalnum() and c != "ـ")


def _compare(text: str, language: str) -> str:
    if language == "zh":
        return key(text.translate(str.maketrans("〇零一二三四五六七八九", "00123456789")))
    if re.search(r"\d", text):
        from .tts_tinyava import english_number, number

        def spell(n):
            if language == "fa":
                return number(n)
            if language == "de" and 20 <= n < 100:
                tens = "_ _ zwanzig dreißig vierzig fünfzig sechzig siebzig achtzig neunzig".split()
                ones = "_ ein zwei drei vier fünf sechs sieben acht neun".split()
                return (ones[n%10]+"und" if n%10 else "") + tens[n//10]
            return english_number(n)
        text = re.sub(r"(?<!\d)[1-9۱-۹١-٩]\d{0,5}(?!\d)", lambda m: spell(int(m[0])), text)
    return key(text)


def _unique(text: str, size: int) -> dict[str, int]:
    index = {}
    for i in range(len(text)-size+1):
        token = text[i:i+size]
        index[token] = -1 if token in index else i
    return index


def _path(a: str, b: str, cancel: Event | None) -> list[int]:
    """Longest ordered chain of unique seeds, then exact edit DP in its gaps.

    Compare characters inside words too, so joined and split words cost nothing.
    Never allocate a recording-sized quadratic table for unrelated passages.
    """
    if a == b:
        return list(range(len(a)))
    path = [-1] * len(a)
    left, right = _unique(a, 5), _unique(b, 5)
    tails: list[int] = []
    ends: list[int] = []
    links = []
    for token, i in left.items():
        j = right.get(token, -1)
        if min(i, j) < 0:
            continue
        k = bisect_left(tails, j)
        links.append((i, j, ends[k-1] if k else -1))
        tails[k:k+1] = [j]
        ends[k:k+1] = [len(links)-1]
    chain = []
    n = ends[-1] if ends else -1
    while n >= 0:
        i, j, n = links[n]
        chain.append((i, j))
    x = y = 0
    for i, j in [*reversed(chain), (len(a), len(b))]:
        if cancel and cancel.is_set():
            raise InterruptedError
        if i < x or j < y:
            continue
        m, n = i-x, j-y
        if m and n and max(m, n) <= 512:
            rows = [list(range(n+1))]
            for r in range(1, m+1):
                prev, row = rows[-1], [r]
                for c in range(1, n+1):
                    row.append(min(prev[c]+1, row[-1]+1, prev[c-1]+(a[x+r-1] != b[y+c-1])))
                rows.append(row)
            while m and n:
                if a[x+m-1] == b[y+n-1]:
                    path[x+m-1] = y+n-1
                elif rows[m][n] == rows[m-1][n]+1:
                    m -= 1
                    continue
                elif rows[m][n] == rows[m][n-1]+1:
                    n -= 1
                    continue
                m -= 1
                n -= 1
        if i < len(a):
            path[i:i+5] = range(j, j+5)
        x, y = i+5, j+5
    return path


def align(lines: list[str], words: list[dict], cancel: Event | None = None) -> list[Placement]:
    out = [Placement() for _ in lines]
    if not words or not lines:
        return out
    raw = "".join(lines)
    if cancel and cancel.is_set():
        raise InterruptedError
    if len(words) > 200_000 or sum(len(w["word"]) for w in words) > 4_000_000:
        return out
    language = ("zh" if re.search("[一-鿿]", raw) else "fa" if re.search("[ا-ی]", raw) else
                "de" if re.search("zwanzig|dreißig|zig|ß", raw+"".join(w["word"] for w in words), re.I) else "en")
    keys = [_compare(line, language) for line in lines]
    chunks, times, probs = [], [], []
    for w in words:
        a, b = float(w["start"]), float(w["end"])
        if not 0 <= a <= b < 1e9 or times and a < times[-1][1] - .001:
            return out
        t = _compare(w["word"], language)
        if t:
            chunks.append(t)
            times.append((a, b))
            prob = w.get("probability")
            probs.append(.85 if prob is None else prob if isinstance(prob, (int, float)) and 0 <= prob <= 1 else 0.)
    script, heard = "".join(keys), "".join(chunks)
    if not heard or not script or max(len(script), len(heard)) > 1_200_000:
        return out
    path = _path(script, heard, cancel)
    starts = list(accumulate(map(len, chunks), initial=0))
    counts = Counter(keys)
    target = _unique(heard, 8)
    high = -1
    for s in keys:
        j = target.get(s[:8], -1)
        if j >= 0 and counts[s] == 1 and heard.startswith(s, j):
            if j < high:
                return out
            high = j
    source = _unique(script, 8)
    boundaries = set(starts)
    supported = 0
    offset = 0
    for i, s in enumerate(keys):
        row = path[offset:offset+len(s)]
        offset += len(s)
        hits = [(k, j) for k, j in enumerate(row) if j >= 0]
        runs = [(k, j) for k, j in hits if (k and j and row[k-1] == j-1)
                or (k+1 < len(s) and row[k+1] == j+1)]
        if not runs:
            continue
        p, lo = runs[0]
        q, hi = runs[-1]
        r = len(s)-1-q
        first, last = bisect_left(starts, lo+1)-1, bisect_left(starts, hi+1)-1
        a, b = times[first][0], times[last][1]
        share = len(hits)/max(len(s), hi-lo+1)
        if share < .38 or b <= a:
            continue
        if share >= .73:
            supported += 1
        if len(lines) == 1 and share < .73:
            continue
        out[i].span = a, b
        exact = s == heard[lo:hi+1]
        if len(s) < 8 or counts[s] > 1:
            continue
        if not any(source.get(s[k:k+8], -1) >= 0 and target.get(s[k:k+8], -1) >= 0
                   for k in range(len(s)-7)) and (exact or len(s) >= 24 and share < .6):
            continue
        slack = 2 if len(s) >= 24 and len(lines) > 1 else 0
        if (lo-starts[first] > p+slack or starts[last+1]-hi-1 > r+slack or
                max(p, r) > min(7, len(s)*.21) or
                any(end-start > 2.5 for start, end in times[first:last+1]) or
                any(times[j][0]-times[j-1][1] > 2 for j in range(first+1, last+1))):
            continue
        if not exact and len(hits) == len(s) and (len(s) <= 18 or any(
                v > u+1 and u+1 in boundaries and v in boundaries
                for u, v in zip(row, row[1:]))):
            continue
        if not exact and len(hits) == hi-lo+1:
            # A whole word inserted into the script can reverse the meaning.
            parts = [_compare(part, language) for part in lines[i].split()]
            cuts = list(accumulate(map(len, parts), initial=0))
            if any(x < y and all(j < 0 for j in row[x:y]) for x, y in zip(cuts, cuts[1:])):
                continue
        probability = sum(probs[first:last+1])/(last-first+1)
        near = (i > 0 and any(j >= 0 for j in path[max(0, offset-len(s)-16):offset-len(s)])) or (
            i+1 < len(lines) and any(j >= 0 for j in path[offset:offset+16]))
        speed = (last-first+1)/(b-a)
        if (probability >= .25 and (first == last or .6 <= speed <= 16)
                and share >= (.60 if near else .73) and (exact or near or not (p or r))):
            out[i].accepted = True
    support = sum(len(s) for s, o in zip(keys, out) if o.accepted)
    if len(lines) >= 2 and supported <= 1 and len(heard) > 1.5*max(map(len, keys)):
        return [Placement() for _ in lines]
    if support < .2*max(len(script), len(heard)) and (len(lines) > 3 or len(heard) > 4*len(script)):
        for o in out:
            o.accepted = False
    for i in range(1, len(out)-1):
        prev, following = out[i-1], out[i+1]
        if (not out[i].span and prev.accepted and prev.span and following.accepted and following.span
                and .1 <= following.span[0]-prev.span[1] <= 27):
            out[i].span = prev.span[1], following.span[0]
    return out


def refine(items: list[Placement], lines: list[str],
           run: Callable[[list[tuple[float, float, str]]], Sequence[Sequence]]) -> None:
    selected = [(item, line) for item, line in zip(items, lines)
                if item.span and item.span[1]-item.span[0] <= 27]
    windows = [(*item.span, line) for item, line in selected if item.span]
    rows = run(windows)
    if not rows:
        return
    if len(rows) != len(windows):
        raise ValueError
    for (item, line), (a, b, _), row in zip(selected, windows, rows):
        if len(row) != 4 or row[2] != line:
            raise ValueError
        x, y, _, prob = row
        if not (a-.65 <= x < y <= b+.65 and .12 <= prob <= 1):
            item.accepted = False
            continue
        # Long pauses may be assigned to either neighbouring line.
        # Never extend across a gap that the original word clock preserved.
        item.span = max(a, x), min(b, y)
        if item.span[1]-item.span[0] < .06:
            item.span = a, b
            item.accepted = False


def match(lines: list[str], words: list[dict]) -> list[Span | None]:
    return [p.span if p.accepted else None for p in align(lines, words)]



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

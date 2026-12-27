"""Estimate safe subtitle timing from occupied time alone."""
from __future__ import annotations

from pathlib import Path
from collections.abc import Callable
from typing import NamedTuple


class Clocks(NamedTuple):
    spans: tuple[tuple[float, float], ...]
    earliest: float
    latest: float


def _interval(row: dict, instant: bool = False) -> tuple[float, float]:
    """*instant*: a word, which Whisper often gives no length."""
    if not isinstance(row, dict):
        raise ValueError
    a, b = row.get("start"), row.get("end")
    if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        raise ValueError
    if isinstance(a, bool) or isinstance(b, bool) or not 0 <= a <= b <= 14400 or (a == b and not instant):
        raise ValueError
    return a, b


def snapshot(segments: list[dict]) -> Clocks:
    if len(segments) > 50000:
        raise ValueError
    spans = []
    first, last = 14400., 0.
    for cue in segments:
        a, b = _interval(cue)
        spans.append((a, b))
        first, last = min(first, a), max(last, b)
        words = cue.get("words", [])
        if not isinstance(words, list):
            raise ValueError
        for word in words:
            start, end = _interval(word, instant=True)
            first, last = min(first, start), max(last, end)
    return Clocks(tuple(spans), first, last)


def _mask(track: Clocks):
    import numpy as np

    if len(track.spans) < 20:
        return None
    times = np.asarray(track.spans, dtype=float)
    if times[:, 1].max() - times[:, 0].min() < 60:
        return None
    starts, ends = np.rint(times.T * 100).astype(int)
    valid = starts < ends
    if len(set(zip(starts[valid], ends[valid]))) < 20:
        return None
    # Difference array keeps even 50,000 overlapping long cues linear.
    edges = np.zeros(ends.max() + 1, dtype=np.int32)
    np.add.at(edges, starts, 1)
    np.add.at(edges, ends, -1)
    return edges[:-1].cumsum() > 0


def _correlate(a, b):
    import numpy as np

    n = 1 << (len(a) + len(b) - 1).bit_length()
    product = np.fft.rfft(b, n) * np.fft.rfft(a[::-1], n)
    return np.rint(np.fft.irfft(product, n)[:len(a) + len(b) - 1]).astype(np.int64)


def _peak(hits, total: int) -> float | None:
    import numpy as np

    best = hits.max()
    peaks = np.flatnonzero(hits == best)
    width = peaks[-1] - peaks[0]
    if width > 5 or len(peaks) != width + 1 or 200 * best < 85 * total:
        return None
    center = (int(peaks[0]) + int(peaks[-1])) / 2
    distant = hits[np.abs(np.arange(len(hits)) - center) > 200]
    if abs(center - 6000) > 3000 or 20 * (best - distant.max()) < total:
        return None
    return (center - 6000) / 100


def estimate(current: Clocks, reference: Clocks) -> float | None:
    import numpy as np

    a, b = _mask(current), _mask(reference)
    if a is None or b is None:
        return None
    # At exactly 60 seconds the extreme lag has no overlapping samples.
    origin = len(a)
    hits = np.pad(_correlate(a, b), 1)[origin - 6000:origin + 6001]
    delay = _peak(hits, int(a.sum() + b.sum()))
    if delay is None or current.earliest + delay < 0 or current.latest + delay > 14400:
        return None
    k = round(delay * 100)
    left, right = max(0, -k), max(0, k)
    size = min(len(a) - left, len(b) - right)
    shifted = np.zeros_like(b)
    shifted[right:right + size] = a[left:left + size]
    bounds = np.linspace(b.argmax(), len(b), 4, dtype=int)
    for start, end in zip(bounds, bounds[1:]):
        x, y = shifted[start:end], b[start:end]
        nx, ny = x.sum(), y.sum()
        if min(nx, ny) < 300 or 40 * (x & y).sum() < 15 * (nx + ny):
            return None
    return 0. if abs(delay) < .02 else delay


def match_file(current: Clocks, path: str) -> float | None:
    return estimate(current, _read_file(path))


def _read_file(path: str) -> Clocks:
    from core.convert import _parse_bytes, track_skipped_entries
    from core.history import _on_windows_share

    file = Path(path)
    if (not file.is_absolute() or path.replace("\\", "/").startswith("//")
            or file.suffix.lower() not in (".srt", ".vtt") or _on_windows_share(file)):
        raise ValueError
    limit = 8 * 1024**2
    try:
        if not file.is_file() or _on_windows_share(file.resolve()):
            raise ValueError
        with file.open("rb") as stream:
            raw = stream.read(limit + 1)
    except OSError as exc:
        raise ValueError from exc
    if len(raw) > limit:
        raise ValueError
    # Use parse_to_segments' decoder on the bounded read, without reopening.
    with track_skipped_entries() as skipped:
        segments = _parse_bytes(raw, path)
    if skipped.count:
        raise ValueError
    return snapshot(segments)


class Fit(NamedTuple):
    ratio: float
    delay: float

    def description(self, end: float) -> tuple[str, str, str]:
        return f"{self.ratio:.7f}", f"{self.delay:+.3f}", f"{(self.ratio-1)*end+self.delay:+.3f}"

    def apply(self, rows: list[dict]) -> list[dict]:
        from core.segment_ops import linear_sync, shift

        if self.ratio == 1:
            return shift(rows, self.delay)
        end = max(row["end"] for row in rows)
        result = linear_sync(rows, (0, self.delay), (end, self.ratio * end + self.delay))
        for row in result:
            a, b = _interval(row)
            if round(a * 1000) >= round(b * 1000):
                raise ValueError
            for word in row.get("words", []):
                _interval(word, instant=True)
        return result


_RATES = (24000 / 1001, 24., 25.)
_RATIOS = [1.] + [x/y for x in _RATES for y in _RATES if x != y]


def _scaled(track: Clocks, ratio: float) -> Clocks:
    return Clocks(tuple((x*ratio, y*ratio) for x, y in track.spans), track.earliest*ratio, track.latest*ratio)


def _likeness(a, b):
    """How well *a* follows *b* at every lag (in 0.01 s): Pearson's r over their common part, and the lags.

    Speech with few pauses overlaps itself almost as well at any lag; only its pauses tell the right
    one, and the plain overlap hides them."""
    import numpy as np

    size = len(a) + len(b) - 1
    n = 1 << size.bit_length()
    fa, fb = (np.fft.rfft(x[::step].astype(float), n) for x, step in ((a, -1), (b, 1)))
    ones = [np.fft.rfft(np.ones(len(x)), n) for x in (a, b)]

    def total(x, y):
        return np.fft.irfft(x * y, n)[:size]

    common = np.maximum(np.rint(total(ones[0], ones[1])), 1)
    x, y = total(fa, ones[1]) / common, total(ones[0], fb) / common
    r = (total(fa, fb) / common - x*y) / np.sqrt(np.maximum((x - x*x) * (y - y*y), 1e-6))
    r[2 * common < min(len(a), len(b))] = -1.
    return r, np.arange(size) - (len(a) - 1)


def fit_speech(current: Clocks, reference: Clocks, cancelled: Callable[[], bool] = lambda: False) -> Fit | None:
    """The timing that puts *current*, a transcript, on *reference*, the speech found in the recording."""
    import numpy as np

    a, b = _mask(current), _mask(reference)
    if a is None or b is None:
        return None
    found = []
    for ratio in _RATIOS if min(len(a) - a.argmax(), len(b) - b.argmax()) >= 60000 else [1.]:
        if cancelled():
            return None
        scaled = _mask(_scaled(current, ratio))
        if scaled is None:
            return None
        r, lags = _likeness(scaled, b)
        near = np.abs(lags) <= 6000
        r, lags = r[near], lags[near]
        best = int(r.argmax())
        distant = r[np.abs(lags - lags[best]) > 200]
        found.append((float(r[best]), ratio, int(lags[best]), float(distant.max()) if len(distant) else 1., scaled))
    top = max(found)
    # One constant shift explains more than a changed speed; that needs clearly better evidence.
    if top[1] != 1 and (top[0] < 1.25 * found[0][0] or abs(top[1] - 1) * len(a) < 50):
        top = found[0]
    score, ratio, lag, other, a = top
    # Measured: wrong pairs reached 1.84 times their next best place, right ones 2.6 to 10 times.
    if score < .2 or score < 2.2 * other or abs(lag) > 5990:
        return None
    # A cut in the recording, or another edition of it, agrees in one part only.
    for lo, hi in zip(*[iter(np.repeat(np.linspace(a.argmax(), len(a), 6, dtype=int), 2)[1:-1])] * 2):
        if a[lo:hi].sum() < 300:
            continue
        first = max(0, lo + lag - 3000)
        around = b[first:max(first, hi + lag + 3000)]
        if around.sum() < 300:
            return None
        r, lags = _likeness(a[lo:hi], around)
        off = lags + first - lo - lag
        r, off = r[np.abs(off) <= 3000], off[np.abs(off) <= 3000]
        place = int(r.argmax())
        here, next_best = r[np.abs(off) <= 30], r[np.abs(off - off[place]) > 200]
        # A short part has chance peaks: another place counts only when it is clearly the best one.
        if (abs(off[place]) > 30 and r[place] > 1.3 * here.max(initial=0.)
                and r[place] > 1.2 * next_best.max(initial=0.)):
            return None
    return Fit(ratio, lag / 100)


def _consistent(a, b, delay: float) -> bool:
    import numpy as np

    bounds = np.linspace(b.argmax(), len(b), 6, dtype=int)
    for lo, hi in zip(bounds, bounds[1:]):
        left = max(0, lo - 6000)
        x, y = a[left:hi + 6000], b[lo:hi]
        if not len(x) or y.sum() < 300:
            return False
        corr = _correlate(x, y)
        origin = len(x) - 1 + left - lo
        first = max(0, origin - 6000)
        local = corr[first:origin + 6001]
        if not len(local) or local.max() < 300:
            return False
        peaks = np.flatnonzero(local == local.max()) + first - origin
        if np.max(np.abs(peaks - delay * 100)) > 20.000001:
            return False
    return True


def fit(current: Clocks, reference: Clocks,
        cancelled: Callable[[], bool] = lambda: False) -> Fit | None:
    import numpy as np

    def evidence(track: Clocks) -> float:
        if not track.spans:
            return 0.
        return max(b for _, b in track.spans) - min(a for a, _ in track.spans)

    if cancelled():
        return None
    length = evidence(current)
    if min(length, evidence(reference)) < 600:
        delay = estimate(current, reference)
        return None if delay is None else Fit(1., delay)
    b = _mask(reference)
    if b is None:
        return None
    scores = []

    for ratio in _RATIOS:
        if cancelled():
            return None
        scaled = _scaled(current, ratio)
        a = _mask(scaled)
        if a is None:
            return None
        hits = _correlate(a, b)[len(a)-6001:len(a)+6000].copy()
        scores.append((float(2*hits.max() / (a.sum()+b.sum())), ratio))
    constant = scores[0][0]
    scores.sort(reverse=True)
    score, ratio = scores[0]
    winner = _scaled(current, ratio)
    if score - scores[1][0] < .03 or cancelled():
        return None
    if ratio != 1:
        if abs(ratio-1)*length < .5:
            return None
        if score - constant < .04:
            fixed = estimate(current, reference)
            if fixed is not None and _consistent(_mask(current), b, fixed):
                return None
    delay = estimate(winner, reference)
    if delay is None or not _consistent(_mask(winner), b, delay):
        return None
    return Fit(ratio, delay)


def sound_label(text: str) -> bool:
    """Only unambiguous, single-line sound cues on a scoring copy."""
    from core.convert import _strip_cue_tags

    bare = _strip_cue_tags(text, vtt=False)
    if text.splitlines() != [text] or bare.splitlines() != [bare]:
        return False
    value = bare.strip().casefold()
    if value.startswith("[") and value.endswith("]"):
        return value[1:-1].strip() in {"music", "applause", "laughter", "silence"}
    return bool(value) and all(c in "♪♫♬♩" or c.isspace() for c in value)

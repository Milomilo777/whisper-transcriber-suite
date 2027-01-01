"""Propose local transcript repairs without writing to a recording or transcript."""
from __future__ import annotations

from collections.abc import Iterator
import math
from typing import Any

from core import reread


def gaps(rows: reread.Cues, duration: float, begin: float = 0.) -> Iterator[tuple[float, float]]:
    """Complement of the union, including both outer edges and overlapping cues."""
    last = begin
    for start, end in sorted((reread._at(r, "start"), reread._at(r, "end")) for r in rows) + [(duration, duration)]:
        if start > end:
            raise ValueError
        stop = min(start, duration)
        while stop - last >= 1:
            edge = last + 25 if stop - last > 30 else stop
            yield last, edge
            last = edge
        last = max(last, end)


def revise(rows: reread.Cues, index: int | None, start: float, end: float,
           text: str, track: int, language: str = "") -> reread.Cues:
    """Copy only the changed row. Keep earlier undo revisions intact."""
    if not text.strip() or not 0 <= start < end or not math.isfinite(end):
        raise ValueError
    result = rows.copy()
    if index is not None:
        row = rows[index]
        if (row["start"], row["end"]) != (start, end):
            raise ValueError
        if row.get("text") == text:
            return rows
        changed = result[index] = dict(row, text=text)
        if language:
            changed["language"] = language
        for key in ("words", "unspaced_break", "hangul_continuation"):
            changed.pop(key, None)
    else:
        if any(r["start"] < end and start < r["end"] for r in rows):
            raise ValueError
        at = next((i for i, row in enumerate(rows) if row["start"] >= end), len(rows))
        new: dict[str, Any] = dict(start=start, end=end, text=text)
        if language:
            new["language"] = language
        if track or any("audio_track" in r for r in rows):
            new["audio_track"] = track
        result.insert(at, new)
    return result


def windows(blocks: Iterator[Any], size: int = 300 * 16000) -> Iterator[tuple[int, Any]]:
    """Hold at most five minutes of decoded audio, including timeline holes."""
    import numpy as np
    pcm = np.empty(size, dtype=np.int16)
    start = used = 0
    for block in blocks:
        n = block if isinstance(block, int) else block.samples
        samples = None if isinstance(block, int) else block.to_ndarray().reshape(-1)
        pos = 0
        while pos < n:
            take = min(size - used, n - pos)
            pcm[used:used+take] = 0 if samples is None else samples[pos:pos+take]
            pos += take
            used += take
            if used == size:
                yield start, pcm.astype("float32") / 32768.
                start += size
                used = 0
    if used:
        yield start, pcm[:used].astype("float32") / 32768.

_RATE = 16000


def _pieces(rows: reread.Cues, blocks: Iterator[Any], begin: float = 0.,
            limit: float = 43200.) -> Iterator[tuple[int | None, float, float, Any]]:
    """Keep a 30-second lookbehind for intervals crossing a decode boundary."""
    import numpy as np

    # The final interval is clipped against decoded samples, never video duration.
    intervals: list[tuple[float, float, int | None]] = [
        (a, b, i) for i, r in enumerate(rows)
        if 0 < (b := reread._at(r, "end")) - (a := reread._at(r, "start")) <= 30 and begin <= a and b <= limit
    ]
    intervals.extend((a, b, None) for a, b in gaps(rows, limit, begin))
    intervals.sort(key=lambda r: r[1])
    pos = end = 0
    tail = np.empty(0, dtype="float32")
    for offset, chunk in windows(blocks, 270 * _RATE):
        end = offset + len(chunk)
        if end > 12 * 3600 * _RATE:
            raise ValueError
        start = offset - len(tail)
        data = np.concatenate((tail, chunk))
        while pos < len(intervals) and round(intervals[pos][1] * _RATE) <= end:
            a, b, index = intervals[pos]
            pos += 1
            yield index, a, b, data[round(a*_RATE)-start:round(b*_RATE)-start]
        tail = data[-30*_RATE:].copy()
        if end >= limit * _RATE:
            return
    if not end:
        raise ValueError
    for a, b, index in intervals[pos:]:
        if index is None and end / _RATE - a >= 1:
            yield None, a, end / _RATE, tail[round(a*_RATE)-end:]
        elif index is not None and round(a*_RATE) < end and b - end / _RATE <= .5:
            # The last line can end a moment after the last decoded sample.
            yield index, a, b, tail[round(a*_RATE)-end:]


def _reading(decoder: Any, samples: Any, language: str) -> str:
    segments, _ = decoder.transcribe(samples, language=language, beam_size=5,
                                     condition_on_previous_text=False, word_timestamps=True)
    parts = []
    for segment in segments:
        if len(parts) >= 32:
            return ""
        parts.append(segment.text)
    text = "".join(parts).strip()
    return "" if reread._loop(text) else text


def recognize(path: str, track: int | None, model: str, rows: reread.Cues,
              languages: list[str], begin: float = 0., limit: float = 43200.) -> list[dict[str, Any]]:
    """Run only inside the cancellable local reader process."""
    from . import offline, script_asr, speech_collect, voice_note
    offline.set_offline(True)
    offline.install_network_guard()
    import av
    from faster_whisper import WhisperModel
    from faster_whisper.vad import get_speech_timestamps

    if not 0 <= begin < limit <= 43200:
        raise ValueError
    decoder = None
    if model:
        script_asr._check(path, model, track or 0)
        decoder = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=2,
                               local_files_only=True)
        if not decoder.model.is_multilingual:
            raise ValueError
    state = speech_collect.Decoding()
    places = []
    with voice_note._open_audio(path) as source:
        if track is None and len(source.streams.audio) == 1:
            track = 0
        if track is None or track < 0 or track >= len(source.streams.audio):
            raise ValueError
        blocks = speech_collect._sound(av, source, _RATE, state, track)
        for index, start, end, samples in _pieces(rows, blocks, begin, limit):
            if state.damaged or state.own_clock:
                raise ValueError
            item = propose(index, start, end, samples, decoder, rows, languages, get_speech_timestamps)
            if item:
                places.append(item)
    if state.damaged or state.own_clock:
        raise ValueError
    return places


def propose(index: int | None, start: float, end: float, samples: Any, decoder: Any,
            rows: reread.Cues, languages: list[str], vad: Any) -> dict[str, Any] | None:
    """Treat the absence of text separately from uncertainty about its spelling."""
    if not len(samples):
        return None
    gap = index is None
    row = {} if index is None else rows[index]
    if gap:
        runs = vad(samples, speech_pad_ms=0, min_silence_duration_ms=300)
        if sum(run["end"] - run["start"] for run in runs) < .8 * _RATE:
            return None
        left = max(0, runs[0]["start"] - _RATE // 5)
        right = runs[-1]["end"] + _RATE // 5
        samples = samples[left:right]
        end = min(end, start + right / _RATE)
        start += left / _RATE
    elif (decoder is None and not row.get("doubt")) or (decoder is not None and end - start < 2):
        return None
    text = language = ""
    if decoder is not None:
        heard, confidence, scores = decoder.detect_language(samples)
        language = next((code for code, _ in scores if code in languages), heard)
        if gap:
            text = _reading(decoder, samples, language)
        else:
            previous = row.get("language")
            mismatch = (previous and heard != previous and confidence >= .65 and
                        end - start >= 2 and heard == language)
            # Low word confidence alone gave significantly worse replacements.
            if not mismatch or (languages and heard not in languages):
                return None
            text = _reading(decoder, samples, heard)
            if not text:
                return None
    return dict(index=index, start=start, end=end, text=text, language=language if text else "")

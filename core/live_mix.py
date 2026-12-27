"""Build a new 16 kHz recording from the *delivered* dual Live files."""
from __future__ import annotations

import io
import logging
import math
import os
import wave
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO

from . import recording_recovery as recovery
from .convert import _remove_staging, _stage_output_chunks
from .live import QUIET_PLAYBACK_RMS, RateConverter, SegmenterConfig, _same_version
from .live_dual import _RECORD, _Span

_RATE = 16000
_WINDOW = 10 * _RATE
_MAX_SPANS = 250_000
logger = logging.getLogger(__name__)


def _check(stream: BinaryIO, expected: os.stat_result | None) -> None:
    if expected and not _same_version(expected, os.fstat(stream.fileno())):
        raise ValueError("Live input changed")


def _clock(audio: BinaryIO, clock: Path, expected: os.stat_result | None = None) -> list[_Span]:
    rate, total = recovery._pcm(audio)
    spans: list[_Span] = []
    first = 0
    limit = rate * (SegmenterConfig().max_chunk_s + 2)
    with clock.open("rb") as stream:
        _check(stream, expected)
        while block := stream.read(_RECORD.size):
            span = _Span(*_RECORD.unpack(block))
            if (len(spans) >= _MAX_SPANS or not math.isfinite(span.start)
                    or span.start < -.1 or span.rate != rate or span.first != first
                    or not 0 < span.frames <= limit or first + span.frames > total
                    or (spans and span.start - spans[-1].start < max(
                        .7 * spans[-1].frames / rate, spans[-1].frames / rate - .25))):
                raise ValueError("Invalid Live clock")
            spans.append(span)
            first += span.frames
    if first != total:
        raise ValueError("Incomplete Live clock")
    # Wall and sample clocks slew against each other. Virtual devices can
    # overlap individual spans substantially, so check the full timeline.
    elapsed = max(s.start + s.frames / rate for s in spans) - spans[0].start
    if elapsed + .1 < .8 * total / rate:
        raise ValueError("Truncated Live timeline")
    return spans


def _end(span: _Span) -> int:
    return round((max(0., span.start) + span.frames / span.rate) * _RATE)


def _voiced(pcm: bytes, rate: int, start: float, threshold: float,
            turns: list[tuple[float, float]], limit: float, scale: float = 1.) -> None:
    """Only count active 20 ms frames inside a speech span, excluding quiet padding."""
    import numpy as np

    values = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    size = max(1, rate // 50)
    samples = np.arange(0, len(values), size)
    energy = np.add.reduceat(values * values, samples)
    power = energy / np.minimum(size, len(values) - samples)
    gate = (threshold * 32768) ** 2
    # System sound can include amplified steady hiss. Estimate its floor
    # only in a block with many rapid sign changes and a stable low band.
    # This affects source votes, never samples in the recording.
    if len(power) >= 12:
        crossings = np.add.reduceat(np.diff(np.signbit(values), prepend=False), samples, dtype=np.int64)
        noisy = power[crossings > size * .1]
        # Automatic gain can raise a continuous noise bed after speech.
        # In that case the crossing rate stays stable even as power rises.
        if (len(power) >= 25 and len(noisy) >= .95 * len(power)
                and np.std(crossings) < .15 * np.mean(crossings)):
            return
        if len(noisy) >= 12:
            low, middle = np.percentile(noisy, (20, 50))
            if 0 < low <= middle < 1.5 * low:
                gate = max(gate, 3.0 * low)
    loud = power > gate
    edges = np.flatnonzero(np.diff(loud, prepend=False, append=False)) * size
    for left, right in zip(edges[::2], edges[1::2]):
        a = start + int(left) * scale / rate
        b = min(limit, start + min(len(values), int(right)) * scale / rate)
        if b <= a or len(turns) >= _MAX_SPANS:
            continue
        if turns and a <= turns[-1][1] + 1e-6:
            turns[-1] = turns[-1][0], max(turns[-1][1], b)
        else:
            turns.append((a, b))


def _blocks(tracks: list[tuple[BinaryIO, list[_Span]]], frames: int,
            turns: list[list[tuple[float, float]]] | None = None, *, invert: bool = False) -> Iterator[bytes]:
    import numpy as np

    header = io.BytesIO()
    with wave.open(header, "wb") as writer:
        writer.setparams((1, 2, _RATE, frames, "NONE", ""))
        writer.writeframesraw(b"")
        yield header.getvalue()

    # Each span is read once. Carry its tail across a window boundary rather
    # than feeding the resampler the same audio again with a new phase.
    output = np.zeros((2, _WINDOW), dtype=np.float32)
    indices = [0, 0]
    input_energy = mixed_energy = 0.
    active = 0
    for offset in range(0, frames, _WINDOW):
        for i, (audio, spans) in enumerate(tracks):
            while indices[i] < len(spans):
                span = spans[indices[i]]
                begin = round(max(0., span.start) * _RATE) - offset
                if begin >= _WINDOW:
                    break
                # Slew contiguous native ranges onto shared boundaries. A
                # device must never add its own tail to the next packet.
                stop = _end(span)
                if indices[i] + 1 < len(spans):
                    following = round(spans[indices[i] + 1].start * _RATE)
                    if following <= stop or (span.frames > 1 and following - stop <= .03 * _RATE):
                        stop = following
                length = stop - offset - begin
                if length < 0 or (not length and span.frames * _RATE > 2 * span.rate):
                    raise ValueError("Invalid Live clock boundary")
                converter = RateConverter(span.rate, _RATE)
                pieces = []
                remaining = span.frames * 2
                while remaining:
                    pcm = audio.read(min(remaining, 128 * 1024))
                    if begin < 0 or not pcm:
                        raise ValueError("Incomplete Live audio")
                    if turns is not None and span.speech:
                        scale = length * span.rate / (_RATE * span.frames)
                        start = (begin + offset) / _RATE + (span.frames - remaining // 2) * scale / span.rate
                        _voiced(pcm, span.rate, start, QUIET_PLAYBACK_RMS if i else SegmenterConfig().silence_rms,
                                turns[i], stop / _RATE, scale)
                    remaining -= len(pcm)
                    # A single native frame has no neighbour to interpolate
                    # against. It may occupy zero or one output sample.
                    converted = pcm if span.frames == 1 else converter.convert(pcm)
                    values = np.frombuffer(converted, dtype="<i2")
                    pieces.append(values)
                if not length:
                    # Its bytes still belonged to this span, not the next.
                    indices[i] += 1
                    continue
                values = np.concatenate(pieces)
                if length != len(values):
                    values = np.interp(np.linspace(0, len(values) - 1, length),
                                       np.arange(len(values)), values)
                end = begin + length
                if end > output.shape[1]:
                    output = np.pad(output, ((0, 0), (0, end - output.shape[1])))
                output[i, begin:end] += values
                indices[i] += 1
        mic, computer = output[:, :min(_WINDOW, frames - offset)]
        chunk = mic - computer if invert else mic + computer
        if not invert:
            # Compare aligned 20 ms frames. Solo speech must not mask cancellation.
            starts = np.arange(0, len(chunk), _RATE // 50)
            left, right, total = (np.add.reduceat(x * x, starts, dtype=np.float64)
                                  for x in (mic, computer, chunk))
            # Ignore isolated clicks and a faint noise floor on an idle input.
            peak = np.maximum.reduceat(mic * mic + computer * computer, starts)
            overlap = ((left + right > 8 * peak)
                       & (np.minimum(left, right) >= .25 * np.maximum(left, right)))
            input_energy += float((left + right)[overlap].sum())
            mixed_energy += float(total[overlap].sum())
            active += int(np.count_nonzero(overlap))
        # Unity gain below the knee. Peak compression is instantaneous and
        # symmetric: neither track ever controls the gain of the other.
        hot = np.abs(chunk) > 30000
        peaks = chunk[hot]
        chunk[hot] = np.sign(peaks) * (30000 + 2767 * np.tanh((np.abs(peaks) - 30000) / 2767))
        yield np.rint(chunk).astype("<i2").tobytes()
        output = np.pad(output[:, _WINDOW:], ((0, 0), (0, _WINDOW)))

    # Require sustained input and a 20 dB loss against combined source power.
    # Abort staging before publication and render the entire take in one polarity.
    if active >= 10 and mixed_energy < .01 * input_energy:
        raise _Cancellation


class _Cancellation(Exception):
    pass


def separate_marks(paths: list[str], clocks: list[str], stamps: dict[str, os.stat_result],
                   marks: list[float]) -> tuple[list[list[float]], list[float]]:
    """Only a uniquely audible native track can own a mark after mix failure."""
    from bisect import bisect_right

    choices: list[list[tuple[int, float]]] = [[] for _ in marks]
    mapped: list[list[float]] = [[] for _ in paths]
    # A dual take can have one empty WAV but two clocks. Delivery keeps
    # the native basename, possibly followed by a collision suffix.
    computer = len(paths) == 1 and Path(paths[0]).stem.startswith(("live-computer", "live-loopback"))
    if len(paths) == 1:
        prefix = "live-loopback" if computer else "live-mic"
        clocks = [clock for clock in clocks if Path(clock).stem.startswith(prefix)]
    if len(clocks) != len(paths):
        return mapped, list(marks)
    for i, (path, clock) in enumerate(zip(paths, clocks)):
        try:
            with open(path, "rb") as audio:
                _check(audio, stamps.get(path))
                spans = _clock(audio, Path(clock), stamps.get(clock))
                starts = [s.start for s in spans]
                for j, moment in enumerate(marks):
                    k = bisect_right(starts, moment) - 1
                    if k < 0 or not spans[k].speech:
                        continue
                    span = spans[k]
                    duration = span.frames / span.rate
                    if k + 1 < len(spans) and starts[k + 1] - span.start <= duration + .03:
                        duration = starts[k + 1] - span.start
                    if moment >= span.start + duration:
                        continue
                    frame = span.first + (moment - span.start) * span.frames / duration
                    left = max(span.first, int(frame) - span.rate // 20)
                    right = min(span.first + span.frames, int(frame) + span.rate // 20)
                    audio.seek(44 + 2 * left)
                    pcm = audio.read(2 * (right - left))
                    if len(pcm) != 2 * (right - left):
                        raise OSError("Incomplete Live audio")
                    turns: list[tuple[float, float]] = []
                    playback = i == 1 or computer
                    _voiced(pcm, span.rate, 0., QUIET_PLAYBACK_RMS if playback else SegmenterConfig().silence_rms,
                            turns, 1.)
                    if turns:
                        choices[j].append((i, frame / span.rate))
        except Exception:
            logger.warning("Cannot map Live marks on track %d", i + 1)
            # An unreadable peer is not evidence of silence. Keep both
            # recordings and report the times whose ownership is unknown.
            return mapped, list(marks)
    skipped = []
    for moment, matches in zip(marks, choices):
        if len(matches) == 1:
            index, seconds = matches[0]
            mapped[index].append(seconds)
        else:
            skipped.append(moment)
    return mapped, skipped


def _mix(paths: Sequence[str], clocks: Sequence[str], labels: tuple[str, str],
         stamps: dict[str, os.stat_result], background: bool) -> Path:
    folder = Path(paths[0]).parent
    target = str(folder.parent / (folder.name + ".wav"))
    if len(clocks) != 2 or any(Path(p).parent != folder for p in (*paths, *clocks)):
        raise ValueError("Incomplete Live pair")
    with ExitStack() as opened:
        tracks: list[tuple[BinaryIO, list[_Span]]] = []
        for path, clock in zip(paths, clocks):
            audio = opened.enter_context(open(path, "rb"))
            _check(audio, stamps.get(path))
            tracks.append((audio, _clock(audio, Path(clock), stamps.get(clock))))
        frames = max(_end(span) for _, spans in tracks for span in spans)
        # Reject absurd timestamps before they can fill a disk with silence.
        duration = max(sum(s.frames for s in spans) / spans[0].rate for _, spans in tracks)
        if frames > _RATE * (2 * duration + 60) or frames * 2 > recovery.MAX_PCM_BYTES:
            raise ValueError("Implausible Live duration")
        turns: list[list[tuple[float, float]]] = [[], []]
        try:
            staged = _stage_output_chunks(target, _blocks(tracks, frames, turns))
        except _Cancellation:
            for audio, _ in tracks:
                audio.seek(44)
            staged = _stage_output_chunks(target, _blocks(tracks, frames, invert=True))
        try:
            with open(staged, "rb") as result:
                if recovery._pcm(result) != (_RATE, frames):
                    raise ValueError("Incomplete Live mix")
            with wave.open(staged, "rb") as wav:
                if wav.getnframes() != frames:
                    raise ValueError("Wrong Live duration")
        except BaseException:
            _remove_staging(staged)
            raise
        published = recovery._publish_copy(staged, target)
        stamps[str(published)] = published.stat()
    recovery.sync_directory(published.parent)
    try:
        from . import live_sidecar

        save = live_sidecar.save_async if background else live_sidecar.save
        save(stamps[str(published)], labels, turns)
    except Exception:
        logger.warning("Could not save the Live speaker labels")
    return published


def prepare(paths: Sequence[str], labels: tuple[str, str] = ("Me", "Computer"),
            *, clocks: Sequence[str], stamps: dict[str, os.stat_result] | None = None,
            background: bool = False) -> list[str]:
    """Mic first. On any error the unmodified recordings are still queueable."""
    if len(paths) == 2:
        try:
            return [str(_mix(paths, clocks, labels, stamps if stamps is not None else {}, background))]
        except Exception as error:
            logger.warning("Using separate Live recordings (%s)", type(error).__name__)
    return list(paths)

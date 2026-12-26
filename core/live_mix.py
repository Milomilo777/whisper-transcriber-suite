"""Build a new 16 kHz recording from the *delivered* dual Live files."""
from __future__ import annotations

import io
import logging
import math
import wave
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO

from . import recording_recovery as recovery
from .convert import _remove_staging, _stage_output_chunks
from .live import RateConverter, SegmenterConfig
from .live_dual import _RECORD, _Span

_RATE = 16000
_WINDOW = 10 * _RATE
_MAX_SPANS = 250_000
logger = logging.getLogger(__name__)


def _clock(audio: BinaryIO, clock: Path) -> list[_Span]:
    rate, total = recovery._pcm(audio)
    spans: list[_Span] = []
    first = 0
    limit = rate * (SegmenterConfig().max_chunk_s + 2)
    with clock.open("rb") as stream:
        while block := stream.read(_RECORD.size):
            span = _Span(*_RECORD.unpack(block))
            if (len(spans) >= _MAX_SPANS or not math.isfinite(span.start)
                    or span.start < -.1 or span.rate != rate or span.first != first
                    or not 0 < span.frames <= limit or first + span.frames > total
                    or (spans and span.start < spans[-1].start)):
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


def _blocks(tracks: list[tuple[BinaryIO, list[_Span]]], frames: int) -> Iterator[bytes]:
    import numpy as np

    header = io.BytesIO()
    with wave.open(header, "wb") as writer:
        writer.setparams((1, 2, _RATE, frames, "NONE", ""))
        writer.writeframesraw(b"")
        yield header.getvalue()

    # Each span is read once. Carry its tail across a window boundary rather
    # than feeding the resampler the same audio again with a new phase.
    output = np.zeros(_WINDOW, dtype=np.float32)
    indices = [0, 0]
    for offset in range(0, frames, _WINDOW):
        for i, (audio, spans) in enumerate(tracks):
            while indices[i] < len(spans):
                span = spans[indices[i]]
                begin = round(max(0., span.start) * _RATE) - offset
                if begin >= _WINDOW:
                    break
                converter = RateConverter(span.rate, _RATE)
                remaining = span.frames * 2
                while remaining:
                    pcm = audio.read(min(remaining, 128 * 1024))
                    if begin < 0 or not pcm:
                        raise ValueError("Incomplete Live audio")
                    remaining -= len(pcm)
                    values = np.frombuffer(converter.convert(pcm), dtype="<i2")
                    end = begin + len(values)
                    if end > len(output):
                        output = np.pad(output, (0, end - len(output)))
                    output[begin:end] += values
                    begin = end
                indices[i] += 1
        chunk = output[:min(_WINDOW, frames - offset)]
        # Unity gain below the knee. Peak compression is instantaneous and
        # symmetric: neither track ever controls the gain of the other.
        hot = np.abs(chunk) > 30000
        peaks = chunk[hot]
        chunk[hot] = np.sign(peaks) * (30000 + 2767 * np.tanh((np.abs(peaks) - 30000) / 2767))
        yield np.rint(chunk).astype("<i2").tobytes()
        output = np.pad(output[_WINDOW:], (0, _WINDOW))


def _mix(paths: Sequence[str], clocks: Sequence[str], labels: tuple[str, str]) -> Path:
    folder = Path(paths[0]).parent
    target = str(folder.parent / (folder.name + ".wav"))
    if len(clocks) != 2 or any(Path(p).parent != folder for p in (*paths, *clocks)):
        raise ValueError("Incomplete Live pair")
    with ExitStack() as opened:
        tracks: list[tuple[BinaryIO, list[_Span]]] = []
        for path, clock in zip(paths, clocks):
            audio = opened.enter_context(open(path, "rb"))
            tracks.append((audio, _clock(audio, Path(clock))))
        frames = max(_end(span) for _, spans in tracks for span in spans)
        # Reject absurd timestamps before they can fill a disk with silence.
        duration = max(sum(s.frames for s in spans) / spans[0].rate for _, spans in tracks)
        if frames > _RATE * (2 * duration + 60) or frames * 2 > recovery.MAX_PCM_BYTES:
            raise ValueError("Implausible Live duration")
        staged = _stage_output_chunks(target, _blocks(tracks, frames))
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
    recovery.sync_directory(published.parent)
    try:
        from . import live_sidecar

        live_sidecar.save(published.stat(), labels, [
            [(max(0., s.start), _end(s) / _RATE) for s in spans if s.speech]
            for _, spans in tracks
        ])
    except Exception:
        logger.warning("Could not save the Live speaker labels")
    return published


def prepare(paths: Sequence[str], labels: tuple[str, str] = ("Me", "Computer"),
            *, clocks: Sequence[str]) -> list[str]:
    """Mic first. On any error the unmodified recordings are still queueable."""
    if len(paths) == 2:
        try:
            return [str(_mix(paths, clocks, labels))]
        except Exception as error:
            logger.warning("Using separate Live recordings (%s)", type(error).__name__)
    return list(paths)

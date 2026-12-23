"""Decode and gather the speech-only audio of a long file without extra copies.

faster-whisper (checked on 1.2.1) builds the speech-only audio for the plain
(CPU) path in ``vad.collect_chunks`` with an unlimited ``max_duration`` by
growing one array: ``current = np.concatenate((current, audio[start:end]))``
for every speech region the VAD found. Each step copies everything gathered
so far, so the work grows with the square of the file length: a long lecture
has thousands of speech regions, and the copies add up to hundreds of GB for a
multi-hour file. Measured before language detection with ``small`` on a 4-core
laptop: 20 s for 1 hour of audio, 57 s for 2 hours, 110 s for 3 hours.

:func:`install` routes ``collect_chunks`` (in ``faster_whisper.vad`` and the
name ``faster_whisper.transcribe`` imported from it) through a version that,
for ``max_duration == inf``, joins all regions with ONE ``np.concatenate`` and
returns the same list and metadata as upstream. Finite ``max_duration`` calls
(the batched GPU pipeline) take upstream's code unchanged. :func:`install`
checks the fast path against upstream first and leaves faster-whisper alone if
they differ.

One float32 copy of the audio is about 230 MB per hour, and upstream holds up to three
at once (the decoded file, the joined speech, ``np.concatenate`` of that one array), plus
the 16-bit samples while it decodes. So the plain path also decodes into ONE buffer
(:func:`decode_audio`), moves the speech regions together inside that buffer, and pads it
for the VAD without a copy. Peak private memory above the loaded model for 2 hours of
speech: 1410 MB before, 800 MB with this module (``tiny``, CPU int8).

:func:`decode_audio` also reads what upstream loses. PyAV's decoding iterator is finished
after its first error, so one damaged packet ended the audio there; here each packet is
decoded on its own and a damaged one is left out. And a packet that starts later than the
sound before it ended (lost packets, a gap in a recording, a track that starts late) gets
silence in front, so the times of the words are the times of the media.
"""
from __future__ import annotations

import logging
import math
import os
from bisect import bisect_left
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate
from typing import Any, Callable, Iterator

logger = logging.getLogger(__name__)

_MARKER = "_wts_speech_collect"
_batch_source_bounds: ContextVar[bool] = ContextVar("batch_source_bounds", default=False)


@contextmanager
def batch_source_bounds() -> Iterator[None]:
    """Include original audio bounds in the metadata returned to the batched decoder."""
    token = _batch_source_bounds.set(True)
    try:
        yield
    finally:
        _batch_source_bounds.reset(token)


def _add_source_ends(chunks: list[dict], metadata: list[dict], rate: int) -> list[dict]:
    cumulative_ends = list(accumulate(piece["end"] - piece["start"] for piece in chunks))
    result = []
    for window in metadata:
        end = round((window["offset"] + window["duration"]) * rate)
        index = bisect_left(cumulative_ends, end)
        if end > 0 and index < len(chunks):
            # Equality belongs to the preceding piece. The next one can
            # start after a silence gap or after a different decoder window.
            source_end = chunks[index]["end"] - (cumulative_ends[index] - end)
            window = dict(window, _wts_source_end=source_end / rate)
        result.append(window)
    return result


# The VAD pads the audio to whole 512-sample frames; decode_audio() leaves that room.
_PAD_SAMPLES = 512
_SAMPLES_PER_BLOCK = 500_000  # as faster_whisper.audio.decode_audio


def _buffer_type() -> Any:
    """ndarray subclass for audio that only this ``transcribe()`` call reads (cached)."""
    import numpy as np

    global _BUFFER_TYPE
    if _BUFFER_TYPE is not None:
        return _BUFFER_TYPE

    class AudioBuffer(np.ndarray):
        """The decoded file: numpy calls that would copy all of it get the buffer itself."""

        spare: Any = None  # the whole buffer, _PAD_SAMPLES zeros longer than the audio

        def __array_function__(self, func: Any, types: Any, args: Any, kwargs: Any) -> Any:
            if func is np.concatenate and set(kwargs) <= {"axis"} and len(args) == 1:
                arrays = args[0]
                if len(arrays) == 1 and arrays[0] is self:
                    return self.view(np.ndarray)
            elif func is np.pad and not kwargs and len(args) == 2 and args[0] is self:
                before, after = args[1]
                # Only the windowed VAD copies before the model writes into its input.
                if (self.spare is not None and before == 0 and after <= _PAD_SAMPLES
                        and _vad_copies(len(self))):
                    return self.spare[:len(self) + after]
            return super().__array_function__(func, types, args, kwargs)

    _BUFFER_TYPE = AudioBuffer
    return AudioBuffer


_BUFFER_TYPE: Any = None


def _vad_copies(samples: int) -> bool:
    from .vad_window import SAMPLE_RATE, window_seconds_in_use

    return 0 < window_seconds_in_use() * SAMPLE_RATE < samples


@dataclass
class Decoding:
    """What one decode met on its way through a file."""

    seconds: float = 0.0  # with the silence that was put in
    damaged: int = 0  # packets left out
    own_clock: bool = False  # FFmpeg seeks and cuts this file on another timeline


#: Seconds. The same step for which FFmpeg's ``aresample=async=1`` puts silence in.
GAP_MIN = 0.1
#: A longer gap is believed only when the file is announced to be that long: a broken
#: clock can jump by hours.
GAP_MAX = 600.0
#: A step back of this much is a restarted clock (parts joined into one file). FFmpeg
#: also takes such a step forward in an MPEG transport stream for one.
CLOCK_RESTART = 10.0
#: Formats without timestamps: FFmpeg counts packets and does not know how long a damaged place is.
#: (Its AAC reader also drops bytes without a word, so there a part of the lost time stays unknown.)
_COUNTED_CLOCK = frozenset({"mp3", "aac", "ac3", "eac3"})
#: Bytes in the longest valid frame (MPEG audio, AC-3); a longer packet is a damaged place.
_FRAME_BYTES_MAX = {"mp3": 1729, "ac3": 4096, "eac3": 4096}
_READ_ERRORS_MAX = 100
_decodings: dict[str, Decoding] = {}


def decoding_of(path: str) -> Decoding | None:
    """What the last decode of this file in this process met."""
    return _decodings.get(os.path.abspath(path))


def forget() -> None:
    """The next job may find other files at the same paths."""
    _decodings.clear()
    _has_damaged_place.cache_clear()


def has_own_clock(path: str) -> bool:
    found = decoding_of(path)
    return found.own_clock if found is not None else _has_damaged_place(path)


@lru_cache(maxsize=8)
def _has_damaged_place(path: str) -> bool:
    """For a file not decoded yet: reads the packets of a format without timestamps."""
    from faster_whisper import audio

    av: Any = getattr(audio, "av")
    try:
        with av.open(path, mode="r", metadata_errors="ignore") as container:
            longest = _FRAME_BYTES_MAX.get(container.format.name)
            return longest is not None and any(packet.size > longest for packet in _packets(av, container))
    except (av.error.FFmpegError, IndexError) as error:
        logger.warning("Could not look for damaged audio: %s", type(error).__name__)
        return False


def remember_own_clock(path: str) -> None:
    """An earlier run found this; see :class:`Decoding`."""
    _decodings.setdefault(os.path.abspath(path), Decoding()).own_clock = True


def has_gaps(path: str) -> bool:
    """Whether the timestamps of the audio jump. Reads the packets, decodes nothing."""
    from faster_whisper import audio

    av: Any = getattr(audio, "av")
    try:
        with av.open(path, mode="r", metadata_errors="ignore") as container:
            codec = container.streams.audio[0].codec_context
            frame = (codec.frame_size or 0) / (codec.sample_rate or 1)
            # MP4 stores the distance to the next packet as the length of a packet.
            by_frame = frame > 0 and "mp4" in container.format.name
            end = None
            for packet in _packets(av, container):
                if packet.pts is None:
                    continue
                at = float(packet.pts * packet.time_base)
                if end is not None and not -1.0 < at - end <= GAP_MIN:
                    return True
                length = 0.0 if by_frame else float((packet.duration or 0) * packet.time_base)
                end = at + max(length, frame)
    except (av.error.FFmpegError, IndexError) as error:
        logger.warning("Could not look for gaps in the audio: %s", type(error).__name__)
    return False


def write_decoded(path: str, target: str) -> None:
    """A 16 kHz mono WAV of the whole file, on the timeline of :func:`decode_audio`."""
    import wave

    from faster_whisper import audio

    av: Any = getattr(audio, "av")
    with (av.open(path, mode="r", metadata_errors="ignore") as container,
          wave.open(target, "wb") as out):
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        for sound in _sound(av, container, 16000, Decoding()):
            out.writeframesraw(bytes(2 * sound) if isinstance(sound, int) else sound.to_ndarray().tobytes())


def _packets(av: Any, container: Any) -> Iterator[Any]:
    """Audio packets, read on after a damaged place in the container."""
    errors = 0
    while True:
        try:
            for packet in container.demux(container.streams.audio[0]):
                errors = 0
                yield packet
            return
        except av.error.InvalidDataError:
            errors += 1
            if errors >= _READ_ERRORS_MAX:
                return


def _sound(av: Any, container: Any, rate: int, result: Decoding) -> Iterator[Any]:
    """16-bit mono blocks on the media's timeline; an int is that many samples of silence."""
    resampler: Any = None
    fifo: Any = None
    shape: Any = None
    origin = None if container.start_time is None else container.start_time / av.time_base
    announced = (container.duration or 0) / av.time_base
    failure = None
    counted = container.format.name in _COUNTED_CLOCK
    good_bytes = good_seconds = 0.0
    good_end = None  # position in the file
    broken = tagged = False  # since the last good packet

    def rest() -> Iterator[Any]:
        if fifo is not None and fifo.samples > 0:
            yield from resampler.resample(fifo.read())
        if resampler is not None:
            yield from resampler.resample(None)

    for packet in _packets(av, container):
        try:
            frames = packet.decode()
        except av.error.MemoryError:
            raise
        except av.error.FFmpegError as error:
            result.damaged += 1
            failure = error
            broken = True
            tagged = tagged or b"ID3" in bytes(packet)  # of a joined file; a picture in it is not sound
            continue
        if counted and packet.size:
            if broken and good_end is not None and packet.pos is not None:
                origin = None
                lost = min((packet.pos - good_end) * good_seconds / good_bytes, GAP_MAX)
                if lost > 0 and not tagged:
                    yield from rest()
                    shape = None
                    yield round(lost * rate)
                    result.seconds += lost
                    result.own_clock = True
            broken = tagged = False
            good_bytes += packet.size
            good_seconds += sum(frame.samples / frame.sample_rate for frame in frames)
            good_end = None if packet.pos is None else packet.pos + packet.size
        for frame in frames:
            if frame.pts is not None and frame.time_base:
                at = float(frame.pts * frame.time_base)
                if origin is None:
                    origin = at - result.seconds
                gap = at - origin - result.seconds
                if gap < -1.0 or (gap > CLOCK_RESTART and "mpegts" in container.format.name):
                    result.own_clock = True
                if gap < -CLOCK_RESTART or (gap > GAP_MAX and at - origin > announced + 1):
                    origin += gap
                    result.own_clock = True
                elif gap > GAP_MIN:
                    yield from rest()
                    shape = None
                    yield round(gap * rate)
                    result.seconds += gap
            now = frame.format.name, frame.layout.name, frame.sample_rate
            if now != shape:  # first frame, or another kind of audio in a joined file
                if shape is not None:
                    yield from rest()
                shape = now
                resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=rate)
                fifo = av.audio.fifo.AudioFifo()
            frame.pts = None  # as upstream: the resampler must not judge the timestamps
            result.seconds += frame.samples / frame.sample_rate
            fifo.write(frame)
            if fifo.samples >= _SAMPLES_PER_BLOCK:
                yield from resampler.resample(fifo.read())
    if failure is not None and not result.seconds:
        raise failure
    if shape is not None:
        yield from rest()


# Adapted from faster-whisper (https://github.com/SYSTRAN/faster-whisper) — decode_audio(),
# with the samples converted block by block into one buffer.
def decode_audio(input_file: Any, sampling_rate: int = 16000) -> Any:
    """``faster_whisper.audio.decode_audio`` (mono) in one float copy, to the real end."""
    import gc

    import numpy as np
    from faster_whisper import audio

    fw_audio: Any = audio
    av = fw_audio.av
    result = Decoding()
    blocks: list[Any] = []
    with av.open(input_file, mode="r", metadata_errors="ignore") as container:
        for sound in _sound(av, container, sampling_rate, result):
            blocks.append(sound if isinstance(sound, int) else sound.to_ndarray().reshape(-1))
    gc.collect()  # the resampler is freed late otherwise (faster-whisper issue 390)
    if isinstance(input_file, str):
        _decodings[os.path.abspath(input_file)] = result

    length = sum(block if isinstance(block, int) else len(block) for block in blocks)
    whole = np.empty(length + _PAD_SAMPLES, dtype=np.float32)
    whole[length:] = 0.0
    at = 0
    blocks.reverse()
    while blocks:
        block = blocks.pop()
        if isinstance(block, int):
            whole[at:at + block] = 0.0
            at += block
            continue
        np.divide(block, 32768.0, out=whole[at:at + len(block)], dtype=np.float32)
        at += len(block)
    decoded: Any = whole[:length].view(_buffer_type())
    decoded.spare = whole
    return decoded


def _join_in_place(audio: Any, chunks: list[dict]) -> Any:
    """Move the (ascending) regions of our own buffer together; the rest is dropped."""
    at = 0
    for chunk in chunks:
        piece = audio[chunk["start"]:chunk["end"]]
        audio[at:at + len(piece)] = piece  # numpy copes with an overlap
        at += len(piece)
    return audio[:at]


def gather_speech(audio: Any, chunks: list[dict], sampling_rate: int = 16000) -> tuple[list, list]:
    """``collect_chunks(audio, chunks, sampling_rate, max_duration=inf)`` in at most one copy."""
    import numpy as np

    duration = sum(chunk["end"] - chunk["start"] for chunk in chunks)
    metadata = {
        "offset": 0 / sampling_rate,
        "duration": duration / sampling_rate,
        "segments": list(chunks),
    }
    ends = [0, *(chunk["end"] for chunk in chunks)]
    if (_BUFFER_TYPE is not None and isinstance(audio, _BUFFER_TYPE) and audio.spare is not None
            and all(end <= chunk["start"] <= chunk["end"] for end, chunk in zip(ends, chunks))):
        return [_join_in_place(audio, chunks)], [metadata]
    pieces = [np.array([], dtype=np.float32)]
    pieces.extend(audio[chunk["start"]:chunk["end"]] for chunk in chunks)
    return [np.concatenate(pieces)], [metadata]


def _make_collect(original: Callable[..., Any]) -> Callable[..., Any]:
    def collect_chunks(audio: Any, chunks: list[dict], sampling_rate: int = 16000,
                       max_duration: float = float("inf"), *args: Any, **kwargs: Any) -> Any:
        if args or kwargs or not chunks or not (
                isinstance(max_duration, float) and math.isinf(max_duration)
                and max_duration > 0):
            # Arguments a later faster-whisper may add: only upstream knows them.
            result = original(audio, chunks, sampling_rate, max_duration, *args, **kwargs)
            if _batch_source_bounds.get() and chunks:
                audio_chunks, metadata = result
                return audio_chunks, _add_source_ends(chunks, metadata, sampling_rate)
            return result
        return gather_speech(audio, chunks, sampling_rate)

    setattr(collect_chunks, _MARKER, True)
    setattr(collect_chunks, "__wrapped__", original)
    return collect_chunks


def _matches_upstream(original: Callable[..., Any]) -> bool:
    import numpy as np

    audio = np.arange(4000, dtype=np.float32) / 4000
    chunks = [{"start": 10, "end": 500}, {"start": 500, "end": 510},
              {"start": 900, "end": 900}, {"start": 1200, "end": 3999}]
    want_audio, want_meta = original(audio, [dict(c) for c in chunks], 16000)
    got_audio, got_meta = gather_speech(audio, [dict(c) for c in chunks], 16000)
    if len(want_audio) != 1 or len(got_audio) != 1:
        return False
    return (want_audio[0].dtype == got_audio[0].dtype
            and np.array_equal(want_audio[0], got_audio[0])
            and want_meta == got_meta)


def _one_buffer_matches(original_decode: Callable[..., Any], original_collect: Callable[..., Any]) -> bool:
    """Compare the one-buffer path with upstream on 40 s of generated 8 kHz audio."""
    import io
    import wave

    import numpy as np

    samples = np.random.default_rng(7).integers(-32768, 32768, 320_000, dtype=np.int16)
    wav = io.BytesIO()
    with wave.open(wav, "wb") as out:
        out.setparams((1, 2, 8000, 0, "NONE", ""))
        out.writeframes(samples.tobytes())
    want = original_decode(io.BytesIO(wav.getvalue()))
    got = decode_audio(io.BytesIO(wav.getvalue()))
    if want.dtype != got.dtype or not np.array_equal(want, got):
        return False
    if not np.array_equal(np.pad(want, (0, 512)), np.pad(got, (0, 512))):
        return False
    chunks = [{"start": 5, "end": 200_000}, {"start": 200_000, "end": 200_700},
              {"start": 201_000, "end": 639_000}]
    want_audio, _meta = original_collect(want, [dict(c) for c in chunks], 16000)
    got_audio, _meta = gather_speech(got, chunks, 16000)
    joined = np.concatenate(got_audio, axis=0)
    return type(joined) is np.ndarray and np.array_equal(np.concatenate(want_audio, axis=0), joined)


def _install_decoder(fw_transcribe: Any, original_collect: Callable[..., Any]) -> None:
    """Let the plain ``transcribe()`` work in one audio buffer (see the module text).

    Only for the releases whose ``transcribe()`` was read: the audio is moved in place, so
    nothing may read the decoded file after ``collect_chunks``.
    """
    from faster_whisper import __version__ as version

    current = getattr(fw_transcribe, "decode_audio", None)
    if current is None or getattr(current, _MARKER, False) or not version.startswith("1.2."):
        return
    try:
        if not _one_buffer_matches(current, original_collect):
            logger.warning("one-buffer decode not used: this faster-whisper decodes differently")
            return
    except Exception as e:  # noqa: BLE001 - any upstream difference: keep upstream
        logger.warning("one-buffer decode not used: self-check failed (%s: %s)", type(e).__name__, e)
        return

    def decode(input_file: Any, sampling_rate: int = 16000, split_stereo: bool = False,
               *args: Any, **kwargs: Any) -> Any:
        if split_stereo or args or kwargs:
            return current(input_file, sampling_rate, split_stereo, *args, **kwargs)
        return decode_audio(input_file, sampling_rate)

    setattr(decode, _MARKER, True)
    setattr(decode, "__wrapped__", current)
    fw_transcribe.decode_audio = decode


def install() -> bool:
    """Route faster-whisper's ``collect_chunks`` through the one-copy version.

    Idempotent. Returns False and changes nothing when faster-whisper's VAD
    module has another shape or its result differs from the fast path.
    """
    try:
        from faster_whisper import transcribe as fw_transcribe
        from faster_whisper import vad as fw_vad
    except Exception as e:  # noqa: BLE001 - optional engine, any import error
        logger.warning("speech gather unavailable (faster_whisper: %s)", e)
        return False
    current = getattr(fw_vad, "collect_chunks", None)
    if current is None or not callable(current):
        logger.warning("speech gather unavailable: faster_whisper.vad.collect_chunks missing")
        return False
    if not getattr(current, _MARKER, False):
        try:
            ok = _matches_upstream(current)
        except Exception as e:  # noqa: BLE001 - any upstream difference: keep upstream
            logger.warning("speech gather not used: self-check failed (%s: %s)",
                           type(e).__name__, e)
            return False
        if not ok:
            logger.warning("speech gather not used: this faster-whisper collects differently")
            return False
        current = _make_collect(current)
        fw_vad.collect_chunks = current
    # transcribe.py imported the name at its own import time.
    if getattr(fw_transcribe, "collect_chunks", None) is not current:
        imported = getattr(fw_transcribe, "collect_chunks", None)
        if imported is getattr(current, "__wrapped__", None):
            fw_transcribe.collect_chunks = current
        elif imported is not None and not getattr(imported, _MARKER, False):
            logger.warning("speech gather: faster_whisper.transcribe holds another collect_chunks")
            return False
    _install_decoder(fw_transcribe, getattr(current, "__wrapped__", current))
    return True

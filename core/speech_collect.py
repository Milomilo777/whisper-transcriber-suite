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
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import accumulate
from typing import Any, Callable, Iterator, Literal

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
            # At a cut, the next window starts after the removed silence.
            start = round(window["offset"] * rate)
            first = bisect_right(cumulative_ends, start)
            if 0 <= start < end:
                window["_wts_source_start"] = (chunks[first]["end"] - cumulative_ends[first] + start) / rate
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
#: also takes such a step forward in an MPEG stream for one.
CLOCK_RESTART = 10.0
#: FFmpeg starts these at the first packet of the chosen track, not of the media
#: (a program stream, "mpeg", only when it seeks).
_MPEG_STREAMS = frozenset({"mpegts", "mpeg"})
#: Longer silence is left out and the times count without it: it would fill the memory
#: and the disk, and a clock that says so is a broken one.
SILENCE_MAX = 12 * 3600.0
#: Formats without timestamps: FFmpeg counts packets and does not know how long a damaged place is.
#: (Its AAC reader also drops bytes without a word, so there a part of the lost time stays unknown.)
_COUNTED_CLOCK = frozenset({"mp3", "aac", "ac3", "eac3"})
#: Bytes in the longest valid frame (MPEG audio, AC-3); a longer packet is a damaged place.
_FRAME_BYTES_MAX = {"mp3": 1729, "ac3": 4096, "eac3": 4096}
_READ_ERRORS_MAX = 100
_COVER = 0x400  # FFmpeg's AV_DISPOSITION_ATTACHED_PIC
_decodings: dict[str, Decoding] = {}
_clocks: dict[str, tuple[bool, bool]] = {}
ChannelKey = tuple[str, int, int, int, int, tuple[float, float | None] | None]
_Choice = bool | Literal["adaptive"]
_first_channel: dict[ChannelKey, _Choice] = {}


def _channel_key(path: str, ordinal: int = 0, *,
                 span: tuple[float, float | None] | None = None) -> ChannelKey | None:
    # A retry may replace a recording at the same path. A share that cannot
    # describe the file only costs the memory of the choice, not the job.
    try:
        info = os.stat(path)
    except OSError:
        return None
    return os.path.abspath(path), ordinal, info.st_ino, info.st_size, info.st_mtime_ns, span


def _go_on() -> None:
    """The check of a caller that cannot be cancelled."""


def decoding_of(path: str) -> Decoding | None:
    """What the last decode of this file in this process met."""
    return _decodings.get(os.path.abspath(path))


def forget() -> None:
    """The next job may find other files at the same paths."""
    _decodings.clear()
    _clocks.clear()
    _first_channel.clear()


def has_own_clock(
    path: str, check: Callable[[], None] = _go_on, progress: Callable[[float], None] | None = None,
) -> bool:
    """See :class:`Decoding`. Reads the packets of a file that was not decoded yet: ``check``
    runs at each one and may raise, ``progress`` hears how much is read (0 to 100)."""
    found = decoding_of(path)
    return found.own_clock if found is not None else _packet_clock(path, check, progress)[1]


def remember_own_clock(path: str) -> None:
    """An earlier run found this; see :class:`Decoding`."""
    _decodings.setdefault(os.path.abspath(path), Decoding()).own_clock = True


def has_gaps(path: str, check: Callable[[], None] = _go_on) -> bool:
    """Whether the timestamps of the audio jump. Reads the packets, decodes nothing."""
    return _packet_clock(path, check)[0]


def _packet_clock(
    path: str, check: Callable[[], None] = _go_on, progress: Callable[[float], None] | None = None,
) -> tuple[bool, bool]:
    """``(has_gaps(), has_own_clock())`` of a file that was not decoded yet."""
    if path not in _clocks:
        _clocks[path] = _read_packet_clock(path, check, progress)  # nothing when the check raises
    return _clocks[path]


def _read_packet_clock(
    path: str, check: Callable[[], None], progress: Callable[[float], None] | None = None, *, strict: bool = False,
) -> tuple[bool, bool]:
    from faster_whisper import audio

    av: Any = getattr(audio, "av")
    gaps = own = False
    try:
        with av.open(path, mode="r", metadata_errors="ignore") as container:
            longest = _FRAME_BYTES_MAX.get(container.format.name)
            mpeg = container.format.name in _MPEG_STREAMS
            begin = None if container.start_time is None else container.start_time / av.time_base
            codec = container.streams.audio[0].codec_context
            if codec.channels == 1 and (key := _channel_key(path)):
                _first_channel[key] = False
            frame = (codec.frame_size or 0) / (codec.sample_rate or 1)
            # MP4 stores the distance to the next packet as the length of a packet.
            by_frame = frame > 0 and "mp4" in container.format.name
            adts = container.format.name == "aac"
            rate_index = None
            end = None
            # The picture is read too, so that a long part without sound can be cancelled.
            picture = _Picture()
            for packet in _packets(av, container, 0, picture, check):
                if progress is not None and packet.pos is not None and container.size > 0:
                    progress(100 * packet.pos / container.size)
                own = own or (longest is not None and packet.size > longest)
                if adts and packet.size >= 7:
                    # ADTS sampling_frequency_index. Seeking counts all frames at the first rate.
                    header = bytes(packet)[:3]
                    if header[0] == 255 and header[1] & 0xF6 == 0xF0:
                        current = header[2] >> 2 & 15
                        if rate_index is not None and current != rate_index:
                            own = True
                            break
                        rate_index = current
                if packet.pts is None:
                    continue
                at = float(packet.pts * packet.time_base)
                if end is None:
                    own = own or picture.last > 0 or (mpeg and begin is not None and at - begin > GAP_MIN)
                else:
                    gaps = gaps or not -1.0 < at - end <= GAP_MIN
                    own = own or at - end < -GAP_MIN or (mpeg and at - end > CLOCK_RESTART)
                if gaps and own:
                    break
                length = 0.0 if by_frame else float((packet.duration or 0) * packet.time_base)
                end = at + max(length, frame)
    except (av.error.FFmpegError, IndexError) as error:
        if strict:
            raise
        logger.warning("Could not look for gaps in the audio: %s", type(error).__name__)
    return gaps, own


def write_decoded(
    path: str, target: str, *, ordinal: int = 0, limit: float = math.inf,
    check: Callable[[], None] = _go_on, stereo: bool = False, original: ChannelKey | None = None,
) -> None:
    """A 16 kHz WAV of one track, mono for speech and stereo for playback.

    ``check`` runs at each packet and may raise; more than ``limit`` bytes raise OSError.
    """
    import wave

    from faster_whisper import audio

    av: Any = getattr(audio, "av")
    with (av.open(path, mode="r", metadata_errors="ignore") as container,
          wave.open(target, "wb") as out):
        channels = 2 if stereo else 1
        out.setparams((channels, 2, 16000, 0, "NONE", ""))
        result = Decoding()
        written = 0
        first = (not stereo and ordinal < len(container.streams.audio)
                 and use_first_channel(path, check, ordinal, original=original))
        for sound in _sound(av, container, 16000, result, ordinal, check, stereo=stereo, keep_pair=first):
            written += channels * 2 * (sound if isinstance(sound, int) else sound.samples)
            if written > limit:
                raise OSError("Not enough free space for the selected audio track.")
            if not isinstance(sound, int):
                block = sound.to_ndarray()
                if first:
                    block = block.reshape(-1)[::len(sound.layout.channels)]
                out.writeframesraw(block.tobytes())
                continue
            for at in range(0, sound, _SAMPLES_PER_BLOCK):
                check()
                out.writeframesraw(bytes(channels * 2 * min(_SAMPLES_PER_BLOCK, sound - at)))
    if stereo:
        return  # A viewer copy must never change the speech decoder's records.
    if ordinal == 0:
        _decodings[os.path.abspath(path)] = result
    _decodings[os.path.abspath(target)] = Decoding(result.seconds)


#: A smaller step back is a new part only when the picture's clock starts again too: a key
#: picture this much before an earlier picture. Within a part only the others go back.
_PICTURE_RESTART = 1.0
#: The picture is stored less than this ahead of the sound of the same part.
_INTERLEAVE_MAX = 5.0


class _Picture:
    """The clock of the picture: it tells how long each part of a joined file is and when it begins."""

    def __init__(self) -> None:
        self.parts: list[list[float]] = []  # begin and end
        self._latest = 0.0  # begin of the latest picture in the part
        self._key = False
        self._jumps = False

    @property
    def last(self) -> int:
        """The number of the part that is read now."""
        return max(0, len(self.parts) - 1)

    def see(self, packet: Any) -> None:
        self._key = self._key or packet.is_keyframe
        if packet.pts is None:
            return
        key, self._key = self._key, False
        at = float(packet.pts * packet.time_base)
        end = at + float((packet.duration or 0) * packet.time_base)
        if not self.parts or (key and at < self._latest - _PICTURE_RESTART):
            self.parts.append([at, end])
            self._latest = at
            return
        part = self.parts[-1]
        self._jumps = self._jumps or at > part[1] + CLOCK_RESTART
        part[0], part[1] = min(part[0], at), max(part[1], end)
        self._latest = max(self._latest, at)

    def ahead_of(self, at: float) -> bool:
        """Whether the part that is read now is almost over at ``at``: the sound belongs to a later one."""
        return bool(self.parts) and self.parts[-1][1] - at > _INTERLEAVE_MAX

    def silence_before(self, at: float, sound_end: float, old: int, new: int) -> float:
        """Seconds without sound between ``sound_end`` in part ``old`` and ``at`` in part ``new``.
        The picture of part ``new`` may come later in the file."""
        if not self.parts:
            return 0.0
        silence = max(0.0, self.parts[old][1] - sound_end) if old < len(self.parts) else 0.0
        silence += sum(end - begin for begin, end in self.parts[old + 1:new])
        if new < len(self.parts):
            silence += max(0.0, at - self.parts[new][0])
        return silence if silence <= (GAP_MAX if self._jumps else SILENCE_MAX) else 0.0


def _packets(
    av: Any, container: Any, ordinal: int = 0, picture: _Picture | None = None,
    check: Callable[[], None] = _go_on,
) -> Iterator[Any]:
    """Audio packets, read on after a damaged place in the container."""
    errors = 0
    tracks = container.streams.audio
    if ordinal >= len(tracks):  # str(IndexError) of the plain look-up says nothing about the file
        raise IndexError(f"Audio track {ordinal} does not exist: this file has {len(tracks)} audio track(s), "
                         "numbered from 0.")
    streams = [tracks[ordinal]]
    if picture is not None:  # one clock, and not that of a cover
        streams += [s for s in container.streams.video if not int(getattr(s, "disposition", 0)) & _COVER][:1]
    while True:
        try:
            for packet in container.demux(*streams):
                check()
                errors = 0
                if picture is not None and packet.stream.type == "video":
                    picture.see(packet)
                else:
                    yield packet
            return
        except av.error.InvalidDataError:
            errors += 1
            if errors >= _READ_ERRORS_MAX:
                return


def _sound(
    av: Any, container: Any, rate: int, result: Decoding, ordinal: int = 0,
    check: Callable[[], None] = _go_on, *, keep_pair: _Choice = False, stereo: bool = False,
    probe: _StereoProbe | None = None,
) -> Iterator[Any]:
    """16-bit mono blocks on the media's timeline; an int is that many samples of silence.
    ``keep_pair``: retain both channels or restore only locally cancelled sections."""
    if keep_pair == "adaptive":
        probe = _StereoProbe(rate)
        probe.done = True  # No need to save a whole channel on this pass.
        probe.normal = True
        keep_pair = False
    resampler: Any = None
    pair: Any = None
    pair_fifo: Any = None
    fifo: Any = None
    shape: Any = None
    origin = None if container.start_time is None else container.start_time / av.time_base
    announced = (container.duration or 0) / av.time_base
    failure = None
    counted = container.format.name in _COUNTED_CLOCK
    good_bytes = good_seconds = 0.0
    good_end = None  # position in the file
    last_end = None  # of the frame before, on the file's own clock
    mpeg = container.format.name in _MPEG_STREAMS
    broken = tagged = False  # since the last good packet
    picture = _Picture()
    part = 0  # of the picture, for the frame before

    def convert(chunk: Any) -> Iterator[Any]:
        # Inspect the same decoded frames before downmix. Resampling
        # the mix ourselves would change ordinary mono PCM by rounding.
        mono = resampler.resample(chunk)
        if probe is not None and pair is not None:
            for block, mix in zip(pair.resample(None if chunk is None else pair_fifo.read()), mono):
                probe.add(block, mix)
        yield from mono

    def rest() -> Iterator[Any]:
        if fifo is not None and fifo.samples > 0:
            yield from convert(fifo.read())
        if resampler is not None:
            yield from convert(None)

    for packet in _packets(av, container, ordinal, picture, check):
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
            # Raw AAC packet times are synthesized. Count decoded samples across
            # rate switches, retaining the damaged-byte estimate above.
            if container.format.name == "aac":
                if shape is not None and shape[2] != frame.sample_rate:
                    result.own_clock = True
            elif frame.pts is not None and frame.time_base:
                at = float(frame.pts * frame.time_base)
                if origin is None:
                    origin = at - result.seconds
                gap = at - origin - result.seconds
                # FFmpeg leaves out the sound after a step back, until the old time is reached.
                if (gap < -1.0 or (last_end is not None and at - last_end < -GAP_MIN)
                        or (mpeg and (gap > CLOCK_RESTART or (last_end is None and gap > GAP_MIN)))):
                    result.own_clock = True
                first = last_end is None
                # On the clock of the part before.
                sound_end = origin + result.seconds
                last_end = at + frame.samples / frame.sample_rate
                begins = (gap < -CLOCK_RESTART or (gap < -_PICTURE_RESTART and picture.last > part)
                          or (first and picture.last > 0))
                if begins or gap > SILENCE_MAX or (gap > GAP_MAX and at - origin > announced + 1):
                    if gap > SILENCE_MAX:
                        logger.warning("A silence of %.0f hours in the audio is left out", gap / 3600)
                    silence = 0.0
                    if begins:
                        old, part = part, max(part + 1, picture.last + picture.ahead_of(at))
                        silence = picture.silence_before(at, sound_end, old, part)
                    origin += gap
                    result.own_clock = True
                    gap = silence
                    origin -= gap
                if gap > GAP_MIN:
                    yield from rest()
                    shape = None
                    yield round(gap * rate)
                    result.seconds += gap
            now = frame.format.name, frame.layout.name, frame.sample_rate
            if now != shape:  # first frame, or another kind of audio in a joined file
                if shape is not None:
                    yield from rest()
                shape = now
                layout = "stereo" if stereo or (keep_pair and len(frame.layout.channels) == 2) else "mono"
                resampler = av.audio.resampler.AudioResampler(format="s16", layout=layout, rate=rate)
                if probe is not None:
                    if len(frame.layout.channels) == 2:
                        pair = av.audio.resampler.AudioResampler(format="s16", layout="stereo", rate=rate)
                        pair_fifo = av.audio.fifo.AudioFifo()
                    else:
                        pair = None
                        probe.done = True
                        probe.saved.clear()
                fifo = av.audio.fifo.AudioFifo()
            frame.pts = None  # as upstream: the resampler must not judge the timestamps
            result.seconds += frame.samples / frame.sample_rate
            fifo.write(frame)
            if pair is not None:
                pair_fifo.write(frame)  # each resampler consumes its own frame
            if fifo.samples >= _SAMPLES_PER_BLOCK:
                yield from convert(fifo.read())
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
    key = _channel_key(input_file) if isinstance(input_file, str) else None
    first = _first_channel.get(key) if key else None
    with av.open(input_file, mode="r", metadata_errors="ignore") as container:
        probe = None
        if (first is None and isinstance(input_file, str) and len(container.streams.audio) > 0
                and container.streams.audio[0].codec_context.channels == 2):
            probe = _StereoProbe(sampling_rate)
        for sound in _sound(av, container, sampling_rate, result, keep_pair=first or False, probe=probe):
            if probe is not None and not probe.done and isinstance(sound, int):
                probe.saved.append(sound)
            if probe is not None and not isinstance(sound, int):
                # Keep the plane alive for repairs decided by a later block.
                blocks.append(np.frombuffer(sound.planes[0], dtype=np.int16, count=sound.samples))
            else:
                blocks.append(sound if isinstance(sound, int) else
                              sound.to_ndarray().reshape(-1)[::len(sound.layout.channels)])
        if probe is not None:
            if probe.first(key) is True:
                blocks = probe.saved
            del probe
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


def cancelling_pair(left: float, right: float, mixed: float, active: int,
                    lag1: float, lag2: float, nonzero: int) -> bool:
    """A near-silent mix of opposite copies, not simply a quiet centre over loud sides."""
    # The sum's energy minus the energy due to a gain difference
    # measures disagreement after matching gain. Allow one PCM step RMS,
    # or the noise of a real cable when nothing else is left in the mix.
    residual = 4 * mixed - (math.sqrt(left) - math.sqrt(right)) ** 2
    # Independent hiss has little correlation at either lag. A quiet voice
    # or tone normally retains structure even when its RMS matches the hiss.
    # Spaced pulses can have zero correlation at both lags. Unlike hiss
    # they leave most of the active frames exactly silent in the centre.
    hiss = (2 * nonzero >= active and mixed <= 128 ** 2 * active
            and max(abs(lag1), abs(lag2)) <= .35 * mixed)
    # One opposite-sign frame always fits a gain change, even for real stereo.
    # Even a small gain mismatch can exceed 64 counts on loud voices.
    # Allow a mix below 1/40 of either input RMS only for matched copies.
    gain = (mixed <= 64 ** 2 * active or min(left, right) > 1600 * mixed) and residual <= active
    slight = mixed <= 16 ** 2 * active and residual <= mixed
    return ((mixed == 0 or (active >= 16 and (hiss or gain or slight)))
            and _cancelled_mix(min(left, right), mixed))


def _reversed(pair: Any, window: int) -> tuple[Any, bool]:
    """Locate sustained inverse copies even when other parts have an audible mix."""
    import numpy as np

    # A quiet centre or DC offset alone is not evidence of a wiring change.
    starts = np.arange(0, len(pair), window)
    left, right = pair.astype(np.float64).T
    a, b, total = (np.add.reduceat(x * x, starts) for x in (left, right, left + right))
    residual = total - (np.sqrt(a) - np.sqrt(b)) ** 2
    lengths = np.minimum(window, len(pair) - starts)
    varying = np.maximum.reduceat(left, starts) > np.minimum.reduceat(left, starts)
    centre = left + right
    active = np.add.reduceat((left != 0) | (right != 0), starts)
    # Exclude cross-window products from both short correlations.
    def lag(n: int) -> Any:
        products = centre * np.roll(centre, n)
        products[np.arange(len(pair)) % window < n] = 0
        return np.abs(np.add.reduceat(products, starts))

    structured = np.maximum(lag(1), lag(2)) > .35 * total
    hiss = (~structured & (total <= 4 * 128 ** 2 * active)
            & (2 * np.add.reduceat(centre != 0, starts) >= active))
    candidate = varying & (active >= 16) & (np.minimum(a, b) > 25 * total)
    # A one-sample delay can resemble hiss. Keep the mix when shifting
    # either side makes the channels cancel more closely.
    if np.any(candidate & hiss):
        for x, y in ((left, right), (right, left)):
            shifted = (x + np.roll(y, 1)) ** 2
            shifted[starts] = 0
            hiss &= np.add.reduceat(shifted, starts) >= total - centre[starts] ** 2
    reverse = candidate & ((residual <= active) | hiss)
    normal = (structured | (np.minimum(a, b) == 0)) & (active >= 16) & (total >= .5 * np.maximum(a, b))
    return np.repeat(reverse, lengths), bool(np.count_nonzero(normal) >= 5)


class _StereoProbe:
    """Compare both channels and the mix in one pass, ignoring isolated clicks."""
    def __init__(self, rate: int):
        self.minimum = max(1, rate // 1000)
        self.window = max(16, rate // 50)
        self.adaptive = False
        self.normal = False
        self.pending: list[tuple[Any, Any, Any]] = []
        self.loud = self.active = self.nonzero = 0
        self.lag1 = self.lag2 = self.left = self.right = self.mixed = 0.0
        self.done = False
        self.saved: list[Any] = []

    def add(self, sound: Any, mono: Any = None) -> None:
        import numpy as np

        pair = sound.to_ndarray().reshape(-1, 2)
        if mono is not None or not (self.normal and self.adaptive):
            reversed_frames, normal = _reversed(pair, self.window)
            self.normal |= normal
            if reversed_frames.any():
                self.adaptive = True
                if mono is not None and mono.samples == len(pair):
                    pcm = np.frombuffer(mono.planes[0], dtype=np.int16, count=len(pair))
                    self.pending.append((pcm, reversed_frames, pair[reversed_frames, 0]))
            # Wait for evidence of ordinary speech too. Otherwise a pause
            # in a quiet centre would abruptly expose the loud sides.
            if self.normal:
                for pcm, mask, voice in self.pending:
                    pcm[mask] = voice
                self.pending.clear()
        if self.done:
            return
        centre = pair.mean(axis=1)
        # Allow peaks up to five times the permitted hiss RMS. Repeated
        # smaller peaks still count towards the energy and structure tests.
        faint = np.abs(centre) < 5 * 128
        self.loud += len(pair) - int(np.count_nonzero(faint))
        if self.loud >= self.minimum:
            self.done = True
            self.saved.clear()
            return
        self.active += int(np.count_nonzero(np.any(pair[faint], axis=1)))
        left, right = np.square(pair[faint], dtype=np.float64).sum(axis=0)
        self.left += left
        self.right += right
        centre[~faint] = 0
        self.nonzero += int(np.count_nonzero(centre))
        self.mixed += float(np.square(centre).sum())
        self.lag1 += float((centre[1:] * centre[:-1]).sum())
        self.lag2 += float((centre[2:] * centre[:-2]).sum())
        if mono is not None:
            self.saved.append(pair[:, 0].copy())

    def first(self, key: ChannelKey | None) -> _Choice:
        first = not self.done and cancelling_pair(self.left, self.right, self.mixed, self.active,
                                                  self.lag1, self.lag2, self.nonzero)
        choice: _Choice = "adaptive" if self.normal and self.adaptive else bool(first)
        if key and (self.done or self.active >= self.minimum):
            _first_channel[key] = choice
        return choice


def speech_blocks(av: Any, path: str, rate: int) -> Iterator[Any]:
    """Stream the speech decoder's mono PCM, including silence and reversed microphone wiring.

    Keep no recording-sized buffer in the separation worker.
    """
    first = use_first_channel(path, _go_on)  # at the decoder's rate, so both make the same choice
    yield from _blocks(av, path, rate, 0, _go_on, first)


def _blocks(av: Any, path: str, rate: int, ordinal: int, check: Callable[[], None], first: _Choice) -> Iterator[Any]:
    import numpy as np

    with av.open(path, mode="r", metadata_errors="ignore") as container:
        for sound in _sound(av, container, rate, Decoding(), ordinal, check, keep_pair=first):
            if isinstance(sound, int):
                for at in range(0, sound, _SAMPLES_PER_BLOCK):
                    yield np.zeros(min(_SAMPLES_PER_BLOCK, sound - at), dtype=np.int16)
            else:
                yield sound.to_ndarray().reshape(-1)[::len(sound.layout.channels)]


def known_channel(path: str, key: ChannelKey | None = None) -> bool | None:
    """None means stereo whose polarity has not yet been checked."""
    import av

    key = key or _channel_key(path)
    if key and key in _first_channel:
        choice = _first_channel[key]
        # A fixed FFmpeg pan cannot replay a change of wiring inside a cut.
        return None if choice == "adaptive" else choice
    with av.open(path, mode="r", metadata_errors="ignore") as container:
        return None if container.streams.audio[0].codec_context.channels == 2 else False


def use_first_channel(path: str, check: Callable[[], None], ordinal: int = 0,
                      rate: int = 16000, *, original: ChannelKey | None = None) -> _Choice:
    """Select the mix, first channel or local recovery for this exact cut."""
    import av

    key = original or _channel_key(path, ordinal)
    if key and key in _first_channel:
        return _first_channel[key]

    probe = _StereoProbe(rate)
    with av.open(path, mode="r", metadata_errors="ignore") as container:
        if container.streams.audio[ordinal].codec_context.channels != 2:
            return False
        for sound in _sound(av, container, rate, Decoding(), ordinal, check, keep_pair=True):
            if isinstance(sound, int):
                continue
            if len(sound.layout.channels) != 2:
                return False
            probe.add(sound)
            if probe.done and probe.adaptive and probe.normal:
                break
    return probe.first(key)


def _cancelled_mix(one: float, mixed: float) -> bool:
    return one > 100 * mixed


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


# collect_chunks runs eagerly, before the per-window language decisions.
_mixed_cuts: ContextVar[list[float] | None] = ContextVar(
    "wts_mixed_cuts", default=None,
)


@contextmanager
def mixed_cuts() -> Iterator[list[float]]:
    """Keep substantial speech runs separate only for this mixed-language call."""
    cuts: list[float] = []
    token = _mixed_cuts.set(cuts)
    try:
        yield cuts
    finally:
        _mixed_cuts.reset(token)


def _mixed_groups(chunks: list[dict], sampling_rate: int) -> list[tuple[int, int, int]]:
    """Return chunk ranges and their cumulative speech ends in samples."""
    # A gap still present after speech padding is a possible change of
    # language. Keep at least three seconds on each side for detection.
    groups: list[tuple[int, int, int]] = []
    first = total = since_cut = 0
    for i, chunk in enumerate(chunks):
        if (since_cut >= 3 * sampling_rate
                and chunk["start"] - chunks[i - 1]["end"] >= 0.4 * sampling_rate):
            groups.append((first, i, total))
            first, since_cut = i, 0
        length = chunk["end"] - chunk["start"]
        since_cut += length
        total += length
    if groups and since_cut < 3 * sampling_rate:
        first = groups.pop()[0]
    return [*groups, (first, len(chunks), total)] if groups else []


def _make_collect(original: Callable[..., Any]) -> Callable[..., Any]:
    def collect_chunks(audio: Any, chunks: list[dict], sampling_rate: int = 16000,
                       max_duration: float = float("inf"), *args: Any, **kwargs: Any) -> Any:
        cuts = _mixed_cuts.get()
        if cuts is not None and not args and not kwargs and len(chunks) > 1:
            groups = _mixed_groups(chunks, sampling_rate)
            if groups and math.isfinite(max_duration):
                # Batched decoding decides once per packed chunk. Keep the
                # offsets on the speech clock used to restore source times.
                signals, metadata = [], []
                offset = 0
                for left, right, end in groups:
                    batch, rows = original(audio, chunks[left:right], sampling_rate, max_duration)
                    signals.extend(batch)
                    for row in rows:
                        row["offset"] = (offset + round(row["offset"] * sampling_rate)) / sampling_rate
                    metadata.extend(rows)
                    offset = end
                if _batch_source_bounds.get():
                    metadata = _add_source_ends(chunks, metadata, sampling_rate)
                return signals, metadata
            # Sequential Whisper seeks in 10 ms frames. Round up inside
            # the padding so even a short next cue starts after the gap.
            cuts.extend(math.ceil(end * 100 / sampling_rate) / 100 for _, _, end in groups[:-1])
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

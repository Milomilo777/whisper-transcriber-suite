"""Silero VAD with a fresh model state per fixed window (long-file fix).

faster-whisper (checked on 1.2.1) runs Silero VAD over the whole file in a
single pass and carries the model's LSTM state (``h``, ``c``) from the first
frame to the last. On a long recording with stretches of loud music that
state can stay in "not speech" for minutes: later speech is never detected,
Whisper never sees it, and the output shows minutes of audio as one-word
segments with no warning. Measured on a 62-minute lecture: one pass found
512 s of speech; the same model with a fresh state every 30 s found 1,615 s.
A 3-minute span with 57 s of speech yielded 0 s once just 30 s of the
preceding music was fed in first.

This module wraps faster-whisper's cached VAD model so that, inside
:func:`windowed_vad`, the speech probabilities are computed window by window
with a fresh state. faster-whisper's own ``get_speech_timestamps`` then runs
its usual start/end logic over the joined probabilities, so a speech region
that crosses a window boundary is not cut there. Audio shorter than one
window gives exactly the single-pass result. Outside the context (and in
other threads) the model behaves exactly as upstream.

The setting is the ``vad_window_s`` config key; ``0`` restores the
single-pass behaviour. Windowing needs faster-whisper 1.1+ (one whole-file
model call); on 1.0 :func:`install` leaves faster-whisper alone.
"""
from __future__ import annotations

import contextvars
import inspect
import logging
import math
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from typing import Any, Callable, Generator, Iterable

logger = logging.getLogger(__name__)

DEFAULT_WINDOW_S = 30.0
SAMPLE_RATE = 16000

# Window length (seconds) for VAD calls made in the current thread/context.
# 0 = upstream single-pass behaviour.
_WINDOW_S: contextvars.ContextVar[float] = contextvars.ContextVar(
    "wts_vad_window_s", default=0.0
)

# Loudest sample of the last whole-file VAD call of this context; None = that call did not run.
_PEAK: contextvars.ContextVar[float | None] = contextvars.ContextVar("wts_vad_peak", default=None)

_MARKER = "_wts_windowed_vad"
_CUE_PAD_MS: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "wts_vad_cue_pad_ms", default=None,
)


def window_seconds(cfg: dict[str, Any]) -> float:
    """``vad_window_s`` from *cfg* as a non-negative float.

    A missing key means the default; ``true`` means the default and
    ``false`` one pass; a value that is not a number, or is negative, means 0
    (single pass) so a broken setting never crashes a run.
    """
    raw = cfg.get("vad_window_s", DEFAULT_WINDOW_S)
    if isinstance(raw, bool):
        return DEFAULT_WINDOW_S if raw else 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("vad_window_s=%r is not a number; using one pass", raw)
        return 0.0
    if not math.isfinite(value) or value < 0:
        return 0.0
    return value


def window_seconds_in_use() -> float:
    """The window of the enclosing :func:`windowed_vad`; 0 = one pass over the caller's array."""
    from faster_whisper import vad as fw_vad

    return _WINDOW_S.get() if getattr(fw_vad.get_vad_model, _MARKER, False) else 0.0


def _window_samples(seconds: float, frame: int) -> int:
    """Window length in samples, a whole number of *frame*-sample frames."""
    if not math.isfinite(seconds) or seconds <= 0 or frame <= 0:
        return 0
    frames = int(seconds * SAMPLE_RATE) // frame
    return frames * frame


class WindowedVadModel:
    """Stand-in for faster-whisper's ``SileroVADModel`` that windows its input.

    faster-whisper 1.1+ calls the model once with the whole padded file:
    ``model(audio)`` with a 1-D array (1.2) or a ``(1, N)`` array (1.1), and
    each call starts from a zero state. Calling it once per window is what
    gives each window a fresh state. Any other call (faster-whisper 1.0's
    per-chunk ``model(chunk, state, context, sr)``) and every other attribute
    go to the real model unchanged.
    """

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def __call__(self, audio: Any, *args: Any, **kwargs: Any) -> Any:
        import numpy as np

        num_samples = args[0] if args else kwargs.get("num_samples", 512)
        whole_file_call = (
            len(args) <= 2
            and all(isinstance(a, int) for a in args)
            and set(kwargs) <= {"num_samples", "context_size_samples"}
            and isinstance(num_samples, int)
        )
        ndim = getattr(audio, "ndim", 0)
        if not whole_file_call or not (
            ndim == 1 or (ndim == 2 and audio.shape[0] == 1)
        ):
            return self.inner(audio, *args, **kwargs)
        length = audio.shape[-1]
        if length:
            _PEAK.set(max(float(audio.max()), -float(audio.min())))
        window = _window_samples(_WINDOW_S.get(), num_samples)
        if window <= 0 or length <= window:
            return self.inner(audio, *args, **kwargs)
        # ``audio`` is a whole number of frames (faster-whisper pads it), and
        # so is ``window``, so every slice, the last one included, is too.
        # Copies: the model writes into its input (it zeroes the last frame's
        # context), which must not reach the caller's array.
        parts = [
            self.inner(audio[..., start:start + window].copy(), *args, **kwargs)
            for start in range(0, length, window)
        ]
        return np.concatenate(parts, axis=ndim - 1)


def _whole_file_model(model_cls: Any) -> bool:
    """True for the 1.1+ ``SileroVADModel.__call__(audio, num_samples, ...)``."""
    call = getattr(model_cls, "__call__", None)
    try:
        params = inspect.signature(call).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return "num_samples" in params and "context_size_samples" in params


def install() -> bool:
    """Route faster-whisper's VAD model lookup through :class:`WindowedVadModel`.

    Idempotent. Returns False (and leaves faster-whisper untouched) when its
    VAD module does not have the expected shape: faster-whisper 1.0 (a
    per-chunk model with explicit state), or a later release that reorganised
    the module. The run then uses faster-whisper's own VAD.
    """
    try:
        from faster_whisper import vad as fw_vad
    except Exception as e:  # noqa: BLE001 - optional engine, any import error
        logger.warning("windowed VAD unavailable (faster_whisper.vad: %s)", e)
        return False
    current = getattr(fw_vad, "get_vad_model", None)
    if current is None or not callable(current):
        logger.warning(
            "windowed VAD unavailable: faster_whisper.vad.get_vad_model missing"
        )
        return False
    if getattr(current, _MARKER, False):
        return True
    if not _whole_file_model(getattr(fw_vad, "SileroVADModel", None)):
        logger.info(
            "windowed VAD not used: this faster-whisper's VAD model is not the "
            "whole-file kind (1.1+)"
        )
        return False
    original: Callable[[], Any] = current

    def get_vad_model() -> WindowedVadModel:
        return WindowedVadModel(original())

    setattr(get_vad_model, _MARKER, True)
    setattr(get_vad_model, "__wrapped__", original)
    fw_vad.get_vad_model = get_vad_model
    return True


@contextmanager
def windowed_vad(seconds: float) -> Generator[None, None, None]:
    """Use a fresh VAD state every *seconds* for VAD calls in this context.

    faster-whisper runs the VAD inside ``transcribe()`` before it returns the
    lazy segment iterator, so wrapping that call is enough. ``seconds <= 0``
    keeps the single-pass behaviour.
    """
    if seconds > 0:
        install()
    _PEAK.set(None)
    token = _WINDOW_S.set(max(0.0, float(seconds)))
    try:
        yield
    finally:
        _WINDOW_S.reset(token)


def last_peak() -> float | None:
    """Loudest sample (0..1) the last :func:`windowed_vad` block saw, or None when no VAD ran in it."""
    return _PEAK.get()


def _with(record: Any, **values: Any) -> Any:
    """``record`` with new values: a new one where faster-whisper uses named tuples (1.0)."""
    replace = getattr(record, "_replace", None)
    if callable(replace):
        return replace(**values)
    for name, value in values.items():
        setattr(record, name, value)
    return record


def _clamp_cue_bounds(segments: Iterable[Any], chunks: list[dict[str, int]],
                     timestamps: Any, pad_ms: float, *, exact: bool = False) -> Iterable[Any]:
    boundaries = timestamps.chunk_end_sample
    rate = timestamps.sampling_rate

    def projected(seconds: float, index: int) -> float:
        if exact:
            return _source_time(timestamps, round(seconds * rate), index)
        return timestamps.get_original_time(seconds, index)

    # The VAD heard no speech in the padding, so a cue edge anywhere in it belongs to the other side.
    # Beyond it a first word can stand ("So ... he gave up"): such a cue does cross the silence.
    def sample(seconds: float) -> float:
        return round(seconds * rate) if exact else seconds * rate

    tolerance = pad_ms * rate / 1000
    restores_exact_ends = "is_end" in inspect.signature(timestamps.get_original_time).parameters
    for segment in segments:
        words = list(segment.words or ())
        for position, word in enumerate(words):
            # The engine puts a word that lies across the silence on the side of its middle. The alignment
            # counts a silence to the word after it, so one that ends in the next speech was said there.
            word_start = sample(word.start)
            index = bisect_right(boundaries, word_start)
            if index < len(chunks) - 1 and chunks[index + 1]["start"] > chunks[index]["end"]:
                boundary = boundaries[index]
                if (boundary - word_start <= 2 * tolerance
                        and boundary + tolerance < sample(word.end) < boundaries[index + 1]):
                    words[position] = _with(word, start=(boundary + 1) / rate)
                    segment = _with(segment, words=words)
        if not words:
            start, end = segment.start, segment.end
            start_sample = sample(start)
            start_index = bisect_right(boundaries, start_sample)
            raw_end_sample = sample(end)
            end_sample = raw_end_sample
            decode_end = getattr(segment, "_decode_window_end", None)
            index = bisect_right(boundaries, end_sample) - 1
            # Use the batched window's source bound when a raw cue end
            # overshoots the last VAD cut that window decoded.
            # A batch can contain several speech chunks. Its last cut
            # need not be the end of the chunk where this cue began.
            overshoots_decode_cut = False
            if decode_end is not None and index >= start_index:
                cut = round(decode_end * rate)
                last = bisect_left(chunks, cut, lo=start_index, key=lambda chunk: chunk["end"])
                if last <= index and chunks[last]["end"] == cut:
                    index = last
                    overshoots_decode_cut = True
            if (0 <= index < len(chunks) - 1
                    and (overshoots_decode_cut or end_sample - boundaries[index] <= tolerance)
                    and (not restores_exact_ends or int(end_sample) != boundaries[index])
                    and (overshoots_decode_cut or chunks[index + 1]["start"] > chunks[index]["end"])):
                # An end within the next chunk's leading padding belongs to
                # the preceding clip. Leave exact ends alone on wheels that
                # already restore them to the preceding chunk.
                preceding_end = (boundaries[index] - (0 if exact and overshoots_decode_cut else 1)) / rate
                if (start_sample < boundaries[index] - 1 and projected(start, start_index)
                        < projected(preceding_end, index)):
                    end = preceding_end
                    end_sample = sample(end)

            index = start_index
            if index < len(chunks) - 1:
                boundary = boundaries[index]
                if (boundary - start_sample <= tolerance
                        and (end_sample - boundary) * 1000 / rate > pad_ms
                        and chunks[index + 1]["start"] > chunks[index]["end"]
                        and (decode_end is None or (chunks[index + 1]["start"] + 1) / rate < decode_end)):
                    # A start in the trailing pad belongs to the next chunk
                    # when the cue goes on in the speech after the silence.
                    following_start = (boundary + 1) / rate
                    if (boundary + 1 < end_sample and projected(following_start, index + 1)
                            < projected(end, index + 1)):
                        start = following_start

            if (start, end) != (segment.start, segment.end):
                segment = _with(segment, start=start, end=end)
        yield segment


def _source_time(timestamps: Any, sample: int, index: int) -> float:
    rate = timestamps.sampling_rate
    skipped = timestamps.total_silence_before
    offset = round(skipped[min(index, len(skipped) - 1)] * rate)
    return round((sample + offset) / rate, timestamps.time_precision)


# Adapted from faster-whisper (https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/faster_whisper/transcribe.py)
# Keep both word edges on the island containing the midpoint.
def _restore_samples(segments: Iterable[Any], timestamps: Any) -> Iterable[Any]:
    ends = timestamps.chunk_end_sample
    rate = timestamps.sampling_rate
    for segment in segments:
        if segment.words:
            words = []
            for word in segment.words:
                a, b = round(word.start * rate), round(word.end * rate)
                index = bisect_right(ends, (a + b) // 2)
                words.append(_with(word, start=_source_time(timestamps, a, index), end=_source_time(timestamps, b, index)))
            yield _with(segment, words=words, start=words[0].start, end=words[-1].end)
        else:
            a, b = round(segment.start * rate), round(segment.end * rate)
            first = bisect_right(ends, a)
            last = first if a == b else bisect_left(ends, b)
            yield _with(segment, start=_source_time(timestamps, a, first), end=_source_time(timestamps, b, last))


def _install_cue_bound_guard() -> None:
    try:
        import faster_whisper.transcribe as fw
    except ImportError:
        return
    original = getattr(fw, "restore_speech_timestamps", None)
    map_type = getattr(fw, "SpeechTimestampsMap", None)
    if (not callable(original) or not callable(map_type)
            or getattr(original, "_wts_vad_cue_bound_guard", False)):
        return

    import faster_whisper

    try:
        signature = inspect.signature(original)
        signature.bind([], [], 16000)
        if tuple(signature.parameters) != ("segments", "speech_chunks", "sampling_rate"):
            return
        version = getattr(faster_whisper, "__version__", "")
        exact = version == "1.2.1"
        if not exact and not (version.startswith(("1.0.", "1.1.")) or version == "1.2.0"):
            return
        constructor = inspect.signature(map_type)
        constructor.bind([], 16000)
        if exact:
            lookup = inspect.signature(getattr(map_type, "get_original_time"))
            lookup.bind(None, 0.)
            if (tuple(constructor.parameters) != ("chunks", "sampling_rate", "time_precision")
                    or tuple(lookup.parameters) != ("self", "time", "chunk_index", "is_end")):
                return
    except (AttributeError, TypeError, ValueError):
        return

    def restore(segments, speech_chunks, sampling_rate):
        # Capture the scope when transcribe() builds the lazy iterator.
        pad_ms = _CUE_PAD_MS.get()
        if pad_ms is not None and (pad_ms or exact) and len(speech_chunks) > 1:
            timestamps = map_type(speech_chunks, sampling_rate)
            segments = _clamp_cue_bounds(segments, speech_chunks, timestamps, pad_ms, exact=exact)
            if exact:
                return _restore_samples(segments, timestamps)
        return original(segments, speech_chunks, sampling_rate)

    setattr(restore, "_wts_vad_cue_bound_guard", True)
    fw.restore_speech_timestamps = restore


@contextmanager
def clamp_vad_cue_bounds(padding_ms: object) -> Generator[None, None, None]:
    """Keep cue edges close to speech across a removed silence."""
    pad_ms = padding_ms if isinstance(padding_ms, (int, float)) and padding_ms > 0 else 0.0
    _install_cue_bound_guard()
    token = _CUE_PAD_MS.set(pad_ms)
    try:
        yield
    finally:
        _CUE_PAD_MS.reset(token)

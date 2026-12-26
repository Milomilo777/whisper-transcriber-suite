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
from bisect import bisect_right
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
                     timestamps: Any, pad_ms: float) -> Iterable[Any]:
    boundaries = timestamps.chunk_end_sample
    rate = timestamps.sampling_rate
    # The VAD heard no speech in the padding, so a cue edge anywhere in it belongs to the other side.
    # Beyond it a first word can stand ("So ... he gave up"): such a cue does cross the silence.
    tolerance = pad_ms * rate / 1000
    restores_exact_ends = "is_end" in inspect.signature(timestamps.get_original_time).parameters
    for segment in segments:
        words = list(segment.words or ())
        for position, word in enumerate(words):
            # The engine puts a word that lies across the silence on the side of its middle. The alignment
            # counts a silence to the word after it, so one that ends in the next speech was said there.
            index = bisect_right(boundaries, word.start * rate)
            if index < len(chunks) - 1 and chunks[index + 1]["start"] > chunks[index]["end"]:
                boundary = boundaries[index]
                if (boundary - word.start * rate <= 2 * tolerance
                        and boundary + tolerance < word.end * rate < boundaries[index + 1]):
                    words[position] = _with(word, start=(boundary + 1) / rate)
                    segment = _with(segment, words=words)
        if not words:
            start, end = segment.start, segment.end
            start_sample = start * rate
            start_index = bisect_right(boundaries, start_sample)
            raw_end_sample = end * rate
            end_sample = raw_end_sample
            decode_end = getattr(segment, "_decode_window_end", None)
            index = bisect_right(boundaries, end_sample) - 1
            # Use the batched window's source bound when a raw cue end
            # overshoots the last VAD cut that window decoded.
            overshoots_decode_cut = (
                decode_end is not None and start_index < len(chunks) - 1
                and round(decode_end * rate) == chunks[start_index]["end"]
                and end_sample >= boundaries[start_index]
            )
            if overshoots_decode_cut:
                index = start_index
            if (0 <= index < len(chunks) - 1
                    and (overshoots_decode_cut or end_sample - boundaries[index] <= tolerance)
                    and (not restores_exact_ends or int(end_sample) != boundaries[index])
                    and chunks[index + 1]["start"] > chunks[index]["end"]):
                # An end within the next chunk's leading padding belongs to
                # the preceding clip. Leave exact ends alone on wheels that
                # already restore them to the preceding chunk.
                preceding_end = (boundaries[index] - 1) / rate
                if (start < preceding_end and timestamps.get_original_time(start)
                        < timestamps.get_original_time(preceding_end, index)):
                    end = preceding_end
                    end_sample = end * rate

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
                    if (following_start < end and timestamps.get_original_time(following_start, index + 1)
                            < timestamps.get_original_time(end, index + 1)):
                        start = following_start

            if (start, end) != (segment.start, segment.end):
                segment = _with(segment, start=start, end=end)
        yield segment


def _remember_pauses(segments: Iterable[Any], chunks: list[dict[str, int]], rate: int) -> Iterable[Any]:
    """Keep gaps on the decoder object until loop and endpoint checks have passed."""
    from .segment_ops import LONG_PAUSE_S

    pauses = [(a["end"] / rate, b["start"] / rate) for a, b in zip(chunks, chunks[1:])
              if b["start"] - a["end"] >= LONG_PAUSE_S * rate]
    if not pauses:
        yield from segments
        return
    starts = [a for a, b in pauses]
    # Only hold a cue that might split. A decoder can start its next cue
    # inside the previous one, even before the far end of the silence.
    source = iter(segments)
    seg = next(source, None)
    while seg is not None:
        window_end = getattr(seg, "_decode_window_end", None)
        # An overrun can shrink to a micro-cue when the following start
        # trims it. Only split within the decoder's actual window.
        if (not seg.words and hasattr(seg, "__dict__") and seg.end - seg.start > LONG_PAUSE_S
                and (window_end is None or seg.end <= window_end)):
            end = seg.end
            inside = pauses[bisect_right(starts, seg.start):bisect_right(starts, end)]
            if inside:
                try:
                    following = next(source, None)
                except (Exception, KeyboardInterrupt, SystemExit):
                    # Publish the already decoded text before propagating a
                    # later decoder failure to the checkpoint writer.
                    yield seg
                    raise
                if following is None or following.start >= end:
                    seg._vad_pauses = [(a, b) for a, b in inside if b < end]
                yield seg
                seg = following
                continue
        yield seg
        seg = next(source, None)


def divide_at_pauses(segment: Any, cue: dict, offset: float = 0.) -> list[dict]:
    """Estimate *text* boundaries by speech duration, using only known gaps for times."""
    pauses = getattr(segment, "_vad_pauses", None)
    if not pauses or cue.get("words"):
        return [cue]
    from .segment_ops import SegmentOpError, _is_cjk, split_viewer_cue
    from .subtitle_split import _cuts

    start, end = cue["start"], cue["end"]
    gaps = [(a + offset, b + offset) for a, b in pauses if start < a + offset < b + offset < end]
    if not gaps:
        return [cue]
    # The final loop guard removes repeated micro-cues up to 300 ms.
    # A piece we guessed is never evidence of a decoder echo.
    if any(round(right - left, 6) <= .3 for left, right in
           zip([start, *(b for _, b in gaps)], [*(a for a, _ in gaps), end])):
        return [cue]
    remaining = end - start - sum(b - a for a, b in gaps)
    pieces = []
    rest = cue
    for index, (a, b) in enumerate(gaps):
        text = rest["text"]
        # Only a single ordinary space can be restored on rejoining. Punctuation
        # inside a URL or a word is not evidence for a word boundary.
        cuts = sorted(i for group in _cuts(text, None) for i in group
                      if (text[i - 1] == " " and i > 1 and not text[i - 2].isspace()
                          or _is_cjk(text[i - 1]) and _is_cjk(text[i])))
        needed = len(gaps) - index
        if len(cuts) < needed or remaining <= 0:
            return [cue]
        target = len(text) * (a - rest["start"]) / remaining
        cut = min(cuts[:len(cuts) - needed + 1], key=lambda i: abs(i - target))
        if not any(c.isalnum() for c in text[:cut]) or not any(c.isalnum() for c in text[cut:]):
            return [cue]
        try:
            left, rest = split_viewer_cue(rest, cut)
        except SegmentOpError:
            return [cue]
        if text[cut - 1] == " ":
            rest["space_before"] = True
        left["end"], rest["start"] = a, b
        remaining -= a - left["start"]
        pieces.append(left)
    return [*pieces, rest]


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

    def restore(segments, speech_chunks, sampling_rate):
        # Capture the scope when transcribe() builds the lazy iterator.
        pad_ms = _CUE_PAD_MS.get()
        if pad_ms and len(speech_chunks) > 1:
            timestamps = map_type(speech_chunks, sampling_rate)
            segments = _clamp_cue_bounds(segments, speech_chunks, timestamps, pad_ms)
        restored = original(segments, speech_chunks, sampling_rate)
        if pad_ms is not None and len(speech_chunks) > 1 and isinstance(restored, Iterable):
            return _remember_pauses(restored, speech_chunks, sampling_rate)
        return restored

    setattr(restore, "_wts_vad_cue_bound_guard", True)
    fw.restore_speech_timestamps = restore


@contextmanager
def clamp_vad_cue_bounds(padding_ms: object) -> Generator[None, None, None]:
    """Keep cue edges close to speech across a removed silence."""
    pad_ms = padding_ms if isinstance(padding_ms, (int, float)) and padding_ms >= 0 else None
    if pad_ms is not None:
        _install_cue_bound_guard()
    token = _CUE_PAD_MS.set(pad_ms)
    try:
        yield
    finally:
        _CUE_PAD_MS.reset(token)

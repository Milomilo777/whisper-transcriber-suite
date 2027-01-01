"""``faster_whisper`` backend — wraps the legacy module-level state.

This backend is a thin adapter around the loose globals
``MODEL``/``PIPELINE`` that ``core.transcriber`` used before backends
existed. Keeping the state in one place means the worker process loads
the model exactly once, and the existing smoke tests
(``tests/smoke/test_exe_real_e2e.py``) keep passing without changes.
"""
from __future__ import annotations

import copy
import dataclasses
import gc
import json
import logging
import math
import os
import re
import string
import struct
import threading
import time
from collections import deque
from contextlib import nullcontext
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from ..hardware import DeviceSelection

from faster_whisper import WhisperModel as _WhisperModel

try:  # 1.0.3+ ships this; older wheels do not
    from faster_whisper import BatchedInferencePipeline as _BatchedInferencePipeline  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    _BatchedInferencePipeline = None  # type: ignore[assignment]

from .. import gpu_temperature, loop_guard, speech_collect, vad_window
from ..config import load_config
from ..model_manager import DownloadCancelled, ensure_model
from ..paths import audio_input_guard
from .base import Backend, LanguageInfo

logger = logging.getLogger(__name__)

# Chunk metadata uses the same speech-only timeline as batched alignment;
# upstream restores VAD gaps afterwards. Keep the exact duration local to this
# forward call without mutating the shared model or upstream rounded frames.
_batch_alignment: ContextVar[Any] = ContextVar("batch_alignment", default=None)
_batch_window_ends: ContextVar[deque[tuple[float | None, float | None]] | None] = ContextVar(
    "batch_window_ends", default=None,
)


# Whisper writes at most 224 tokens per window and loses the rest of the speech in it. Scripts with
# few whole words in its vocabulary fill 30 s of steady speech long before its end. Seconds per
# window = 224 / the tokens per second that 90 % of the FLEURS recordings of the language stay under;
# kn and mr are shorter, as measured with the models suggested for them.
_WINDOW_SECONDS = {
    "ka": 5, "gu": 5, "my": 5, "lo": 5, "bo": 5, "si": 6, "ml": 7, "pa": 7, "as": 7, "te": 8, "km": 8,
    "kn": 7, "mr": 7, "bn": 9, "am": 10, "ta": 10, "hy": 12, "hi": 14, "ne": 14, "sa": 14, "th": 16,
    "mn": 20, "sd": 20, "ur": 22, "ps": 22, "el": 22, "he": 24, "yi": 22,
}


def window_seconds(language: str | None) -> int | None:
    """The window that holds the text of steady speech in ``language``; None = Whisper's own 30 s."""
    return _WINDOW_SECONDS.get(language or "")


def _window_options(window: int | None) -> dict[str, Any]:
    """The previous text as a prompt makes a short window skip speech, so it stays off there."""
    if window is None:
        return {"chunk_length": None}
    return {"chunk_length": window, "condition_on_previous_text": False}


def _transcribe_in_windows(run: Callable[..., Any], audio: Any, options: dict[str, Any], model: Any) -> Any:
    """Run ``transcribe`` with the window of the language, given or detected."""
    def transcribe(source: Any, **kwargs: Any) -> Any:
        import numpy as np

        rate = getattr(getattr(model, "feature_extractor", None), "sampling_rate", None)
        if rate and not isinstance(source, np.ndarray):
            # Use the installed decoder (including stereo cancellation recovery).
            # Read afresh on a language retry: VAD can compact this buffer in place.
            from faster_whisper.transcribe import decode_audio
            source = decode_audio(source, sampling_rate=rate)
        if isinstance(source, np.ndarray) and source.size and not source.any():
            return iter(()), SimpleNamespace(language=kwargs.get("language") or "",
                                              language_probability=0., duration=source.size / (rate or 16000),
                                              duration_after_vad=0., all_language_probs=None, digital_silence=True)
        return run(source, **kwargs)

    if (options.get("chunk_length") is not None or options.get("task") == "translate"
            or options.get("multilingual")):
        return transcribe(audio, **options)
    if options.get("language"):
        return transcribe(audio, **{**options, **_window_options(window_seconds(options["language"]))})
    segments, info = transcribe(audio, **options)
    window = window_seconds(info.language)
    if window is None:
        return segments, info
    # Nothing is decoded yet: the segments are lazy.
    if hasattr(segments, "close"):
        segments.close()
    segments, forced = transcribe(audio, **{**options, "language": info.language, **_window_options(window)})
    return segments, dataclasses.replace(
        forced, language_probability=info.language_probability, all_language_probs=info.all_language_probs)


if _BatchedInferencePipeline is not None:
    class BatchedInferencePipeline(_BatchedInferencePipeline):
        """Pass exact chunk bounds to fallback without altering valid alignment."""

        def transcribe(self, audio, **kwargs):
            with speech_collect.batch_source_bounds():
                return _transcribe_in_windows(super().transcribe, audio, kwargs, getattr(self, "model", None))

        def forward(self, features, tokenizer, chunks_metadata, options):
            token = _batch_alignment.set((self.model, chunks_metadata))
            try:
                groups = super().forward(features, tokenizer, chunks_metadata, options)
            finally:
                _batch_alignment.reset(token)
            bounds = _batch_window_ends.get()
            if bounds is not None:
                for group, chunk in zip(groups, chunks_metadata):
                    # The source sample bounds survive VAD timestamp remapping.
                    end = chunk.get("_wts_source_end")
                    pieces = chunk.get("segments")
                    if end is None and pieces:
                        # Explicit clips bypass collect_chunks.
                        end = pieces[-1]["end"] / self.model.feature_extractor.sampling_rate
                    start = (chunk.get("_wts_source_start") if len(group) == 1
                             and getattr(options, "without_timestamps", False) else None)
                    bounds.extend([(start, end)] * len(group))
            return groups

        def _batched_segments_generator(
            self, features, tokenizer, chunks_metadata, batch_size, options, log_progress,
        ):
            # Associate bounds in yield order because nearby chunks can share a
            # rounded seek. Scope the queue to each next() for interleaved decodes.
            bounds: deque[tuple[float | None, float | None]] = deque()
            segments = super()._batched_segments_generator(
                features, tokenizer, chunks_metadata, batch_size, options, log_progress,
            )
            try:
                while True:
                    token = _batch_window_ends.set(bounds)
                    try:
                        segment = next(segments)
                    except StopIteration:
                        return
                    finally:
                        _batch_window_ends.reset(token)
                    start, end = bounds.popleft() if bounds else (None, None)
                    if end is not None and hasattr(segment, "__dict__"):
                        setattr(segment, "_decode_window_end", end)
                        if start is not None:
                            setattr(segment, "_decode_window_start", start)
                    yield segment
            finally:
                segments.close()
else:  # pragma: no cover - compatibility with older faster-whisper wheels
    BatchedInferencePipeline = None  # type: ignore[assignment]


def _chunk_window(chunk):
    start, duration = chunk.get("offset"), chunk.get("duration")
    if any(isinstance(value, bool) for value in (start, duration)):
        return None
    try:
        start, duration = float(start), float(duration)
    except (TypeError, ValueError, OverflowError):
        return None
    end = start + duration
    if (not all(math.isfinite(value) for value in (start, duration, end))
            or start < 0 or duration <= 0 or end <= start):
        return None
    return start, end


def unaligned_window(seg: Any) -> tuple[float, float] | None:
    """The clock before private alignment, at the VAD map's precision."""
    start = getattr(seg, "_decode_window_start", None)
    end = getattr(seg, "_decode_window_end", None)
    if start is not None and end is not None and round(start, 2) < round(end, 2):
        return round(start, 2), round(end, 2)
    return None


def segment_decode_end(seg: Any, cue_end: float, offset: float = 0.0) -> float:
    """Bound accepted progress by the audio window that could produce the cue."""
    window_end = getattr(seg, "_decode_window_end", None)
    return min(cue_end, window_end + offset) if window_end is not None else cue_end


def _alignment_window(original, frames, frames_per_second):
    """Return the encoded frame window when its group metadata is usable."""
    # Adapted from faster-whisper (https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/faster_whisper/transcribe.py) - use the decode-window seek and frame count.
    if not original:
        return None
    seek = original[0][0].get("seek")
    if any(segment.get("seek") != seek for segment, _, _ in original):
        return None
    if any(isinstance(value, bool) for value in (seek, frames, frames_per_second)):
        return None
    try:
        seek, frames, rate = float(seek), float(frames), float(frames_per_second)
    except (TypeError, ValueError, OverflowError):
        return None
    if (not all(math.isfinite(value) for value in (seek, frames, rate))
            or seek < 0 or frames <= 0 or rate <= 0):
        return None
    start, end = seek / rate, (seek + frames) / rate
    return (start, end) if math.isfinite(end) and end > start else None


def _join_english_words(words):
    """Keep upstream punctuation attachments and combine only intra-word cuts."""
    text = "".join(w["word"] for w in words)
    english = re.compile(r"[A-Za-z]+(?:['’‐‑-][A-Za-z]+)*")
    cuts = {i for match in english.finditer(text)
            for i in range(match.start() + 1, match.end())}
    joined = []
    offset = 0
    previous_bridge = False
    for word in words:
        end = offset + len(word["word"])
        # A single clock spanning two words cannot be split reliably.
        bridge = len(english.findall(word["word"])) > 1
        if offset in cuts and not (previous_bridge or bridge):
            first = joined[-1]
            first["word"] += word["word"]
            first["end"] = word["end"]
            first["probability"] = min(first["probability"], word["probability"])
        else:
            joined.append(word.copy())
        previous_bridge = bridge
        offset = end
    return joined


# Adapted from faster-whisper (https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/faster_whisper/tokenizer.py) — preserve space and punctuation rules.
def _alignment_tokenizer(tokenizer: Any) -> Any:
    """Change only alignment boundaries. Leave translation joining to the word-time pass."""
    if (not callable(getattr(tokenizer, "split_to_word_tokens", None))
            or not callable(getattr(tokenizer, "decode_with_timestamps", None)) or not hasattr(tokenizer, "eot")):
        return tokenizer
    decode: Callable[[list[int]], str] = tokenizer.decode_with_timestamps
    language = getattr(tokenizer, "language_code", None)
    indic = (language in {"hi", "mr", "ne", "bn", "as", "sa"}
             and getattr(tokenizer, "task", None) != getattr(tokenizer, "translate", -1))
    spaced = language not in {"zh", "ja", "th", "lo", "my", "yue"}

    def boundaries(tokens):
        native = tokenizer.split_to_word_tokens(tokens)
        full = decode(tokens)
        danda = indic and ("।" in full or "॥" in full)
        if not danda and "\ufffd" not in full:
            return native

        words: list[str] = []
        groups: list[list[int]] = []
        start = 0
        for end, token in enumerate(tokens, 1):
            part = tokens[start:end]
            text = decode(part)
            # A replacement can be a real character, corrupt bytes or a
            # partial sequence. A continuation changes the joint decode.
            if ("\ufffd" in text and len(part) <= 4 and end < len(tokens) and tokens[end] < tokenizer.eot
                    and decode(tokens[start:end + 1]) != text + decode([tokens[end]])):
                continue
            if (not spaced or not words or token >= tokenizer.eot or text.startswith(" ")
                    or text.strip() in string.punctuation
                    or (danda and words[-1].endswith(("।", "॥")) and text[:1].isalnum())):
                words.append(text)
                groups.append(part)
            else:
                words[-1] += text
                groups[-1].extend(part)
            start = end
        if "".join(words) == full and [i for group in groups for i in group] == tokens:
            return words, groups
        if "".join(native[0]) == full and [i for group in native[1] for i in group] == tokens:
            return native
        # A chain of packed tokens can exceed four tokens of lookahead
        # and make upstream drop the suffix. Keep the run intact before EOT.
        if tokens and tokens[-1] == tokenizer.eot and all(i < tokenizer.eot for i in tokens[:-1]):
            parts = [tokens[:-1], tokens[-1:]]
            whole = [decode(part) for part in parts]
            if "".join(whole) == full:
                return whole, parts
        raise IndexError("Incomplete alignment tokens")

    view = copy.copy(tokenizer)
    view.split_to_word_tokens = boundaries
    return view


def _alignment_heads_fit(folder: Any) -> bool:
    """Whether every alignment head of a CTranslate2 model names a decoder layer the model has.

    CTranslate2 does not check: align() writes a head of a missing layer outside its table and the
    process dies. Kotoba-Whisper v2.0 has 2 decoder layers and the head list of Large v3 (7 to 25).
    """
    try:
        heads = json.loads((Path(folder) / "config.json").read_text(encoding="utf-8")).get("alignment_heads")
        if heads is None:
            return True  # CTranslate2 itself reports a missing list
        layers = 0
        with open(Path(folder) / "model.bin", "rb") as f:
            def number(form: str) -> int:
                return struct.unpack(form, f.read(struct.calcsize(form)))[0]

            number("<I")                 # file version
            f.read(number("<H"))         # name of the model type
            number("<I")                 # its revision
            for _ in range(number("<I")):
                name = f.read(number("<H")).rstrip(b"\0").decode()
                f.seek(4 * number("<B") + 1, os.SEEK_CUR)  # shape, data type
                f.seek(number("<I"), os.SEEK_CUR)
                found = re.match(r"decoder/layer_(\d+)/", name)
                if found:
                    layers = max(layers, int(found[1]) + 1)
        return not layers or (bool(heads) and all(0 <= layer < layers for layer, _head in heads))
    except (OSError, ValueError, TypeError, AttributeError, struct.error):
        logger.debug("Could not compare the alignment heads with the decoder layers", exc_info=True)
        return True


class WhisperModel(_WhisperModel):
    """Keep decoded text when optional alignment cannot provide usable bounds.

    The sequential and batched upstream paths both call this seam before
    publishing segments. Tokens remain authoritative; word times are optional.
    """

    _heads_fit = True

    def __init__(self, model_size_or_path, *args, **kwargs):
        super().__init__(model_size_or_path, *args, **kwargs)
        self._heads_fit = _alignment_heads_fit(model_size_or_path)
        if not self._heads_fit:
            logger.warning("This model lists alignment heads it does not have: no word times with it.")

    def find_alignment(self, tokenizer, text_tokens, encoder_output, num_frames, median_filter_width=7):
        if not self._heads_fit:
            return []  # as an empty alignment: add_word_timestamps keeps the text and the window times
        return super().find_alignment(tokenizer, text_tokens, encoder_output, num_frames, median_filter_width)

    def get_prompt(self, tokenizer, previous_tokens, without_timestamps=False, prefix=None, hotwords=None):
        # Upstream caps these independently. Reserve the generation half of
        # the context even when a later window supplies a full history.
        budget = self.max_length // 2 - 1
        names = len(tokenizer.encode(" " + hotwords.strip())) if hotwords and not prefix else 0
        capture = getattr(self, "_hint_capture", None)
        if capture is not None:
            capture.observe(hotwords if 0 < names <= budget and not prefix else None)
        room = max(0, budget - names)
        warn = getattr(self, "_hint_log", logger.warning)
        if names > budget:
            warn(f"Hotwords: {names} → {budget} tokens")
        if len(previous_tokens) > room:
            if hotwords or hasattr(self, "_hint_log"):
                warn(f"Initial prompt / previous text: {len(previous_tokens)} → {room} tokens")
            previous_tokens = previous_tokens[-room:] if room else []
        return super().get_prompt(tokenizer, previous_tokens, without_timestamps, prefix, hotwords)

    def transcribe(self, audio, **kwargs):
        def decode(audio: Any, **options: Any) -> Any:
            view = self
            if options.get("chunk_length") is not None:
                # Upstream leaves the window in the extractor, which other jobs of this model use.
                view = copy.copy(self)
                view.feature_extractor = copy.copy(self.feature_extractor)
            return _WhisperModel.transcribe(view, audio, **options)

        return _transcribe_in_windows(decode, audio, kwargs, self)

    # Adapted from faster-whisper (https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/faster_whisper/transcribe.py) — guard the alignment mutation seam.
    def add_word_timestamps(
        self, segments, tokenizer, encoder_output, num_frames,
        prepend_punctuations, append_punctuations, last_speech_timestamp,
    ):
        raw = [[(segment, segment["start"], segment["end"])
                for segment in group] for group in segments]
        failed = False
        try:
            result = super().add_word_timestamps(
                segments, _alignment_tokenizer(tokenizer), encoder_output, num_frames,
                prepend_punctuations, append_punctuations, last_speech_timestamp,
            )
        except IndexError:
            # Empty/truncated alignment output can fail in find_alignment or
            # its consumer. Restore the whole call, including earlier groups.
            logger.warning("Word alignment index error; retaining decoded text with raw segment bounds.",
                           exc_info=True)
            failed = True
            result = last_speech_timestamp
        frame_counts = num_frames if isinstance(num_frames, (list, tuple)) else [num_frames] * len(raw)
        batch = _batch_alignment.get()
        task = getattr(tokenizer, "task", None)
        translate = (task is not None and task == getattr(tokenizer, "translate", None)
                     and getattr(tokenizer, "language_code", None) in ("zh", "ja", "th", "lo", "my", "yue"))
        for index, (group, original) in enumerate(zip(segments, raw)):
            unusable = failed or any(s["end"] <= s["start"] for s, _, _ in original)
            # Sequential get_end prefers earlier aligned words to a later
            # raw segment. Only text the caller will emit can require recovery.
            text_tail = (next((i for i in range(len(group) - 1, -1, -1)
                               if tokenizer.decode(group[i]["tokens"]).strip()), -1)
                         if (not unusable and batch is None
                             and any(segment.get("words") for segment in group)
                             and any(not segment.get("words") for segment in group)) else -1)
            unaligned_tail = (text_tail >= 0 and not group[text_tail].get("words")
                              and any(segment.get("words") for segment in group[:text_tail]))
            if not (unusable or unaligned_tail):
                if translate:
                    for segment in group:
                        if segment.get("words"):
                            segment["words"] = _join_english_words(segment["words"])
                continue
            # Restore the whole decode group. Upstream get_end searches words
            # across the group before falling back to the last segment end;
            # keeping earlier aligned words would seek back into emitted audio.
            logger.warning("Word alignment unusable; retaining the decode group with fallback bounds.")
            if unaligned_tail and text_tail + 1 < len(original):
                # Fold non-emitting suffix tokens into the last spoken segment
                # without advancing seek through their unused raw interval.
                tail = original[text_tail][0]
                tail["tokens"] = (list(tail["tokens"])
                                  + [token for segment, _, _ in original[text_tail + 1:]
                                     for token in segment["tokens"]])
                original = original[:text_tail + 1]
            window = (_alignment_window(original, frame_counts[index],
                                        getattr(self, "frames_per_second", None))
                      if len(frame_counts) == len(raw) else None)
            if batch is not None and batch[0] is self and len(batch[1]) == len(raw):
                # Batched frame counts ceil(duration) to whole seconds. Only
                # exact metadata can bound a short chunk or sub-frame offset.
                window = _chunk_window(batch[1][index])
            restored = []
            pending = []
            for segment, start, end in original:
                if end < start:
                    raise RuntimeError("Cannot preserve decoded text: invalid raw segment bounds")
                if window is not None:
                    if start >= window[1]:
                        pending.extend(segment["tokens"])
                        continue
                    end = min(end, window[1])
                segment.update(start=start, end=end, words=[])
                if end == start:
                    pending.extend(segment["tokens"])
                    continue
                segment["tokens"] = pending + segment["tokens"]
                pending = []
                if restored and start < restored[-1]["end"]:
                    restored[-1]["tokens"].extend(segment["tokens"])
                    restored[-1]["end"] = max(restored[-1]["end"], end)
                else:
                    restored.append(segment)
            if (not restored and pending and window is not None
                    and any(end > start for _, start, end in original)):
                # All predicted intervals can overshoot a short final window.
                # Its actual encoded frames give a coarse segment bound;
                # optional word timestamps remain unavailable.
                segment = original[0][0]
                segment.update(start=window[0], end=window[1], words=[], tokens=pending)
                restored.append(segment)
                pending = []
            if not restored and pending:
                raise RuntimeError("Cannot preserve decoded text: no positive raw segment bounds")
            if pending:
                restored[-1]["tokens"].extend(pending)
                if window is not None:
                    # get_end controls the sequential decoder's next seek.
                    # Late text already belongs to this completed window.
                    restored[-1]["end"] = window[1]
            # Batched forward has decoded text before this seam; sequential
            # generation decodes afterwards. Keep both representations equal.
            for segment in restored:
                if "text" in segment:
                    segment["text"] = tokenizer.decode(segment["tokens"])
            group[:] = restored
        return result


def _cuda_failure(exc: RuntimeError) -> str:
    from ..hardware import classify_cuda_load_failure

    text = str(exc)
    kind = classify_cuda_load_failure(text)
    if kind in {"out_of_memory", "arch_unsupported"} or any(
        name in text.lower() for name in ("cuda", "cudnn", "cublas")
    ):
        return kind
    return ""


def corrupt_repetition(seg: Any) -> bool:
    """Whisper token zero decodes to '!'. Require both token and score evidence."""
    text = (getattr(seg, "text", "") or "").strip()
    if len(text) < 128 or text.strip("!"):
        return False
    tokens = getattr(seg, "tokens", None)
    return (tokens == [0] * len(text)
            and any(not math.isfinite(score) for name in ("no_speech_prob", "avg_logprob")
                    if (score := getattr(seg, name, None)) is not None))


class WhisperDecode:
    """Retry a CUDA decode from its last yielded timestamp, including lazy errors.

    Getters retain no old model: close failed generators and leave their exception
    handlers before replacing weights, so a retry does not hold two GPU models.
    Shared by the desktop, live chunks, language models and the backend adapter.
    """

    def __init__(
        self,
        runner: Callable[[dict[str, Any]], Any],
        is_cuda: Callable[[], bool],
        recover: Callable[[dict[str, Any], bool], None],
        window_s: float | None,
        temperature: Callable[[Any], gpu_temperature.TemperatureController | None] | None = None,
    ) -> None:
        self.audio_offset = 0.0
        self.language_offset = 0.0
        self._runner = runner
        self._is_cuda = is_cuda
        self._recover = recover
        self._window_s = window_s
        self._temperature = temperature
        self.hint_capture: Any = None
        self.before_retry: Callable[[], None] = lambda: None
        self.before_pull: Callable[[], bool] | None = None
        self.retry_enabled = True
        self.warn: Callable[[str], None] = logger.warning

    def _failure(self, exc: RuntimeError) -> str:
        from ..hardware import cuda_error_text

        kind = _cuda_failure(exc)
        if not self.retry_enabled or not self._is_cuda() or not kind:
            raise exc
        text = str(exc)
        logger.warning("CUDA decode error: %s", cuda_error_text(text))
        # CTranslate2 can report a stale device error on the first call after
        # an allocation failure. Keep the reduced batch for just one more try.
        retry = self._after_oom and kind == "unknown" and (
            "invalid device ordinal" in text.lower() or text.strip().endswith("cudaErrorInvalidDevice"))
        self._after_oom = kind == "out_of_memory"
        return "retry" if retry else kind

    def _retry(self, options: dict[str, Any], failure: str) -> None:
        if self.hint_capture is not None:
            self.hint_capture.clear()
        self.before_retry()
        if failure == "retry":
            time.sleep(0.5)
        else:
            self._recover(options, failure == "out_of_memory")

    def detect_language(self, **kwargs: Any) -> Any:
        self._after_oom = False
        while True:
            try:
                runner = self._runner({})
                factory = self._temperature
                control = factory(runner) if factory is not None else None
                if control is None:
                    return runner.detect_language(**kwargs)

                def detect(active: Any) -> Any:
                    yield active.detect_language(**kwargs)

                # Include language-ID work in the same cooling/cancel contract
                # as decoding, including its final cooling gap before return.
                results = list(control.pace(detect(runner)))
                if not results:
                    raise RuntimeError("Language detection cancelled")
                return results[0]
            except RuntimeError as exc:
                failure = self._failure(exc)
            # Release the eager call's references before allocating a retry.
            runner = control = None
            self._retry({}, failure)

    def transcribe(self, audio: Any, **kwargs: Any) -> tuple[Any, Any]:
        self._after_oom = False
        options = dict(kwargs)
        check_input = audio_input_guard(str(audio)) if isinstance(audio, (str, os.PathLike)) else None
        vad_options = options.get("vad_parameters")
        padding_ms = (vad_options.get("speech_pad_ms", 400) if isinstance(vad_options, dict)
                      else getattr(vad_options, "speech_pad_ms", 400))

        def start(source: Any, source_offset: float = 0.0) -> tuple[Any, Any]:
            self.audio_offset = source_offset
            while True:
                try:
                    with (
                        vad_window.windowed_vad(self._window_s) if self._window_s is not None else nullcontext(),
                        vad_window.clamp_vad_cue_bounds(padding_ms if options.get("vad_filter") else 0),
                    ):
                        runner = self._runner(options)
                        factory = self._temperature
                        control = factory(runner) if factory is not None else None
                        if control is not None:
                            control.before_step()
                        if check_input and source is audio:
                            check_input()
                        segments, info = runner.transcribe(source, **options)
                        return (control.pace(segments) if control is not None else segments), info
                except RuntimeError as exc:
                    failure = self._failure(exc)
                runner = control = None
                self._retry(options, failure)

        first, info = start(audio)

        def iterate():
            nonlocal first
            # Import lazily: the legacy transcriber also uses this adapter.
            from ..transcriber import (
                _checkpoint, _close_iterator_quietly, _shift_segments, _slice_audio_from,
            )

            iterator: Any = first
            first = None
            cursor = offset = 0.0
            temporary: list[str] = []
            try:
                while True:
                    try:
                        source = iter(_shift_segments(iterator, offset) if offset else iterator)
                        while self.before_pull is None or self.before_pull():
                            try:
                                seg = next(source)
                            except StopIteration:
                                break
                            if corrupt_repetition(seg):
                                if self.retry_enabled and self._is_cuda():
                                    raise RuntimeError("CUDA failed while transcribing")
                                self.warn("Hallucination detector flagged 1 segment(s) "
                                          "as suspect — open the transcript viewer to review.")
                            # On a retry, resume where the checkpoint ends,
                            # even when the last aligned word finished earlier.
                            end = float(getattr(seg, "end", 0.0) or 0.0)
                            if not kwargs.get("word_timestamps") and getattr(seg, "words", None):
                                window = unaligned_window(seg)
                                if window:
                                    end = window[1]
                            cursor = max(cursor, segment_decode_end(seg, end))
                            self._after_oom = False
                            yield seg
                        return
                    except RuntimeError as exc:
                        failure = self._failure(exc)
                    finally:
                        _close_iterator_quietly(iterator)
                    source = iterator = None
                    self._retry(options, failure)
                    if check_input:
                        check_input()
                    # Pin the detected language for the remaining audio, unless
                    # mixed-language decoding deliberately detects each stretch.
                    if not options.get("language") and not options.get("multilingual"):
                        language = str(getattr(info, "language", "") or "")
                        confidence = getattr(info, "language_probability", 0) or 0
                        if language and 0 < confidence <= 1:
                            options["language"] = language
                    source = audio
                    if cursor > 0:
                        clips = kwargs.get("clip_timestamps")
                        if clips is not None and not (isinstance(clips, (str, list)) and len(clips) == 0):
                            stamps = [float(t) for t in (clips.split(",") if isinstance(clips, str) else clips)]
                            if stamps == [0.0]:
                                # "0" is faster-whisper's own whole-file marker,
                                # and the only value under which it still runs
                                # the VAD filter; a retry must keep that (a
                                # rewritten [0.0] silently disabled the filter).
                                options.pop("clip_timestamps", None)
                            else:
                                relative = []
                                for i in range(0, len(stamps), 2):
                                    end = stamps[i + 1] if i + 1 < len(stamps) else float("inf")
                                    if end > cursor:
                                        relative.append(max(0.0, stamps[i] - cursor))
                                        if i + 1 < len(stamps):
                                            relative.append(end - cursor)
                                if not relative:
                                    return
                                options["clip_timestamps"] = relative
                        if isinstance(audio, (str, os.PathLike)):
                            source = _slice_audio_from(str(audio), cursor, _checkpoint.partials_dir())
                            temporary.append(source)
                            if check_input:
                                check_input()
                        else:
                            source = audio[round(cursor * 16000):]
                    offset = cursor
                    iterator, _ = start(source, cursor)
            finally:
                _close_iterator_quietly(iterator)
                for path in temporary:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass

        return iterate(), info


def _detect_device(config: dict[str, Any]) -> DeviceSelection:
    """Delegate to the canonical detector in ``core.hardware``.

    Kept as a module-level alias so existing call sites + tests that
    import ``_detect_device`` from this module don't need to move.
    """
    from ..hardware import resolve_device_for
    return resolve_device_for(config)


class FasterWhisperBackend(Backend):
    name = "faster_whisper"

    def __init__(self) -> None:
        self._model: Any = None
        self._pipeline: Any = None
        self._ready = False
        self._error: str | None = None
        self._device = "cpu"
        self._compute_type = "int8"
        # R3: requested vs. effective device. ``_device`` tracks the
        # effective device (downgraded to cpu if a CUDA load self-heals);
        # ``_requested_device`` preserves the original ask, and
        # ``_downgraded`` records that a fallback happened so the UI can warn.
        self._requested_device = "cpu"
        self._downgraded = False
        self._preflight_fallback_reason: str | None = None
        self._fallback_reason = ""
        # Long-file safeguards read from config at load time (see
        # core.vad_window and core.loop_guard).
        self._vad_window_s = vad_window.DEFAULT_WINDOW_S
        self._loop_guard_repeats = loop_guard.DEFAULT_REPEATS
        self._decode_batch_size = 0
        self._model_path = ""
        self._temperature_config: dict[str, Any] = {}

    def _read_safeguards(self, config: dict[str, Any]) -> None:
        self._temperature_config = dict(config)
        self._vad_window_s = vad_window.window_seconds(config)
        self._loop_guard_repeats = loop_guard.repeat_limit(config)

    def is_ready(self) -> bool:
        return self._ready

    def get_error(self) -> str | None:
        return self._error

    @property
    def device(self) -> str:
        return self._device

    @property
    def compute_type(self) -> str:
        return self._compute_type

    @property
    def requested_device(self) -> str:
        return self._requested_device

    @property
    def downgraded(self) -> bool:
        return self._downgraded

    @property
    def fallback_reason(self) -> str:
        return self._fallback_reason if self._downgraded else ""

    @property
    def model(self) -> Any:
        return self._model

    @property
    def pipeline(self) -> Any:
        return self._pipeline

    def _wrap_for_batched(self) -> Any:
        if self._device != "cuda" or BatchedInferencePipeline is None:
            return None
        try:
            return BatchedInferencePipeline(model=self._model)
        except Exception as e:  # noqa: BLE001
            logger.info("BatchedInferencePipeline unavailable: %s", e)
            return None

    def _capture_effective_device(self, req_device: str, req_compute: str) -> None:
        """Read back what CTranslate2 actually loaded onto (getattr-guarded)."""
        ct2 = getattr(self._model, "model", None)
        self._device = str(getattr(ct2, "device", "") or "") or req_device
        self._compute_type = (
            str(getattr(ct2, "compute_type", "") or "") or req_compute
        )

    def _load_self_healing(
        self,
        model_path: str,
        status_cb: Callable[[str], None] | None,
    ) -> None:
        """Build ``self._model``, self-healing a failed CUDA load onto CPU.

        Mirrors ``core.transcriber._load_whisper_model_self_healing``: a CUDA
        failure at construction or in the GPU warm-up pass right after it
        (typically a missing cuBLAS runtime, or GPU code that cannot run on
        this GPU) logs the real reason, flips ``self._downgraded``, and
        retries with ("cpu", "int8") rather than crashing the worker.
        """
        req_device = self._device if self._downgraded else self._requested_device
        req_compute = self._compute_type
        self._model_path = model_path
        try:
            if req_device == "cuda":
                from ..hardware import prepare_cuda_runtime
                prepare_cuda_runtime()
            self._model = WhisperModel(
                model_path, device=req_device, compute_type=req_compute
            )
            if req_device == "cuda":
                from ..hardware import warm_up_cuda_model
                if status_cb:
                    status_cb("Checking the GPU with a short warm-up pass...")
                warm_up_cuda_model(self._model)
            self._capture_effective_device(req_device, req_compute)
            if self._preflight_fallback_reason and self._device == "cpu":
                self._requested_device = "auto"
                self._downgraded = True
                self._fallback_reason = self._preflight_fallback_reason
                message = f"GPU unavailable ({self._preflight_fallback_reason}); falling back to CPU (slower)."
                logger.warning(message)
                if status_cb:
                    try:
                        status_cb(message)
                    except Exception:
                        logger.debug("CPU fallback notification failed", exc_info=True)
            return
        except Exception as e:
            if req_device != "cuda":
                raise
            error = str(e)
        # CPU retry OUTSIDE the except block: while it is active the
        # traceback's frames keep the half-working CUDA model alive.
        self._model = None
        gc.collect()
        from ..hardware import cuda_load_failure_reason, cuda_refused_compute_type
        if cuda_refused_compute_type(error, req_compute):
            logger.warning("The GPU refused %s (%s); trying int8 on it.", req_compute, error)
            self._compute_type = "int8"
            self._load_self_healing(model_path, status_cb)
            return
        reason = cuda_load_failure_reason(error)
        logger.warning(
            "CUDA model load failed (%s); downgrading to cpu/int8. %s",
            error, reason,
        )
        if status_cb:
            status_cb(
                f"GPU unavailable ({error}); falling back to CPU (slower). {reason}"
            )
        self._device, self._compute_type = "cpu", "int8"
        self._model = WhisperModel(
            model_path, device="cpu", compute_type="int8"
        )
        self._downgraded = True
        self._capture_effective_device("cpu", "int8")
        from ..hardware import cuda_fallback_reason
        self._fallback_reason = cuda_fallback_reason(error, reason)

    def load_existing(self, status_cb: Callable[[str], None] | None = None) -> bool:
        config = load_config(fetch_online=False)  # worker path: local keys only
        self._read_safeguards(config)
        model_path = Path(config["model_path"])
        if str(model_path) != self._model_path:
            self.unload()
        self._select_device(config)
        self._ready = False
        self._error = None
        if not model_path.exists():
            self._error = f"Model folder missing: {model_path}"
            if status_cb:
                status_cb(self._error)
            return False
        try:
            if status_cb:
                status_cb("Loading existing Whisper model...")
            self._load_self_healing(str(model_path), status_cb)
            self._pipeline = self._wrap_for_batched()
            self._ready = True
            if status_cb:
                status_cb("Model loaded")
            return True
        except Exception as e:  # noqa: BLE001
            self._error = str(e)
            if status_cb:
                status_cb(f"Existing model failed to load: {e}")
            return False

    def load(
        self,
        status_cb: Callable[[str], None] | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        config = load_config(fetch_online=False)  # worker path: local keys only
        self._read_safeguards(config)
        self._ready = False
        self._error = None
        try:
            model_path = ensure_model(config, status_cb, progress_cb, cancel_event)
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelled("Model download cancelled")
            if model_path != self._model_path:
                self.unload()
            self._select_device(config)
            if status_cb:
                status_cb("Loading Whisper model...")
            if progress_cb:
                progress_cb({
                    "phase": "load", "status": "Loading Whisper model...",
                    "percent": 100, "detail": "Preparing model for transcription",
                })
            self._load_self_healing(model_path, status_cb)
            self._pipeline = self._wrap_for_batched()
            self._ready = True
            if status_cb:
                status_cb("Model loaded")
            if progress_cb:
                progress_cb({
                    "phase": "loaded", "status": "Model loaded",
                    "percent": 100, "detail": "Ready",
                })
            return True
        except DownloadCancelled as e:
            self._error = None
            if status_cb:
                status_cb(str(e))
            return False
        except Exception as e:
            self._error = str(e)
            if status_cb:
                status_cb(f"ERROR: {e}")
            raise

    def _select_device(self, config: dict[str, Any]) -> None:
        configured = str(config.get("device") or "auto").strip().lower()
        if (not self._downgraded or self._requested_device == "auto"
                or (configured != "auto" and configured != self._requested_device)):
            selection = _detect_device(config)
            self._device, self._compute_type = selection.device, selection.compute_type
            self._requested_device = self._device
            self._preflight_fallback_reason = selection.fallback_reason
            self._fallback_reason = ""
            self._downgraded = False

    def unload(self) -> None:
        self._model = None
        self._pipeline = None
        self._ready = False
        self._downgraded = False
        self._preflight_fallback_reason = None
        self._fallback_reason = ""
        self._decode_batch_size = 0
        self._model_path = ""

    def _decode_runner(self, options: dict[str, Any]) -> Any:
        if self._pipeline is None:
            options.pop("batch_size", None)
            return self._model
        if self._decode_batch_size:
            options["batch_size"] = min(int(options.get("batch_size", 16)), self._decode_batch_size)
        return self._pipeline

    def _recover_decode(self, options: dict[str, Any], oom: bool, log_cb: Callable[[str], None] | None) -> None:
        if oom and int(options.get("batch_size", 1)) > 1:
            self._decode_batch_size = options["batch_size"] = max(1, int(options["batch_size"]) // 2)
            message = f"CUDA ran out of memory; retrying the remaining audio with batch size {self._decode_batch_size}."
        else:
            from ..hardware import smaller_cuda_type

            smaller = smaller_cuda_type(self._compute_type) if oom else ""
            target, compute = ("cuda", smaller) if smaller else ("cpu", "int8")
            self._device, self._compute_type, self._downgraded = target, compute, True
            self._ready = False
            self._pipeline = self._model = None
            gc.collect()
            try:
                self._model = WhisperModel(self._model_path, device=target, compute_type=compute)
            except (RuntimeError, ValueError):  # ValueError: the card does not support the type
                if target != "cuda":
                    raise
                target, compute = "cpu", "int8"
                self._device, self._compute_type = target, compute
            if self._model is None:
                self._model = WhisperModel(self._model_path, device=target, compute_type=compute)
            self._capture_effective_device(target, compute)
            self._pipeline = self._wrap_for_batched()
            self._ready = True
            self._downgraded = True
            if target == "cpu":  # the headless warning says why the GPU is gone
                self._fallback_reason = (
                    "CUDA ran out of memory while transcribing" if oom else "CUDA failed while transcribing")
            message = f"CUDA decode failed; retrying the remaining audio on {target}/{compute}."
        if log_cb:
            log_cb(message)
        else:
            logger.warning(message)

    def transcribe_to_segments(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        want_words: bool = False,
        vad_parameters: dict[str, Any] | None = None,
        initial_prompt: str | None = None,
        hotwords: str | None = None,
        batch_size: int = 16,
        progress_cb: Callable[[int], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        paused: Callable[[], bool] | None = None,
        duration: float = 0.0,
    ) -> tuple[list[dict[str, Any]], LanguageInfo]:
        if not self._ready or self._model is None:
            raise RuntimeError(self._error or "faster_whisper backend not loaded")

        transcribe_kwargs: dict[str, Any] = {
            "vad_filter": vad_parameters is not None,
            "word_timestamps": bool(want_words),
        }
        if vad_parameters is not None:
            transcribe_kwargs["vad_parameters"] = vad_parameters
        if language:
            transcribe_kwargs["language"] = language
        if initial_prompt:
            transcribe_kwargs["initial_prompt"] = initial_prompt
        if hotwords:
            transcribe_kwargs["hotwords"] = hotwords

        control = None

        def temperature(_runner: Any) -> gpu_temperature.TemperatureController | None:
            nonlocal control
            if self._device.split(":")[0] != "cuda":
                return None
            if control is None:
                control = gpu_temperature.for_model(
                    self._model, self._temperature_config, log=log_cb or logger.info,
                    cancelled=cancelled, paused=paused)
            return control

        runner = WhisperDecode(
            self._decode_runner, lambda: self._device.split(":")[0] == "cuda",
            lambda options, oom: self._recover_decode(options, oom, log_cb), self._vad_window_s,
            temperature=temperature,
        )
        if log_cb:
            runner.warn = log_cb
        if self._pipeline is not None:
            if self._decode_batch_size:
                batch_size = min(batch_size, self._decode_batch_size)
            if self._device.split(":")[0] == "cuda":
                from ..hardware import cuda_batch_size
                batch_size = cuda_batch_size(
                    int(batch_size), self._model, model_path=self._model_path)
            transcribe_kwargs["batch_size"] = int(batch_size)

        with vad_window.windowed_vad(self._vad_window_s):
            segments_iter, info = runner.transcribe(audio_path, **transcribe_kwargs)
        # Drop runs of identical lines (no restart on this path).
        segments_iter = loop_guard.guard_repeats(
            segments_iter, limit=self._loop_guard_repeats, on_event=log_cb,
        )

        lang_info = LanguageInfo(
            language=str(getattr(info, "language", "") or ""),
            probability=float(getattr(info, "language_probability", 0.0) or 0.0),
        )

        segments_data: list[dict[str, Any]] = []
        for seg in segments_iter:
            if cancelled and cancelled():
                if log_cb:
                    log_cb("Task cancelled")
                return segments_data, lang_info
            while paused and paused() and not (cancelled and cancelled()):
                time.sleep(0.2)

            if duration > 0 and progress_cb:
                percent = min(100, int((seg.end / duration) * 100))
                progress_cb(percent)
            if log_cb:
                ts = f"{seg.start:.2f} --> {seg.end:.2f}"
                log_cb(f"[{ts}] {(seg.text or '').strip()}")

            payload: dict[str, Any] = {
                "start": float(seg.start),
                "end": float(seg.end),
                "text": (seg.text or "").strip(),
            }
            if corrupt_repetition(seg):
                payload.update(suspect=True, suspect_reason="repetition")
            if want_words:
                words = getattr(seg, "words", None) or []
                payload["words"] = [
                    {
                        "start": float(w.start),
                        "end": float(w.end),
                        "word": (w.word or "").strip(),
                        "probability": float(getattr(w, "probability", 0.0)),
                    }
                    for w in words
                ]
            segments_data.append(payload)
        return segments_data, lang_info

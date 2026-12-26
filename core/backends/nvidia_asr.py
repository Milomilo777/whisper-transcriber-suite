"""Local, offline transcription via a Hugging Face transformers ASR model.

Default model: ``nvidia/parakeet-tdt-0.6b-v3`` — NVIDIA's transformers-native
multilingual FastConformer-TDT model. Configurable to ANY transformers
``automatic-speech-recognition`` model (a Hugging Face repo id OR a local
directory) via the ``nvidia_asr_model_id`` config key.

Everything runs ON THIS MACHINE — no audio leaves the device. This follows the
approach in the colleague's ``transcribe_nemotron.py``: a transformers
``pipeline("automatic-speech-recognition", …)`` call whose output is turned into
subtitle-sized segments.

Timestamps
----------
Some transformers ASR models return per-word timestamps for
``return_timestamps="word"``; others (parakeet-tdt-0.6b-v3 in transformers 5.x
included) raise on that path and only return plain text. So this backend
transcribes WINDOW BY WINDOW (``nvidia_asr_chunk_seconds``, default 30 s): it
tries word timestamps once and, if the model doesn't support them, falls back to
emitting one segment per window timed to the window bounds. Smaller windows ->
finer subtitle granularity in the text-only fallback.

Note on "Nemotron 3.5 ASR"
--------------------------
NVIDIA's exact ``nemotron-3.5-asr-streaming-0.6b`` repo ships ONLY a NeMo
``.nemo`` checkpoint (``library_name: nemo``, no transformers config/weights), so
the transformers pipeline cannot load it — running that precise model needs the
heavy NeMo toolkit. ``parakeet-tdt-0.6b-v3`` is its transformers-native
FastConformer sibling (same architecture family, multilingual) and is the
default here.

Dependencies
------------
``transformers`` + ``torch`` + ``librosa`` (the ParakeetFeatureExtractor needs
librosa for its mel front-end) are heavy and NOT bundled in the slim build; they
install on first use via :mod:`core.optional_deps`, mirroring the openai-whisper
backend. Model weights download from the Hugging Face Hub on first use and are
cached for later runs.
"""
from __future__ import annotations

import gc
import logging
import math
import os
import re
import subprocess
import threading
import time
import warnings
from typing import Any, Callable, Iterator, cast

from .._errors import load_error_text
from .._liveness_tick import liveness_tick
from ..config import load_config
from ..keep_awake import keep_awake
from ..paths import audio_input_guard
from .base import Backend, LanguageInfo, PartialResultError, timed_words_omit_text
from .cloud_stt import offset_segments, plan_chunks

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- constants

DEFAULT_MODEL_ID = "nvidia/parakeet-tdt-0.6b-v3"
#: Window length (seconds) per pipeline call. Also the segment granularity when
#: the model returns text only (no word timestamps). Kept modest so the
#: text-only fallback still yields usable subtitle-sized segments and so cancel /
#: progress stay responsive.
DEFAULT_CHUNK_SECONDS = 30.0
#: Long-form sub-chunk length used only in the (optional) word-timestamp call.
PIPELINE_CHUNK_LENGTH_S = 30
#: Group word tokens into one segment once it spans this many seconds (used only
#: when the model DOES return word timestamps).
MAX_SEGMENT_SECONDS = 10.0
TARGET_SR = 16000

#: Upper bound for one ffmpeg decode of an audio window, as in the cloud backends.
DECODE_TIMEOUT_S = 1800.0
#: A past-EOF window decodes to ~no audio; fewer than this many samples = EOF.
#: 1024 samples = 64 ms at 16 kHz; a real window is hundreds of thousands+.
_EMPTY_PCM_SAMPLES = 1024

#: How much audio the unknown-duration window plan must cover (seconds).
#: cloud_stt.plan_chunks' default cap is a WINDOW COUNT (120) sized for its
#: own 480 s chunks; at this backend's default 30 s windows 120 windows
#: cover only ONE hour, silently truncating any longer file whose duration
#: ffprobe could not read (progress still reached 100%). Size the plan by
#: time instead: 16 h, matching cloud_stt's coverage. Local transcription,
#: so a generous plan costs nothing until a past-EOF window ends it.
UNKNOWN_PLAN_COVERAGE_SECONDS = 16 * 3600


def unknown_duration_plan(chunk_seconds: float) -> list[tuple[float, float]]:
    """Fixed windows for a file whose duration could not be determined.

    Pure. Scales the window count with *chunk_seconds* so the total planned
    span stays at :data:`UNKNOWN_PLAN_COVERAGE_SECONDS` whatever window
    length the user configured (``nvidia_asr_chunk_seconds``).
    """
    chunk = float(chunk_seconds) if chunk_seconds and chunk_seconds > 0 else DEFAULT_CHUNK_SECONDS
    count = max(1, math.ceil(UNKNOWN_PLAN_COVERAGE_SECONDS / chunk))
    return plan_chunks(
        0.0, chunk, chunk_when_unknown=True, max_unknown_chunks=count
    )

#: Models the plain ASR pipeline cannot drive correctly, and how to run them instead.
#: "rnnt": a transformers RNNT model (``AutoModelForRNNT``) whose processor takes the
#: language; through ``pipeline()`` it falls back to automatic language detection and
#: returns only the first chunk. ``lookahead_tokens`` 13 = 1.12 s look-ahead, the
#: setting the model card reports its best accuracy for.
MODEL_RECIPES: dict[str, dict[str, Any]] = {
    # Adapted from the model card of mehdi-hf/nemotron-asr-streaming-farsi
    # (https://huggingface.co/mehdi-hf/nemotron-asr-streaming-farsi): the
    # transformers "transcribe a file" recipe (processor language + look-ahead + generate).
    "mehdi-hf/nemotron-asr-streaming-farsi": {
        "kind": "rnnt",
        "language": "fa-IR",
        "writes": "fa",
        "lookahead_tokens": 13,
    },
}
#: Longest speech piece sent to an RNNT recipe model at once. Each piece becomes one timed
#: segment, so this is also the longest subtitle cue before the writers split it.
RNNT_PIECE_SECONDS = 12.0
#: Pieces shorter than this (0.1 s) are skipped: too short for the mel features, no words.
_MIN_PIECE_SAMPLES = TARGET_SR // 10


# ---------------------------------------------------------------- pure seams
# Everything below is import-light and unit-testable without torch/transformers.


def resolve_device(device_cfg: Any, cuda_available: bool) -> str:
    """Map the ``nvidia_asr_device`` config to a concrete device string.

    ``"auto"`` (or empty) picks ``"cuda"`` when a GPU is usable, else ``"cpu"``.
    Any explicit value (``"cpu"`` / ``"cuda"`` / ``"cuda:1"``) passes through.
    """
    d = str(device_cfg or "auto").strip().lower()
    if d in ("", "auto"):
        return "cuda" if cuda_available else "cpu"
    return d


def device_index(device: str) -> int:
    """Pipeline ``device`` argument for a device string: ``cuda`` -> 0, ``cuda:1`` -> 1
    (the card the user chose), ``cpu`` -> -1. A bad index falls back to card 0."""
    d = str(device).strip().lower()
    if not d.startswith("cuda"):
        return -1
    _head, _sep, tail = d.partition(":")
    try:
        return max(int(tail), 0) if tail else 0
    except ValueError:
        return 0


def resolve_dtype(dtype_cfg: Any, device: str) -> str:
    """Map the ``nvidia_asr_dtype`` config to ``"float16"`` / ``"float32"``.

    ``"auto"`` uses float16 on CUDA (faster, smaller) and float32 on CPU
    (float16 matmul is slow / unsupported on most CPUs).
    """
    t = str(dtype_cfg or "auto").strip().lower()
    if t in ("", "auto"):
        return "float16" if str(device).startswith("cuda") else "float32"
    return t


def _clean_word(text: Any) -> str:
    """Normalise a transformers word token (which often has a leading space)."""
    return str(text or "").strip()


def _word_times(chunk: dict[str, Any]) -> tuple[float, float] | None:
    stamp = chunk.get("timestamp")
    if not isinstance(stamp, (tuple, list)) or len(stamp) < 2:
        return None
    try:
        start, end = float(stamp[0]), float(stamp[1])
    except (TypeError, ValueError, OverflowError):
        return None
    return (start, end) if 0 <= start < end and math.isfinite(end) else None


def _speech_tokens(value: str) -> list[str]:
    """Ignore sentence punctuation but keep a decimal split between chunks."""
    parts = value.casefold().replace("’", "'").split()
    tokens = []
    for i, part in enumerate(parts):
        following = parts[i + 1] if i + 1 < len(parts) else ""
        before = part[:-1] or (parts[i - 1] if i else "")
        decimal = part.endswith((".", ",")) and before[-1:].isdecimal() and following[:1].isdecimal()
        if not decimal:
            part = part.rstrip(".!?,。！？，؟،")
        if part:
            tokens.append(part)
    return tokens


def _covers_text(tokens: list[str], expected: list[str]) -> bool:
    """Allow split tokens on either side and extra timed words."""
    if tokens == expected:
        return True
    if timed_words_omit_text(" ".join(expected), tokens):
        return False

    # A character subsequence alone could turn a signed number into an
    # unsigned one or match "no" inside "now". Require complete timed tokens.
    target = "".join(expected)
    if not target:
        return False
    boundaries = {0}
    offset = 0
    for word in expected:
        offset += len(word)
        boundaries.add(offset)
    # A summary can omit whole words. Split tokens on either side can
    # still match, but never skip speech inside a summary word.
    positions = {0}
    for token in tokens:
        positions = (positions & boundaries) | {
            pos + len(token) for pos in positions if target.startswith(token, pos)
        }
        if len(target) in positions:
            return True
    return False


def _word_segments(result: dict[str, Any], duration: float) -> list[dict[str, Any]]:
    """Keep a piece intact if grouping timed words would omit speech."""
    chunks = [c for c in result["chunks"] if isinstance(c, dict) and _clean_word(c.get("text"))]
    text = " ".join(_clean_word(result.get("text")).split())
    words = " ".join(word for c in chunks for word in _clean_word(c["text"]).split())
    tokens, expected = _speech_tokens(words), _speech_tokens(text)
    if chunks and (not text or _covers_text(tokens, expected)):
        if not text or timed_words_omit_text(" ".join(tokens), expected):
            text = words
        last_start = last_end = 0.0
        for chunk in chunks:
            times = _word_times(chunk)
            if times is None or times[0] < last_start or not last_end <= times[1] <= duration:
                break
            last_start, last_end = times
        else:
            return chunks_to_segments(chunks)
    if text:
        logger.warning("Parakeet returned incomplete word timings. Using the decoded audio bounds.")
    return text_to_segment(text, 0.0, duration)


def chunks_to_segments(
    chunks: Any, max_segment_seconds: float = MAX_SEGMENT_SECONDS
) -> list[dict[str, Any]]:
    """Group transformers word chunks into subtitle-sized segment dicts.

    ``chunks`` is the ``result["chunks"]`` list a transformers ASR pipeline
    returns for ``return_timestamps="word"`` — each entry a dict with
    ``"text"`` and ``"timestamp": (start, end)`` (seconds). A ``None`` in the
    timestamp tuple (the pipeline can't always time the final token) skips that
    word. Returns ``[{start, end, text, words:[{word,start,end,probability}]}]``;
    an empty list when there are no usable timed words. Pure — no model needed.
    """
    segments: list[dict[str, Any]] = []
    if not chunks:
        return segments
    current: list[dict[str, Any]] = []
    seg_start: float | None = None
    for ch in chunks:
        if not isinstance(ch, dict):
            continue
        ts = _word_times(ch)
        if ts is None:
            continue
        start, end = ts
        word = _clean_word(ch.get("text"))
        current.append({
            "word": word,
            "start": start,
            "end": end,
            "probability": 1.0,
        })
        if seg_start is None:
            seg_start = start
        if end - seg_start >= max_segment_seconds:
            segments.append(_make_segment(current, seg_start, end))
            current = []
            seg_start = None
    if current:
        segments.append(
            _make_segment(current, current[0]["start"], current[-1]["end"])
        )
    return segments


def _make_segment(
    words: list[dict[str, Any]], start: float, end: float
) -> dict[str, Any]:
    text = " ".join(w["word"] for w in words if w["word"])
    text = " ".join(text.split())  # collapse any double spaces
    return {
        "start": float(start),
        "end": float(end),
        "text": text,
        "words": [dict(w) for w in words],
    }


def text_to_segment(text: Any, start: float, end: float) -> list[dict[str, Any]]:
    """Wrap a window's plain text into a single timed segment (no word timings).

    Used when the model returns text only. Returns ``[]`` for empty text so a
    silent / music-only window contributes nothing.
    """
    clean = " ".join(str(text or "").split())
    if not clean:
        return []
    return [{
        "start": float(start),
        "end": float(max(end, start)),
        "text": clean,
        "words": [],
    }]


def recipe_for(model_id: str) -> dict[str, Any] | None:
    """The :data:`MODEL_RECIPES` entry for a Hugging Face repo id (case-insensitive), or None."""
    key = str(model_id or "").strip().lower()
    for repo, recipe in MODEL_RECIPES.items():
        if repo.lower() == key:
            return recipe
    return None


def group_speech(
    spans: list[tuple[int, int]], max_samples: int, total: int
) -> list[tuple[int, int]]:
    """Merge VAD speech spans (sample offsets, in order) into pieces of at most ``max_samples``.

    Neighbouring spans join while the joined piece (silence between them included) stays
    within the limit, so the model sees whole phrases with context and each piece becomes
    one subtitle cue. A single span longer than the limit is cut into equal parts. Spans are
    clipped to ``[0, total]``; empty ones are dropped. Pure.
    """
    pieces: list[tuple[int, int]] = []
    if max_samples <= 0:
        return pieces
    for start, end in spans:
        start, end = max(0, int(start)), min(int(total), int(end))
        if end <= start:
            continue
        if pieces and start < pieces[-1][1]:  # overlaps the last piece: keep only what is new
            start = pieces[-1][1]
            if end <= start:
                continue
        if pieces and end - pieces[-1][0] <= max_samples:
            pieces[-1] = (pieces[-1][0], end)
            continue
        parts = max(1, math.ceil((end - start) / max_samples))
        step = math.ceil((end - start) / parts)
        for i in range(parts):
            pieces.append((start + i * step, min(end, start + (i + 1) * step)))
    return pieces


def speech_pieces(audio: Any, max_seconds: float = RNNT_PIECE_SECONDS) -> list[tuple[int, int]] | None:
    """Speech pieces of a 16 kHz window, cut at pauses by Silero VAD (bundled with
    faster-whisper). Returns sample offsets, ``[]`` for a window without speech, or None
    when the VAD cannot run (the caller then sends the whole window)."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps  # type: ignore

        found = get_speech_timestamps(
            audio,
            VadOptions(max_speech_duration_s=max_seconds, min_silence_duration_ms=300, speech_pad_ms=200),
            sampling_rate=TARGET_SR,
        )
    except Exception:  # noqa: BLE001 — no VAD: the whole window is one piece
        logger.warning("Silero VAD unavailable; sending whole windows", exc_info=True)
        return None
    spans = [(int(s["start"]), int(s["end"])) for s in found]
    return group_speech(spans, int(max_seconds * TARGET_SR), int(len(audio)))


class _RnntRunner:
    """Text for one 16 kHz piece from a transformers RNNT model (see :data:`MODEL_RECIPES`)."""

    def __init__(self, processor: Any, model: Any, language: str, device: str) -> None:
        self.processor = processor
        self.model = model
        self.language = language
        self.device = device

    def __call__(self, audio: Any) -> str:
        import torch  # type: ignore

        inputs = self.processor(audio, sampling_rate=TARGET_SR, language=self.language)
        # As on the model card; BatchFeature.to casts only floating-point tensors to dtype.
        inputs = inputs.to(self.device, dtype=self.model.dtype)
        with torch.inference_mode(), warnings.catch_warnings():
            # transformers warns on every piece that it uses the default max_length (seen on
            # the real model): the card's recipe relies on that default, so keep the log clean.
            warnings.filterwarnings("ignore", message=".*default `max_length`.*", category=UserWarning)
            out = self.model.generate(**inputs, return_dict_in_generate=True)
        text = self.processor.decode(out.sequences, skip_special_tokens=True)
        if isinstance(text, (list, tuple)):  # one text per batch row; the batch here is one piece
            text = text[0] if text else ""
        return str(text or "")


def friendly_load_error(exc: Any) -> str:
    """Turn a model-load exception into a clear, user-facing message."""
    msg = str(exc)
    low = msg.lower()
    if "does not recognize this architecture" in low:
        return (
            "This model needs a newer 'transformers' package than the one "
            "installed (e.g. nvidia/nemotron-3.5-asr-streaming-0.6b needs "
            "transformers >= 5.14). Update it: pip install -U transformers "
            f"— then try again. [{msg[:200]}]"
        )
    if "tokenizers" in low and "is required for a normal functioning" in low:
        return (
            "This app has a dependency clash: 'transformers' needs a "
            "'tokenizers' version this build does not have. Use a "
            "different engine for now (Advanced > Backend). Check for an "
            "app update — it may already fix this. If you run this from "
            "source code, try this command: pip install -U transformers "
            f"— then try again. [{msg[:200]}]"
        )
    if "librosa" in low:
        return (
            "The local NVIDIA ASR model needs the 'librosa' package, which "
            "did not install. Try again, or install it manually: "
            f"pip install librosa. [{msg[:200]}]"
        )
    if any(k in low for k in ("not a local folder", "is not a valid", "404", "repository not found")):
        return (
            "Could not find the model. Set 'nvidia_asr_model_id' in Advanced > "
            "Backend to a valid Hugging Face id or a local folder, and make "
            f"sure you are online for the first download. [{msg[:200]}]"
        )
    return f"Could not load the local NVIDIA ASR model: {msg[:300]}"


# ---------------------------------------------------------------- backend


class NvidiaAsrBackend(Backend):
    """Local transformers ASR backend (default: NVIDIA Parakeet TDT v3).

    Loads a Hugging Face ``automatic-speech-recognition`` pipeline once per
    worker and transcribes each file by decoding it to 16 kHz mono PCM (bundled
    ffmpeg), running the pipeline window-by-window for progress + cancel,
    building segments (word timestamps when the model supports them, else one
    segment per window), and stitching them onto the global timeline. No audio
    leaves the machine.
    """

    name = "nvidia_asr"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self._config = config
        self._model_id: str = DEFAULT_MODEL_ID
        self._model_source: str = DEFAULT_MODEL_ID
        self._device_cfg: str = "auto"
        self._dtype_cfg: str = "auto"
        self._chunk_seconds: float = DEFAULT_CHUNK_SECONDS
        self._device: str = "cpu"
        self._error: str | None = None
        self._ready = False
        self._lock = threading.Lock()
        self._pipe: Any = None
        #: Set instead of ``_pipe`` for a :data:`MODEL_RECIPES` "rnnt" model.
        self._runner: _RnntRunner | None = None
        self._recipe: dict[str, Any] | None = None
        #: None = not probed yet; True/False = does the model return word
        #: timestamps. Probed once on the first window, then reused.
        self._supports_word_ts: bool | None = None
        self._cuda_max_samples = 0
        self._cpu_fallback = False
        # What ``core.transcriber.get_effective_device`` reads off an engine to tell the worker and
        # the server that a GPU run ended on the CPU (``gpu_fallback_warning``). Only the one
        # fallback this engine observes sets them: a CUDA out-of-memory error that moved the model
        # to the CPU. It cannot tell "auto picked the CPU because the computer has no GPU" from
        # "torch cannot use the GPU that is there" (torch only says ``cuda.is_available()`` is
        # False), so a load that resolved to the CPU is never reported as a fallback.
        self._requested_device = ""
        self._downgraded = False
        self._fallback_reason = ""

    # -- lifecycle -----------------------------------------------------------

    def _cfg(self) -> dict[str, Any]:
        return self._config if self._config is not None else load_config()

    def _read_config(self) -> None:
        cfg = self._cfg()
        self._model_id = (
            str(cfg.get("nvidia_asr_model_id") or "").strip() or DEFAULT_MODEL_ID
        )
        self._device_cfg = str(cfg.get("nvidia_asr_device") or "auto").strip() or "auto"
        self._dtype_cfg = str(cfg.get("nvidia_asr_dtype") or "auto").strip() or "auto"
        try:
            self._chunk_seconds = float(
                cfg.get("nvidia_asr_chunk_seconds") or DEFAULT_CHUNK_SECONDS
            )
        except (TypeError, ValueError):
            self._chunk_seconds = DEFAULT_CHUNK_SECONDS
        if self._chunk_seconds <= 0:
            self._chunk_seconds = DEFAULT_CHUNK_SECONDS

    # Both managed model resolution and the default pipeline can fetch
    # weights before the worker starts its first transcription.
    @keep_awake()
    def load(
        self,
        status_cb: Callable[[str], None] | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        self._ready = False
        self._error = None
        self._pipe = None
        self._runner = None
        self._supports_word_ts = None
        self._cpu_fallback = False
        self._cuda_max_samples = 0
        self._requested_device, self._downgraded, self._fallback_reason = "", False, ""
        self._read_config()
        self._recipe = recipe_for(self._model_id)

        if not self.prepare_engine(status_cb, cancel_event):
            return False

        try:
            torch, pipeline = _import_torch_and_transformers()
        except Exception as e:  # noqa: BLE001
            self._error = load_error_text(e, friendly_load_error(e))
            if status_cb:
                status_cb(self._error)
            return False

        cuda = False
        try:
            cuda = bool(torch.cuda.is_available())
        except Exception:  # noqa: BLE001
            cuda = False
        self._device = "cpu" if self._cpu_fallback else resolve_device(self._device_cfg, cuda)
        dtype_name = "float32" if self._cpu_fallback else resolve_dtype(self._dtype_cfg, self._device)
        # getattr avoids pyright's "float16 is not exported from torch" and is
        # robust if a future torch renames a dtype.
        torch_dtype = getattr(torch, dtype_name, None)
        device_arg = device_index(self._device)
        self._requested_device = self._device

        if status_cb:
            status_cb(
                f"Loading {self._model_id} on {self._device} "
                "(first run downloads the model)…"
            )
        try:
            from ..language_model_fetch import transformer_source

            # Keep the repository ID for recipes and diagnostics. A CPU retry
            # must use the very same local files as the initial GPU load.
            self._model_source = transformer_source(self._model_id)
            if self._recipe and self._recipe.get("kind") == "rnnt":
                self._runner = _build_rnnt(self._model_source, self._device, torch_dtype, self._recipe)
            else:
                self._pipe = _build_pipeline(
                    pipeline, self._model_source, device_arg, torch_dtype
                )
        except Exception as e:  # noqa: BLE001
            self._error = load_error_text(e, friendly_load_error(e))
            if status_cb:
                status_cb(self._error)
            return False

        self._ready = True
        if status_cb:
            status_cb(f"Local transformers model ready ({self._model_id}, {self._device}).")
        if progress_cb:
            progress_cb({
                "phase": "loaded",
                "status": "Local transformers model ready",
                "percent": 100,
                "detail": self._model_id,
            })
        return True

    def prepare_engine(
        self,
        status_cb: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """Install the engine's libraries, or update ones older than their pins, without
        loading a model (also used to fetch a language model ahead of use, ADR 0018). False, with
        ``get_error()`` set, when that is needed and cannot be done."""
        self._error = None
        # Ensure transformers/torch/librosa are importable; install on demand
        # (mirrors the openai-whisper / google_cloud_stt on-demand pattern).
        if not _deps_available():
            from .. import offline, optional_deps
            if not optional_deps.can_install():
                # The macOS .app has no pip: say so instead of announcing an
                # install that cannot run (and then advising "pip install").
                self._error = optional_deps.FROZEN_INSTALL_MESSAGE
                if status_cb:
                    status_cb(self._error)
                return False
            if offline.is_offline():
                self._error = offline.refused("installing the NVIDIA Parakeet engine")
                if status_cb:
                    status_cb(self._error)
                return False
            if status_cb:
                status_cb(
                    "Installing local NVIDIA ASR engine (transformers + torch + "
                    "librosa) — one-time, this can take several minutes…"
                )
            try:
                from .. import optional_deps

                # optional_deps.install()'s own short-circuit probes only
                # ``transformers``, so a half-present environment (transformers
                # there, torch / librosa missing) must force the (re)install —
                # otherwise install() returns True having done nothing and the
                # next re-check fails. Same present-but-incomplete pattern as
                # google_cloud_stt.load().
                partially_installed = optional_deps.is_available("nvidia_asr")
                optional_deps.install(
                    "nvidia_asr", status_cb, cancel_event,
                    force=partially_installed,
                )
            except Exception as e:  # noqa: BLE001
                self._error = (
                    "Could not install the local NVIDIA ASR dependencies "
                    f"(transformers + torch + librosa): {e}"
                )
                if status_cb:
                    status_cb(self._error)
                return False
            if not _deps_available():
                self._error = (
                    "The local NVIDIA ASR dependencies did not import after "
                    "installation. Install manually: pip install transformers "
                    "torch librosa."
                )
                if status_cb:
                    status_cb(self._error)
                return False

        return self._update_outdated(status_cb, cancel_event)

    def _update_outdated(
        self,
        status_cb: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> bool:
        """Replace an on-demand install from an older app version whose pins no longer fit
        (e.g. transformers 5.15, which also refuses the newer bundled tokenizers). False (with
        ``_error`` set) when that is needed and cannot be done."""
        from .. import offline, optional_deps

        stale = optional_deps.outdated("nvidia_asr")
        if not stale:
            return True
        what = ", ".join(stale)
        replace, foreign = optional_deps.upgrade_plan("nvidia_asr")
        if foreign:
            # In the Python environment itself (a source checkout): it shadows the app's own
            # folder, so an install there would be downloaded for nothing on every load.
            names = {f.split(" ", 1)[0].lower() for f in foreign}
            specs = " ".join(
                f'"{s}"' for s in optional_deps.packages_for("nvidia_asr")
                if re.split(r"[<>=!\s]", s, maxsplit=1)[0].lower() in names
            )
            self._error = (
                f"The local transformers engine needs a newer package ({', '.join(foreign)}). "
                f"Update it in this Python environment: pip install -U {specs}."
            )
            if status_cb:
                status_cb(self._error)
            return False
        if not optional_deps.can_install() or offline.is_offline():
            self._error = (
                f"The local transformers engine needs an update ({what}). "
                + (optional_deps.FROZEN_INSTALL_MESSAGE if not optional_deps.can_install()
                   else offline.refused("updating the local transformers engine"))
            )
            if status_cb:
                status_cb(self._error)
            return False
        if status_cb:
            status_cb(f"Updating the local transformers engine ({what}), one time…")
        try:
            # Only the outdated packages: an upgrade of transformers must not download torch again.
            done = optional_deps.install("nvidia_asr", status_cb, cancel_event, force=True, packages=replace or None)
        except Exception as e:  # noqa: BLE001
            done, why = False, str(e)
        else:
            why = "cancelled, or pip failed (see the log above)"
        if not done:
            self._error = f"Could not update the local transformers engine ({what}): {why}. Try again."
            if status_cb:
                status_cb(self._error)
            return False
        still = optional_deps.outdated("nvidia_asr")
        if still:
            self._error = (
                f"The local transformers engine is still out of date after the update "
                f"({', '.join(still)}). Close and reopen the app, then try again."
            )
            if status_cb:
                status_cb(self._error)
            return False
        return True

    def is_ready(self) -> bool:
        return self._ready

    @property
    def device(self) -> str:
        return self._device if self._ready else "unknown"

    @property
    def requested_device(self) -> str:
        """The device the model was loaded onto first (``cuda``, ``cuda:1``, ``cpu``)."""
        return self._requested_device

    @property
    def downgraded(self) -> bool:
        """True once a CUDA out-of-memory error moved the running model to the CPU."""
        return self._downgraded

    @property
    def fallback_reason(self) -> str:
        return self._fallback_reason if self._downgraded else ""

    def get_error(self) -> str | None:
        return self._error

    def unload(self) -> None:
        self._pipe = None
        self._runner = None
        self._ready = False
        self._cpu_fallback = False
        self._cuda_max_samples = 0
        self._requested_device, self._downgraded, self._fallback_reason = "", False, ""

    # -- transcription -------------------------------------------------------

    def _decode_audio_parts(
        self, audio: Any, run: Callable[[Any], Any], log_cb: Callable[[str], None] | None,
        cancelled: Callable[[], bool] | None = None,
        paused: Callable[[], bool] | None = None,
    ) -> Iterator[tuple[int, int, Any]]:
        """Shrink a failed GPU piece once, then retry that same piece on CPU."""
        from ..hardware import classify_cuda_load_failure

        at = 0
        control = getattr(self, "_temperature_controller", None)
        while at < len(audio):
            while paused and paused() and not (cancelled and cancelled()):
                time.sleep(0.2)
            if cancelled and cancelled():
                return
            end = min(len(audio), at + (self._cuda_max_samples or len(audio)))
            if control is not None and self._device.startswith("cuda"):
                control.before_step()
            started = time.monotonic()
            try:
                result = run(audio[at:end])
            except RuntimeError as exc:
                if (not self._device.startswith("cuda")
                        or classify_cuda_load_failure(str(exc)) != "out_of_memory"):
                    raise
            else:
                work = max(0, time.monotonic() - started)
                yield at, end, result
                if control is not None and self._device.startswith("cuda"):
                    if not control._wait(work * (1 / control.share - 1)):
                        return
                at = end
                continue
            # Outside the exception handler: release its references to the old
            # model and GPU tensors before allocating the replacement.
            if not self._cuda_max_samples and end - at > TARGET_SR:
                gc.collect()
                torch, _ = _import_torch_and_transformers()
                cuda = getattr(torch, "cuda", None)
                if cuda is not None:
                    cuda.empty_cache()
                self._cuda_max_samples = max(TARGET_SR, (end - at) // 2)
                message = "CUDA ran out of memory; retrying the same audio in shorter pieces."
            else:
                rnnt = self._runner is not None
                failed_device = self._device
                self._ready = False
                self._runner = self._pipe = None
                gc.collect()
                torch, pipeline = _import_torch_and_transformers()
                cuda = getattr(torch, "cuda", None)
                if cuda is not None:
                    cuda.empty_cache()
                self._device, self._cpu_fallback = "cpu", True
                self._cuda_max_samples = 0
                dtype = getattr(torch, "float32", None)
                if rnnt:
                    self._runner = _build_rnnt(self._model_source, "cpu", dtype, self._recipe or {})
                else:
                    self._pipe = _build_pipeline(pipeline, self._model_source, -1, dtype)
                self._ready = True
                # The headless warning (worker event, server job ``warnings``) reads these.
                self._requested_device = self._requested_device or failed_device
                self._downgraded = True
                self._fallback_reason = "CUDA ran out of memory while transcribing"
                message = "CUDA ran out of memory; retrying the same audio on CPU."
            if log_cb:
                log_cb(message)
            else:
                logger.warning(message)

    def _run_pipe(self, audio: Any) -> tuple[Any, bool]:
        """Run the pipeline on one window's audio array.

        Returns ``(result, has_word_chunks)``. Tries word timestamps once; if
        the model doesn't support them (many transducer models raise), caches
        that and uses the plain-text call for the rest of the file.
        """
        if self._supports_word_ts is not False:
            try:
                res = self._pipe(
                    {"raw": audio, "sampling_rate": TARGET_SR},
                    return_timestamps="word",
                    chunk_length_s=PIPELINE_CHUNK_LENGTH_S,
                )
                if isinstance(res, dict) and res.get("chunks"):
                    self._supports_word_ts = True
                    return res, True
                # A CLEAN return without chunks is NOT "the model cannot time
                # words" — an unsupported model RAISES on that path (the
                # except below caches that). No chunks on a clean return means
                # this window simply has no recognisable speech. Cache True so
                # the spoken windows that follow a silent FIRST window keep
                # their word timestamps, and reuse this call's own text
                # (usually empty) instead of running the window a second time.
                self._supports_word_ts = True
                return res, False
            except Exception as exc:  # noqa: BLE001 — model lacks word-timestamp path
                from ..hardware import classify_cuda_load_failure
                if (isinstance(exc, RuntimeError) and self._device.startswith("cuda")
                        and classify_cuda_load_failure(str(exc)) == "out_of_memory"):
                    raise
                self._supports_word_ts = False
        # Build a FRESH input dict: the transformers ASR pipeline consumes /
        # mutates the dict it is handed during preprocess, so the fallback call
        # must not reuse one a prior (failed word-timestamp) call already
        # touched — that previously raised "dict needs a 'raw' key".
        return self._pipe({"raw": audio, "sampling_rate": TARGET_SR}), False

    def _run_rnnt_window(
        self,
        audio: Any,
        label: str,
        log_cb: Callable[[str], None] | None,
        cancelled: Callable[[], bool] | None,
        paused: Callable[[], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Segments (window-relative times) for one window through the RNNT runner: one
        segment per speech piece found by the VAD, or one for the whole window without it."""
        assert self._runner is not None
        pieces = speech_pieces(audio)
        if pieces is None:  # no VAD: fixed-length pieces, still within the limit
            pieces = group_speech([(0, int(audio.size))], int(RNNT_PIECE_SECONDS * TARGET_SR), int(audio.size))
        segments: list[dict[str, Any]] = []
        for start, end in pieces:
            while paused and paused() and not (cancelled and cancelled()):
                time.sleep(0.2)
            if cancelled and cancelled():
                break
            if end - start < _MIN_PIECE_SAMPLES:  # a scrap at the end of the file: too short for the features
                continue
            try:
                with liveness_tick(log_cb, f"{self._model_id} {label}"):
                    for a, b, text in self._decode_audio_parts(
                        audio[start:end], lambda piece: cast(_RnntRunner, self._runner)(piece),
                        log_cb, cancelled, paused,
                    ):
                        segments.extend(text_to_segment(text, (start + a) / TARGET_SR, (start + b) / TARGET_SR))
            except Exception as e:  # noqa: BLE001
                raise PartialResultError(
                    f"Local transcription with {self._model_id} failed: {e}", segments,
                ) from e
        return segments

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
        with self._lock:
            if not self.is_ready() and not self.load(log_cb):
                raise RuntimeError(self._error or "NVIDIA Parakeet backend not ready")
        if self._pipe is None and self._runner is None:
            raise RuntimeError(self._error or "NVIDIA Parakeet model not loaded")
        # The worker reuses this pipeline. A failed timing call on one file
        # may reflect its memory needs, so probe support again on the next.
        self._supports_word_ts = None
        from types import SimpleNamespace
        from .. import gpu_temperature

        kind = self._device.split(":", 1)[0]
        self._temperature_controller = gpu_temperature.for_model(
            SimpleNamespace(device=kind, device_index=max(0, device_index(self._device))), self._cfg(),
            log=log_cb or logger.info, cancelled=cancelled, paused=paused)
        writes = str((self._recipe or {}).get("writes") or "")
        detected = writes or language or ""
        from ..language_models import normalize
        if writes and log_cb and normalize(language) != writes:
            log_cb(
                f"{self._model_id} transcribes '{writes}' only; the language picked "
                f"({language or 'Auto'}) does not change that."
            )

        check_input = audio_input_guard(audio_path)
        effective_duration = duration
        if effective_duration <= 0 or not math.isfinite(effective_duration):
            try:
                from ..transcriber import get_duration

                effective_duration = float(get_duration(audio_path) or 0.0)
            except Exception:  # noqa: BLE001
                effective_duration = 0.0
            if not math.isfinite(effective_duration):
                effective_duration = 0.0

        duration_unknown = effective_duration <= 0
        if not duration_unknown:
            from .. import media_audio

            extra = media_audio.audio_after(audio_path, effective_duration, cancelled=cancelled)
            if extra >= media_audio.EXTRA_AUDIO_MIN:
                effective_duration += extra
                if log_cb:
                    log_cb(f"NVIDIA Parakeet: the recording is {extra:.0f}s longer than its file says.")
        chunks = (
            unknown_duration_plan(self._chunk_seconds)
            if duration_unknown
            else plan_chunks(effective_duration, self._chunk_seconds)
        )
        total = len(chunks)
        if duration_unknown and chunks:
            # One local second beyond the budget distinguishes EOF from a
            # truncated plan. Never submit this slice for recognition.
            limit = chunks[-1][1]
            chunks.append((limit, limit + 1.0))
        if log_cb:
            log_cb(
                f"NVIDIA Parakeet: transcribing {total} window(s) locally "
                f"({self._model_id}, {self._device})."
            )

        all_segments: list[dict[str, Any]] = []
        for idx, (chunk_start, chunk_end) in enumerate(chunks):
            if cancelled and cancelled():
                if log_cb:
                    log_cb("Task cancelled")
                break
            while paused and paused() and not (cancelled and cancelled()):
                time.sleep(0.2)
            if cancelled and cancelled():  # cancelled while paused: no further window
                if log_cb:
                    log_cb("Task cancelled")
                break

            try:
                check_input()
                audio = _decode_window(audio_path, chunk_start, chunk_end)
                check_input()
            except Exception as e:  # noqa: BLE001 - classified below
                # A decode failure on window idx+1 (source file went
                # unreadable / corrupt mid-run) must not discard the windows
                # that already finished — same partial-result contract as the
                # pipeline paths below.
                if cancelled and cancelled():
                    if log_cb:
                        log_cb("Task cancelled")
                    break
                if all_segments:
                    raise PartialResultError(
                        f"NVIDIA Parakeet transcription failed: {e}",
                        all_segments, detected,
                    ) from e
                raise
            # Unknown-length: a slice past EOF decodes to ~nothing -> stop.
            if duration_unknown and idx > 0 and audio.size < _EMPTY_PCM_SAMPLES:
                if log_cb:
                    log_cb(
                        f"NVIDIA Parakeet: reached end of file after {idx} window(s)."
                    )
                break
            if idx == total:
                raise PartialResultError(
                    "Audio continues beyond the unknown-duration window limit.",
                    all_segments, detected,
                )
            if audio.size == 0:
                continue

            if self._runner is not None:
                try:
                    seg = self._run_rnnt_window(audio, f"window {idx + 1}/{total}", log_cb, cancelled, paused)
                except PartialResultError as partial:
                    raise PartialResultError(
                        str(partial), all_segments + offset_segments(partial.segments, chunk_start),
                        detected,
                    ) from partial
                all_segments.extend(offset_segments(seg, chunk_start))
                if cancelled and cancelled():
                    continue  # the loop's next check logs and stops; no 100% for a cancelled window
                if progress_cb:
                    progress_cb(min(99 if duration_unknown else 100, int((idx + 1) / total * 100)))
                continue
            seg = []
            try:
                with liveness_tick(
                    log_cb, f"NVIDIA Parakeet window {idx + 1}/{total}"
                ):
                    for a, b, (result, has_words) in self._decode_audio_parts(
                        audio, self._run_pipe, log_cb, cancelled, paused,
                    ):
                        if has_words and isinstance(result, dict):
                            part = _word_segments(result, (b - a) / TARGET_SR)
                        else:
                            text = result.get("text") if isinstance(result, dict) else result
                            part = text_to_segment(text, 0.0, (b - a) / TARGET_SR)
                        seg.extend(offset_segments(part, chunk_start + a / TARGET_SR))
            except Exception as e:  # noqa: BLE001
                raise PartialResultError(
                    f"NVIDIA Parakeet transcription failed: {e}", all_segments + seg,
                    detected,
                ) from e

            all_segments.extend(seg)

            if cancelled and cancelled():
                continue
            if progress_cb:
                progress_cb(min(99 if duration_unknown else 100, int((idx + 1) / total * 100)))
            if log_cb:
                log_cb(
                    f"NVIDIA Parakeet: window {idx + 1}/{total} -> "
                    f"{len(seg)} segment(s)."
                )

        if want_words:
            for s in all_segments:
                s.setdefault("words", [])

        # Parakeet returns no language-ID signal; report the forced hint when
        # given, else leave it blank (handled gracefully downstream).
        # A one-language recipe model writes its own language whatever was picked: say so,
        # so the writers handle that script (right-to-left for Persian).
        return all_segments, LanguageInfo(
            language=detected, probability=1.0 if detected else 0.0
        )


# ---------------------------------------------------------------- helpers


#: The imports this backend needs at runtime, all of which come as one
#: on-demand install (``optional_deps`` feature ``nvidia_asr``).
_REQUIRED_MODULES = ("transformers", "torch", "librosa")


def _deps_available() -> bool:
    """True iff transformers + torch + librosa can all be imported.

    A ``transformers`` install does NOT guarantee torch (transformers treats
    torch as an optional backend) or librosa (needed by the Parakeet mel
    front-end). Probing only ``transformers`` would skip the on-demand
    install and then die with a cryptic "No module named 'torch'" at load
    time — this way that half-present case routes into the installer. Uses
    ``find_spec`` only (never imports the heavy modules) and is not cached,
    so a fresh on-demand install is picked up immediately. Activates the
    on-demand extras dir first (mirrors ``optional_deps.is_available``) so an
    install from an earlier session is seen as present, not force-reinstalled.
    Never raises.
    """
    try:
        from .. import optional_deps

        optional_deps.activate()
        import importlib.util

        return all(
            importlib.util.find_spec(name) is not None
            for name in _REQUIRED_MODULES
        )
    except Exception:  # noqa: BLE001
        return False


def _import_torch_and_transformers() -> tuple[Any, Any]:
    """The real (possibly-failing) import, isolated so tests can monkeypatch
    this one seam instead of faking a torch/transformers install. A
    tokenizers/transformers version clash raises here, not at find_spec
    time — see the ``friendly_load_error`` branch that reads this
    exception's text."""
    import torch  # type: ignore
    from transformers import pipeline  # type: ignore

    return torch, pipeline


def _import_rnnt() -> tuple[Any, Any]:
    """``(AutoModelForRNNT, AutoProcessor)``; a seam like :func:`_import_torch_and_transformers`.
    ``AutoModelForRNNT`` exists from transformers 5.13 (the Persian model needs 5.18)."""
    from transformers import AutoModelForRNNT, AutoProcessor  # type: ignore

    return AutoModelForRNNT, AutoProcessor


def _build_rnnt(model_id: str, device: str, torch_dtype: Any, recipe: dict[str, Any]) -> _RnntRunner:
    """Load a :data:`MODEL_RECIPES` "rnnt" model and its processor on ``device``."""
    model_cls, processor_cls = _import_rnnt()
    processor = processor_cls.from_pretrained(model_id)
    kwargs: dict[str, Any] = {"dtype": torch_dtype} if torch_dtype is not None else {}
    model = model_cls.from_pretrained(model_id, **kwargs)
    model.to(device)
    model.eval()
    processor.set_num_lookahead_tokens(int(recipe.get("lookahead_tokens", 13)))
    return _RnntRunner(processor, model, str(recipe["language"]), device)


def _build_pipeline(
    pipeline: Any, model_id: str, device_arg: int, torch_dtype: Any
) -> Any:
    """Build the ASR pipeline, tolerating the transformers dtype-kwarg rename.

    transformers 5.x renamed ``torch_dtype`` -> ``dtype`` (the old name is
    deprecated). Try the new name first, fall back to the old one so the
    backend works across versions. ``torch_dtype`` None lets the pipeline pick.
    """
    kwargs: dict[str, Any] = {"model": model_id, "device": device_arg}
    if torch_dtype is not None:
        try:
            return pipeline(
                "automatic-speech-recognition", dtype=torch_dtype, **kwargs
            )
        except TypeError:
            return pipeline(
                "automatic-speech-recognition", torch_dtype=torch_dtype, **kwargs
            )
    return pipeline("automatic-speech-recognition", **kwargs)


def _decode_window(audio_path: str, start_seconds: float, end_seconds: float) -> Any:
    """Decode ``audio_path[start:end]`` to a 16 kHz mono float32 numpy array.

    Uses the bundled ffmpeg, streaming raw PCM via a pipe (no temp file). An
    ``end <= start`` window means "to end of file"; a window past EOF decodes to
    an empty array. Returns a numpy float32 array in [-1, 1].
    """
    import numpy as np  # type: ignore

    from ..paths import bundled_binary

    ffmpeg = bundled_binary("ffmpeg")
    cmd = [ffmpeg, "-nostdin", "-loglevel", "error", "-y"]
    if start_seconds > 0:
        cmd += ["-ss", f"{start_seconds:.3f}"]
    cmd += ["-i", audio_path, "-map", "0:a:0"]
    if end_seconds > start_seconds:
        cmd += ["-t", f"{end_seconds - start_seconds:.3f}"]
    # Silence for a gap in the audio: the times count from the start of the media.
    cmd += ["-af", "aresample=16000:async=1:first_pts=0"]
    cmd += [
        "-ac", "1", "-ar", str(TARGET_SR),
        "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1",
    ]

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": DECODE_TIMEOUT_S,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            "ffmpeg timed out preparing this file for the NVIDIA Parakeet "
            "backend (the source file may be on a slow or disconnected "
            "drive). Check the file location and try again."
        ) from e
    except (FileNotFoundError, OSError) as e:
        raise RuntimeError(
            "ffmpeg is required to prepare audio for the NVIDIA Parakeet "
            "backend but was not found. Use the default engine, or install "
            "ffmpeg."
        ) from e

    pcm = proc.stdout or b""
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", "replace").strip()[-400:]
        # A later slice may end silently past EOF. A reported decoder
        # error still needs to reach the caller so it can save earlier text.
        if start_seconds > 0 and not pcm and not detail:
            return np.empty(0, dtype=np.float32)
        raise RuntimeError(
            "ffmpeg could not prepare this file for the NVIDIA Parakeet "
            f"backend (it may be corrupt or an unsupported format): "
            f"{detail or 'no error output'}"
        )
    # int16 little-endian PCM -> float32 in [-1, 1].
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0

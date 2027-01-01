"""Whisper model lifecycle + the transcribe loop.

The module keeps a single ``MODEL`` global so worker subprocesses don't load
twice. Phase 2a additions:

* VAD via ``vad_filter=True`` (default ON), tunable via config keys
* Word-level timestamps when ``word_timestamps`` is True
* Language detection captured from ``info.language`` / ``info.language_probability``
  and posted via ``language_cb``
* Multi-format output through :mod:`core.writers`
* :class:`faster_whisper.BatchedInferencePipeline` on CUDA
* Optional ``initial_prompt`` and ``hotwords`` (forwarded if supported)
"""
from __future__ import annotations

import copy
import errno
import functools
import gc
import math
import logging
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import dataclasses
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
import zlib

from .backends.faster_whisper_be import (
    BatchedInferencePipeline, WhisperModel, corrupt_repetition, segment_decode_end, unaligned_window, window_seconds)

from . import _checkpoint, distribution
from ._errors import OPEN_KEPT_TEXT, is_memory_os_error, load_error_text
from ._errors import PublicationChanged as _PublicationChanged
from ._errors import classify_source_change as _classify_source_change
from . import language_prior as _language_prior
from .language_prior import normalize_whisper_language as _normalize_language
from .failure_clue import phase as _clue_phase
from .job_progress import JobProgress
from .keep_awake import set_job_paused
from . import loop_guard as _loop_guard
from . import mel_blocks as _mel_blocks
from . import channel_transcription, media_audio
from . import corrections as _corrections
from . import resume_seam as _resume_seam
from . import speech_collect as _speech_collect
from . import speed_meter as _speed_meter
from . import task_settings as _task_settings
from . import translate_task as _translate
from . import vad_window as _vad_window
from ._proc import new_session_kwargs
from .config import effective_word_timestamps, load_config
from .model_manager import DownloadCancelled, _is_disk_full, ensure_model
from .paths import (SOURCE_GROWING, InputStamp, audio_input_guard, bundled_binary, input_growing, input_head,
                    input_sample, input_stamp, keeps_file_identity, name_excess,
                    render_filename_template as _render_filename_template, same_input, shorten_stem, stat_when_ready)
from .segment_ops import tidy_decoded_times
from .subtitle_split import subtitle_cues
from .task import TranscriptionTask, task_output_stem
from .cue_stream import CueStream
from .writers import (
    FORMAT_EXTENSIONS,
    get_binary_writer,
    get_writer,
    is_binary,
    supported_formats,
)

# Long files: faster-whisper builds the log-mel features of the whole file at
# once (GBs per hour of audio) and joins the speech regions with one full copy
# per region; compute the features in blocks and join the regions in one copy.
# Each is a no-op when the installed faster-whisper does not match (see
# core/mel_blocks.py and core/speech_collect.py).
_mel_blocks.install()
_speech_collect.install()

# Periodic checkpoint cadence. Writing after every segment is wasteful
# on long files (1 fsync per ~5 s of audio); waiting until completion
# defeats the point. N+timer-or together so very short segments (busy
# dialogue) still checkpoint at a steady wall-clock rate.
_CHECKPOINT_EVERY_N_SEGMENTS = 10
_CHECKPOINT_EVERY_N_SECONDS = 20.0
# After this many consecutive failed checkpoint writes the periodic writer
# stops for the rest of the run (final outputs and history still save).
_CHECKPOINT_MAX_CONSECUTIVE_FAILURES = 3

logger = logging.getLogger(__name__)

# Skip the online-config fetch on this import-time read: transcriber.py is
# imported inside the hot worker subprocess where a network stall on spawn is
# harmful, and none of the online app-level keys (model catalog / stats /
# latest version) are needed here. The parent App passes the effective config
# (already online-merged) per task; this module-global is only the bootstrap
# snapshot. See core.config.load_config(fetch_online=...).
config = load_config(fetch_online=False)

MODEL: Any = None
PIPELINE: Any = None  # BatchedInferencePipeline wrapper when device == "cuda"
MODEL_READY = False
MODEL_ERROR: str | None = None
# Only closed, sanitised values are retained when a loader returns False.
_MODEL_FAILURE_CLUE: dict[str, str] | None = None

# R3: effective-device tracking. ``device`` / ``compute_type`` (assigned just
# below) are what we *requested*. After a load we read back what CTranslate2
# actually ran on and stash it here so the worker can report it to the UI.
# _DEVICE_DOWNGRADED flips True when a requested CUDA load failed and we
# self-healed onto CPU int8 (instead of the old hard crash + bogus
# "re-download the model" prompt).
_DEVICE_DOWNGRADED = False
_REQUESTED_DEVICE = ""
_EFFECTIVE_DEVICE = ""
_EFFECTIVE_COMPUTE_TYPE = ""
_DEVICE_FALLBACK_REASON = ""
# A decode-time reduction survives per-file settings scopes, only in this process.
_CUDA_BATCH_SIZE = 0

# Pluggable backend instance for non-default engines (e.g. whisper.cpp).
# The default faster_whisper path keeps using MODEL/PIPELINE globals so
# every existing test that monkeypatches transcriber.config keeps
# working. Backends other than faster_whisper are routed via
# _ALT_BACKEND when ``config["transcribe_backend"]`` is set.
_ALT_BACKEND: Any = None
_ALT_BACKEND_NAME: str = ""


def log(msg: str, cb: Callable[[str], None] | None = None) -> None:
    if cb:
        cb(msg)
    else:
        logger.info(msg)


def _with_task_prefix(
    cb: Callable[[str], None] | None,
    task: "TranscriptionTask",
) -> Callable[[str], None] | None:
    """Wrap a log callback to prefix every line with ``[task=…]``.

    Audit B6 (QW-12): with ``parallel_workers > 1`` the UI console
    interleaves messages from two workers and the user cannot tell
    which file each line belongs to. Wrapping the callback once
    inside transcribe() adds the prefix everywhere downstream.

    The prefix is the source file's basename (not full path — too
    long for a console column) and the integer ``history_id`` when
    set (matches the history.db row id for cross-reference).
    """
    if cb is None:
        return None
    base = os.path.basename(task.file_path or "")
    hid = getattr(task, "history_id", 0) or 0
    prefix = f"[task={hid} file={base}] " if hid else f"[file={base}] "

    def _wrapped(msg: str) -> None:
        try:
            cb(prefix + msg)
        except Exception:
            logger.exception("log callback raised; prefix=%r msg=%r", prefix, msg)
    return _wrapped


def detect_device() -> tuple[str, str]:
    """Pick (device, compute_type) using the module-level config.

    Thin shim around :func:`core.hardware.detect_device_for` so the
    legacy call sites + tests that monkeypatch ``transcriber.config``
    keep working. New code should call ``hardware.detect_device_for``
    with an explicit config dict.
    """
    from . import hardware as _hw
    return _hw.detect_device_for(config)


device, compute_type = detect_device()


def is_model_ready() -> bool:
    return MODEL_READY


def get_model_error() -> str | None:
    return MODEL_ERROR


def get_model_failure_clue() -> dict[str, str]:
    return dict(_MODEL_FAILURE_CLUE or {})


#: Free card memory (MiB) before each return to the card that failed, since the last one that worked.
_FAILED_CUDA_RETURNS: list[int] = []


def _remember_model_failure(exc: BaseException) -> None:
    global _MODEL_FAILURE_CLUE
    try:
        from .failure_clue import worker_clue
        _MODEL_FAILURE_CLUE = worker_clue(exc, site="worker.model")
    except Exception:  # noqa: BLE001 - diagnostics must not break model loading
        _MODEL_FAILURE_CLUE = None
        logger.debug("Could not record model failure clue", exc_info=True)


def _wrap_for_batched(model: Any) -> Any:
    """Wrap with BatchedInferencePipeline on CUDA if available."""
    if device != "cuda" or BatchedInferencePipeline is None:
        return None
    try:
        return BatchedInferencePipeline(model=model)
    except Exception as e:  # noqa: BLE001
        logger.info("BatchedInferencePipeline unavailable: %s", e)
        return None


@dataclass(frozen=True)
class EffectiveDevice:
    """What the model actually loaded onto, vs. what was requested.

    ``downgraded`` is True when a requested ``cuda`` load failed or AUTO
    found an unusable GPU and selected CPU. ``device`` / ``compute_type`` are read back
    from the underlying CTranslate2 object after a successful load (falling
    back to the requested values when those attributes aren't exposed).
    """
    device: str
    compute_type: str
    requested_device: str
    downgraded: bool
    fallback_reason: str = ""


def _device_kind(value: Any) -> str:
    name = str(value or "").strip().lower()
    head, separator, index = name.partition(":")
    if head == "cuda" and (not separator or index.isdecimal()):
        return "cuda"
    return name if name in ("cpu", "mps", "mlx") else "unknown"


def _backend_effective_device(backend: Any) -> EffectiveDevice:
    bdev = _device_kind(getattr(backend, "device", ""))
    return EffectiveDevice(
        device=bdev,
        compute_type=str(getattr(backend, "compute_type", "") or ""),
        requested_device=str(getattr(backend, "requested_device", "") or ""),
        downgraded=bool(getattr(backend, "downgraded", False)),
        fallback_reason=str(getattr(backend, "fallback_reason", "") or ""),
    )


def get_effective_device(backend_name: str | None = None) -> EffectiveDevice:
    """Return the device the loaded model is actually running on.

    A non-default backend reports its own device, or ``unknown`` when it
    cannot observe one. ``backend_name`` can select the per-file engine even
    when another backend is still cached.
    """
    selected = (backend_name or str(config.get("transcribe_backend") or "faster_whisper")).strip().lower()
    if selected != "faster_whisper":
        if _ALT_BACKEND is None or (_ALT_BACKEND_NAME and _ALT_BACKEND_NAME != selected):
            return EffectiveDevice("unknown", "", "", False)
        return _backend_effective_device(_ALT_BACKEND)
    return EffectiveDevice(
        device=_device_kind(_EFFECTIVE_DEVICE),
        compute_type=_EFFECTIVE_COMPUTE_TYPE or compute_type,
        requested_device=_REQUESTED_DEVICE or device,
        downgraded=_DEVICE_DOWNGRADED,
        fallback_reason=_DEVICE_FALLBACK_REASON if _DEVICE_DOWNGRADED else "",
    )


#: ``code`` of the headless warning for a GPU request that ended on the CPU.
GPU_FALLBACK_WARNING_CODE = "gpu_fallback_cpu"
_GPU_FALLBACK_REASON_MAX_CHARS = 500


def gpu_fallback_warning(effective: EffectiveDevice) -> dict[str, str] | None:
    """The explicit warning for a run that asked for a GPU but is on the CPU, else None.

    ``downgraded`` alone is not enough: a CUDA retry (``cuda`` -> ``cuda`` with another compute
    type) keeps the GPU, and a run that asked for the CPU was never downgraded. Only a request for
    anything but the CPU that now runs on the CPU is reported. One builder for every headless
    surface: the worker's ``warning`` event and the server job's ``warnings`` list.
    """
    if not effective.downgraded:
        return None
    device = str(effective.device or "").strip().lower()
    requested = str(effective.requested_device or "").strip().lower()
    if device != "cpu" or requested == "cpu":
        return None
    reason = " ".join(str(effective.fallback_reason or "").split())
    if len(reason) > _GPU_FALLBACK_REASON_MAX_CHARS:
        reason = reason[:_GPU_FALLBACK_REASON_MAX_CHARS - 3].rstrip() + "..."
    message = ("The GPU could not be used, so transcription is running on the CPU and will be much "
               "slower than on a GPU; a long file can take hours.")
    if reason:
        message += f" Reason: {reason}"
    return {
        "code": GPU_FALLBACK_WARNING_CODE,
        "reason": reason,
        "requested_device": str(effective.requested_device or ""),
        "device": device,
        "compute_type": str(effective.compute_type or ""),
        "message": message,
    }


def _remember_task_device(task: Any, backend: Any = None, *, whisper: bool = False) -> None:
    """Keep the running job's device after its configuration scope ends."""
    try:
        if whisper:
            effective = get_effective_device("faster_whisper")
            value = effective.device
            task._failure_compute_type = effective.compute_type or None
            # AUTO preflight CPU selection has not recovered a failed model load.
            if (effective.downgraded and effective.requested_device != "auto"
                    and getattr(task, "_telemetry_recovery", "none") == "none"):
                task._telemetry_recovery = "cpu_fallback" if value == "cpu" else "cuda_compute_reduced"
            if value == "cuda":
                task._telemetry_gpu_vendor = "nvidia"
                if _CUDA_BATCH_SIZE and getattr(task, "_telemetry_recovery", "none") == "none":
                    task._telemetry_recovery = "cuda_batch_reduced"
        elif backend is not None:
            effective = _backend_effective_device(backend)
            value = effective.device
            task._failure_compute_type = effective.compute_type or None
        else:
            value = "unknown"
        task._failure_device = value
    except Exception:  # noqa: BLE001 - diagnostics cannot interrupt a job
        logger.debug("Could not record task device", exc_info=True)


# CPU self-heal target — what we retry with when a CUDA load fails. int8 is the
# universal CPU fallback used everywhere else in the hardware tiering.
_CPU_FALLBACK = ("cpu", "int8")


def _capture_effective_device(model: Any, req_device: str, req_compute: str) -> None:
    """Record what the loaded model actually runs on (getattr-guarded).

    The underlying ``model.model`` is a dynamically-typed CTranslate2 object;
    its ``device`` / ``compute_type`` attributes are read defensively so a
    wheel that doesn't expose them can't break the load. Keeps the module
    ``device`` / ``compute_type`` globals in sync with reality so
    ``_wrap_for_batched`` (which reads the global ``device``) and the worker's
    UI report agree.
    """
    global device, compute_type, _EFFECTIVE_DEVICE, _EFFECTIVE_COMPUTE_TYPE, _DEVICE_FALLBACK_REASON
    ct2 = getattr(model, "model", None)
    eff_device = str(getattr(ct2, "device", "") or "") or req_device
    eff_compute = str(getattr(ct2, "compute_type", "") or "") or req_compute
    _EFFECTIVE_DEVICE = eff_device
    _EFFECTIVE_COMPUTE_TYPE = eff_compute
    _DEVICE_FALLBACK_REASON = ""
    # Keep the module globals authoritative so the batched-pipeline wrap and
    # any later detect_device() readers see the device we truly loaded on.
    device = eff_device
    compute_type = eff_compute


def _load_whisper_model_self_healing(
    model_path: str,
    req_device: str,
    req_compute: str,
    status_cb: Callable[[str], None] | None = None,
    *, cpu_model: Any = None,
) -> Any:
    """Construct a WhisperModel, self-healing a failed CUDA load onto CPU.

    Returns the loaded model. On a CUDA failure -- at construction or in the
    one-pass GPU warm-up right after it (see
    ``core.hardware.warm_up_cuda_model``; CTranslate2 only loads cuBLAS and
    runs its first kernels at the first forward pass) -- this logs the real
    reason, flips the module-level downgrade flag, and RETRIES with
    ("cpu", "int8") instead of propagating — turning a hard crash + bogus
    re-download prompt into a visible, graceful downgrade. A CPU load that
    fails still raises (nothing to fall back to).
    """
    global device, compute_type, _DEVICE_DOWNGRADED, _REQUESTED_DEVICE, _CUDA_BATCH_SIZE, _DEVICE_FALLBACK_REASON
    if _DEVICE_DOWNGRADED and (req_device, req_compute) == (device, compute_type):
        req_device, req_compute = detect_device()
    _CUDA_BATCH_SIZE = 0
    _REQUESTED_DEVICE = req_device
    _DEVICE_DOWNGRADED = False
    model: Any = None
    try:
        if req_device == "cuda":
            from .hardware import prepare_cuda_runtime
            prepare_cuda_runtime()
        model = WhisperModel(model_path, device=req_device, compute_type=req_compute)
        if req_device == "cuda":
            from .hardware import warm_up_cuda_model
            if status_cb:
                status_cb("Checking the GPU with a short warm-up pass...")
            warm_up_cuda_model(model)
        _capture_effective_device(model, req_device, req_compute)
        return model
    except Exception as e:
        if req_device != "cuda":
            raise
        raw_error = str(e)
    # The CPU load runs OUTSIDE the except block: while it is active, the
    # traceback's frames (e.g. warm_up_cuda_model's argument) keep the
    # half-working CUDA model -- and its VRAM / host copy -- alive, so a
    # large model would briefly be held twice.
    model = None
    gc.collect()
    from .hardware import cuda_error_text, cuda_load_failure_reason, cuda_refused_compute_type
    error = cuda_error_text(raw_error)
    if cuda_refused_compute_type(raw_error, req_compute):
        logger.warning("The GPU refused %s (%s); trying int8 on it.", req_compute, error)
        return _load_whisper_model_self_healing(model_path, req_device, "int8", status_cb, cpu_model=cpu_model)
    cpu_device, cpu_compute = _CPU_FALLBACK
    reason = cuda_load_failure_reason(raw_error)
    logger.warning(
        "CUDA model load failed (%s); downgrading to %s/%s. %s",
        error, cpu_device, cpu_compute, reason,
    )
    if status_cb:
        status_cb(
            f"GPU unavailable ({error}); falling back to CPU (slower). {reason}"
        )
    model = cpu_model if cpu_model is not None else WhisperModel(
        model_path, device=cpu_device, compute_type=cpu_compute)
    # Reflect the downgrade in the module globals so _wrap_for_batched
    # does NOT try to wrap a CPU model in a CUDA batched pipeline.
    device = cpu_device
    compute_type = cpu_compute
    _DEVICE_DOWNGRADED = True
    _capture_effective_device(model, cpu_device, cpu_compute)
    from .hardware import cuda_fallback_reason
    _DEVICE_FALLBACK_REASON = cuda_fallback_reason(error, reason)
    return model


def _load_selected_whisper_model(
    model_path: str, req_device: str, req_compute: str,
    status_cb: Callable[[str], None] | None = None,
) -> Any:
    """Retain AUTO preflight fallback intent when loading its CPU selection."""
    global _REQUESTED_DEVICE, _DEVICE_DOWNGRADED, _DEVICE_FALLBACK_REASON
    from .model_download import damaged_weights, weights_match

    folder = Path(model_path)
    if (folder / "model.bin").is_file() and not weights_match(folder):
        raise RuntimeError(damaged_weights(folder))
    selection = None
    if req_device == "cpu" and str(config.get("device") or "auto").strip().lower() == "auto":
        from .hardware import resolve_device_for
        # Resolve once at the actual load boundary, after worker logging setup.
        # The reason travels with the choice; a later probe cannot erase it.
        selection = resolve_device_for(config)
        req_device, req_compute = selection.device, selection.compute_type
        _DEVICE_DOWNGRADED = False  # This fresh selection replaces the retry below.
    model = _load_whisper_model_self_healing(model_path, req_device, req_compute, status_cb)
    if (selection is not None and selection.fallback_reason
            and get_effective_device("faster_whisper").device == "cpu"):
        _REQUESTED_DEVICE = "auto"
        _DEVICE_DOWNGRADED = True
        _DEVICE_FALLBACK_REASON = selection.fallback_reason
        message = f"GPU unavailable ({selection.fallback_reason}); falling back to CPU (slower)."
        logger.warning(message)
        if status_cb:
            try:
                status_cb(message)
            except Exception:
                logger.debug("CPU fallback notification failed", exc_info=True)
    return model


def _whisper_has_segmentation(options: dict[str, Any]) -> bool:
    """Whether a request supplies VAD or clips for batched decoding."""
    clips = options.get("clip_timestamps")
    empty_clips = clips is None or (
        isinstance(clips, (str, list)) and len(clips) == 0
    )
    # Preserve malformed values so the decoder can reject them.
    return bool(options.get("vad_filter", True)) or not empty_clips


def _whisper_runner(
    task: TranscriptionTask, *, batched: bool = False,
    log_cb: Callable[[str], None] | None = None,
    language_check: bool = False,
    live_chunk: bool = False,
) -> Any:
    from .backends.faster_whisper_be import WhisperDecode

    slot = None if live_chunk else getattr(_LM_RUNNER, "slot", None)
    pair = None if live_chunk or language_check else mixed_language_pair(task)

    memory_checked = False
    formats = getattr(task, "output_formats", None) or config.get("output_formats") or ["srt", "json"]
    subtitle_alignment = (batched and not effective_word_timestamps(config)
                          and (bool(config.get("diarization_enabled", False))  # names need word times too
                               or isinstance(formats, (list, tuple))
                               and any(f in formats for f in ("srt", "vtt", "ass"))))
    reported: set[str] = set()

    def hint_log(message: str) -> None:
        field = message.partition(":")[0]
        if field not in reported:
            reported.add(field)
            log(message, log_cb)

    def current(options: dict[str, Any]) -> Any:
        nonlocal memory_checked
        model = slot.model if slot is not None else MODEL
        pipeline = slot.pipeline if slot is not None else PIPELINE
        # Long audio needs VAD or explicit clips in the batched engine.
        without_segmentation = not _whisper_has_segmentation(options)
        if without_segmentation:
            options.pop("clip_timestamps", None)
        if not batched or pipeline is None or without_segmentation:
            options.pop("batch_size", None)
            runner = model
        else:
            if _CUDA_BATCH_SIZE:
                options["batch_size"] = min(int(options.get("batch_size", 16)), _CUDA_BATCH_SIZE)
            if not memory_checked and _device_kind(device) == "cuda" and "batch_size" in options:
                from .hardware import cuda_batch_size
                requested = int(options["batch_size"])
                options["batch_size"] = cuda_batch_size(
                    min(requested, getattr(task, "_gpu_batch_limit", None) or requested), model,
                    model_path=str(slot.folder if slot is not None else (
                        config.get("model_path") or (config.get("model") or {}).get("name", ""))),
                    beam_size=int(options.get("beam_size", 5)))
                memory_checked = True
            runner = pipeline
        if subtitle_alignment:
            # WhisperDecode reuses these options on a CPU retry.
            options["word_timestamps"] = pipeline is not None and not without_segmentation
        if (options.get("initial_prompt") or options.get("hotwords")) and hasattr(model, "get_prompt"):
            view = copy.copy(model)
            view._hint_log = hint_log
            if runner is model:
                view._hint_capture = decoder.hint_capture
                runner = view
            else:
                runner = copy.copy(runner)
                runner.model = view
        if pair:
            return _two_language_runner(runner, pair)
        forced = _normalize_language(getattr(task, "language", None))
        # Older multilingual vocabularies silently omit unknown language tokens.
        tokenizer = getattr(model, "hf_tokenizer", None)
        selected = options.get("language")  # Resume may pin a different language.
        if (selected and tokenizer is not None and not _english_only()
                and tokenizer.token_to_id(f"<|{selected}|>") is None):
            raise ValueError(f"Unavailable: Language: {selected} (Model: {_current_backend_and_model()[1]})")
        if forced and not live_chunk and not language_check:
            return _language_audited_runner(
                runner, forced=forced, log_cb=log_cb,
                time_offset=decoder.language_offset + decoder.audio_offset,
            )
        return runner

    def recover(options: dict[str, Any], oom: bool) -> None:
        global MODEL, PIPELINE, device, compute_type, _DEVICE_DOWNGRADED, _CUDA_BATCH_SIZE, _DEVICE_FALLBACK_REASON
        if oom and int(options.get("batch_size", 1)) > 1:
            _CUDA_BATCH_SIZE = options["batch_size"] = max(1, int(options["batch_size"]) // 2)
            task._telemetry_recovery = "cuda_batch_reduced"
            log(f"CUDA ran out of memory; retrying the remaining audio with batch size {_CUDA_BATCH_SIZE}.", log_cb)
            return
        from .hardware import smaller_cuda_type

        smaller = smaller_cuda_type(compute_type) if oom else ""
        target, compute = ("cuda", smaller) if smaller else ("cpu", "int8")
        task._telemetry_recovery = "cpu_fallback" if target == "cpu" else "cuda_compute_reduced"
        device, compute_type, _DEVICE_DOWNGRADED = target, compute, True
        path = slot.folder if slot is not None else str(config["model_path"])
        if slot is not None:
            slot.model = slot.pipeline = None
        else:
            MODEL = PIPELINE = None
        gc.collect()
        model = None
        try:
            model = WhisperModel(path, device=target, compute_type=compute)
        except (RuntimeError, ValueError) as exc:  # ValueError: the card does not support the type
            if target != "cuda":
                raise
            from .hardware import classify_cuda_load_failure, cuda_error_text
            logger.warning("CUDA reload error: %s", cuda_error_text(str(exc)))
            kind = classify_cuda_load_failure(str(exc))
            oom = kind == "out_of_memory" or (kind == "unknown" and "compute type" in str(exc).lower())
            target, compute = "cpu", "int8"
            task._telemetry_recovery = "cpu_fallback"
            device, compute_type = target, compute
        if model is None:
            model = WhisperModel(path, device=target, compute_type=compute)
        _capture_effective_device(model, target, compute)  # also clears the fallback reason
        _DEVICE_DOWNGRADED = True
        if target == "cpu":  # the headless warning says why the GPU is gone
            _DEVICE_FALLBACK_REASON = (
                "CUDA ran out of memory while transcribing" if oom else "CUDA failed while transcribing")
        if slot is not None:
            slot.model, slot.pipeline = model, _wrap_for_batched(model)
        else:
            MODEL, PIPELINE = model, _wrap_for_batched(model)
        _remember_task_device(task, whisper=True)
        log(f"CUDA decode failed; retrying the remaining audio on {target}/{compute}.", log_cb)

    def temperature(runner: Any) -> Any:
        from . import gpu_temperature

        if not config.get("gpu_temperature_limit_enabled", True):
            return None
        model = slot.model if slot is not None else MODEL
        inner = getattr(model, "model", model)
        if str(getattr(inner, "device", "")).split(":")[0] != "cuda":
            return None
        control = getattr(task, "_gpu_temperature_controller", None)
        if control is None:
            control = gpu_temperature.for_model(model, config, task=task,
                                                paused=lambda: _task_paused(task),
                                                log=lambda message: log(message, log_cb))
            task._gpu_temperature_controller = control
        return control

    decoder = WhisperDecode(
        current, lambda: _device_kind(device) == "cuda", recover,
        None if live_chunk else _vad_window_seconds(),
        temperature=temperature,
    )
    if log_cb:
        decoder.warn = log_cb
    decoder.language_offset = float(getattr(task, "clip_start", None) or 0.0)
    return decoder


def load_existing_model(status_cb: Callable[[str], None] | None = None) -> bool:
    """Load the model for the configured backend.

    For the default faster_whisper backend, this populates the legacy
    module-level ``MODEL`` / ``PIPELINE`` globals so the rest of the
    code (and the unit tests) keep working. For non-default backends
    it loads via the backend interface and flips ``MODEL_READY`` so
    the transcribe loop's "wait until ready" check passes.
    """
    global MODEL, PIPELINE, MODEL_READY, MODEL_ERROR, _ALT_BACKEND, _ALT_BACKEND_NAME, _MODEL_FAILURE_CLUE

    backend_name = (
        str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
    )
    MODEL_READY = False
    MODEL_ERROR = None
    _MODEL_FAILURE_CLUE = None

    if backend_name and backend_name != "faster_whisper":
        try:
            backend = _new_alt_backend(backend_name)
        except Exception as e:  # noqa: BLE001
            _remember_model_failure(e)
            MODEL_ERROR = f"Backend {backend_name} not available: {e}"
            if status_cb:
                status_cb(MODEL_ERROR)
            return False
        ok = False
        try:
            ok = backend.load(status_cb)
        except Exception as e:  # noqa: BLE001
            _remember_model_failure(e)
            MODEL_ERROR = load_error_text(e, f"{backend_name} load failed: {e}")
            if status_cb:
                status_cb(MODEL_ERROR)
            return False
        if not ok:
            error = str(backend.get_error() or f"{backend_name} load returned False")
            MODEL_ERROR = error
            if status_cb:
                status_cb(error)
            return False
        _ALT_BACKEND = backend
        _ALT_BACKEND_NAME = backend_name
        MODEL_READY = True
        if status_cb:
            status_cb("Model loaded")
        return True

    model_path = Path(config["model_path"])

    if not model_path.exists():
        MODEL_ERROR = f"Model folder missing: {model_path}"
        if status_cb:
            status_cb(MODEL_ERROR)
        return False

    from .hub import damaged_model_files, model_weights_present
    if not model_weights_present(model_path):
        # A killed download leaves the folder without its weights;
        # faster-whisper would only say "Unable to open file 'model.bin'".
        damaged = ", ".join(damaged_model_files(model_path))
        MODEL_ERROR = (
            f"The model in {model_path} is damaged ({damaged} cannot be read). Download the model "
            if damaged else
            f"The model in {model_path} is incomplete (model.bin is missing "
            "or empty): its download did not finish. Download the model "
        ) + (
            "again (start a transcription, or pick the model in Advanced "
            "settings)."
        )
        if status_cb:
            status_cb(MODEL_ERROR)
        return False

    try:
        if status_cb:
            status_cb("Loading existing Whisper model...")
        logger.info(
            "model_load backend=faster_whisper model_path=%s "
            "device=%s compute_type=%s",
            model_path, device, compute_type,
        )
        MODEL = _load_selected_whisper_model(
            str(model_path), device, compute_type, status_cb
        )
        PIPELINE = _wrap_for_batched(MODEL)
        MODEL_READY = True
        if status_cb:
            status_cb("Model loaded")
        return True
    except Exception as e:
        _remember_model_failure(e)
        MODEL_ERROR = load_error_text(e, str(e))
        if status_cb:
            status_cb(f"Existing model failed to load: {e}")
        return False


def load_model(
    status_cb: Callable[[str], None] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> bool:
    global MODEL, PIPELINE, MODEL_READY, MODEL_ERROR
    MODEL_READY = False
    MODEL_ERROR = None
    try:
        model_path = ensure_model(config, status_cb, progress_cb, cancel_event)
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelled("Model download cancelled")
        if status_cb:
            status_cb("Loading Whisper model...")
        if progress_cb:
            progress_cb({"phase": "load", "status": "Loading Whisper model...",
                         "percent": 100, "detail": "Preparing model for transcription"})
        MODEL = _load_selected_whisper_model(
            model_path, device, compute_type, status_cb
        )
        PIPELINE = _wrap_for_batched(MODEL)
        MODEL_READY = True
        if status_cb:
            status_cb("Model loaded")
        if progress_cb:
            progress_cb({"phase": "loaded", "status": "Model loaded",
                         "percent": 100, "detail": "Ready"})
        return True
    except DownloadCancelled as e:
        MODEL_ERROR = None
        if status_cb:
            status_cb(str(e))
        return False
    except Exception as e:
        MODEL_ERROR = str(e)
        if status_cb:
            status_cb(f"ERROR: {e}")
        raise


def load_model_async(
    status_cb: Callable[[str], None] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    try:
        load_model(status_cb, progress_cb, cancel_event)
    except Exception as e:  # noqa: BLE001
        # Don't propagate (background thread); but logging matters —
        # silently swallowing this hid a real model-corruption case for a
        # whole session in the field.
        logger.exception("Async model load failed: %s", e)
        if status_cb:
            try:
                status_cb(f"ERROR: {e}")
            except Exception:  # noqa: BLE001
                pass


def start_background_model_load(status_cb: Callable[[str], None] | None = None) -> None:
    threading.Thread(target=load_model_async, args=(status_cb,), daemon=True).start()


#: Shown translated by the app (failure_reason).
MEDIA_TOOL_MISSING = "A part of the app is missing or blocked, perhaps by an antivirus. Install the app again."


def get_duration(path: str) -> float:
    # Preserve the OS exception class when a queued source vanished.
    os.stat(path)
    ffprobe = bundled_binary("ffprobe")
    kwargs: dict[str, Any] = {
        # Never the worker's command pipe (see _slice_audio_from).
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        # If the user feeds in something pathological (broken container,
        # network mount that stalls), don't block transcription forever.
        "timeout": 60,
    }
    if os.name == "nt":
        # Without this, ffprobe pops a black console window every time the
        # transcriber starts a new file. Invisible in dev (we run from a
        # terminal); user-visible from the windowed exe.
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            **kwargs,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"ffprobe timed out for {path}") from e
    except OSError as e:
        if is_memory_os_error(e):
            raise
        # FFprobe itself did not start; without this the message reads as if the recording were gone.
        raise RuntimeError(MEDIA_TOOL_MISSING) from e
    if r.returncode != 0 or not r.stdout.strip():
        os.stat(path)  # the source may have disappeared while ffprobe ran
        # On macOS privacy restrictions can allow stat but deny the probe's read.
        # Match only FFprobe's exact diagnostic for this input.
        detail = r.stderr.rstrip("\r\n")
        if r.returncode > 0:
            for denied_errno in (errno.EPERM, errno.EACCES):
                reason = os.strerror(denied_errno)
                if detail == f"{path}: {reason}":
                    raise PermissionError(denied_errno, reason, path) from None
        error = RuntimeError(
            f"ffprobe failed (exit={r.returncode}) for {path}: "
            f"{detail.strip() or 'no output'}"
        )
        if r.returncode:
            raise error from subprocess.CalledProcessError(
                r.returncode, [ffprobe, path], output=r.stdout, stderr=r.stderr,
            )
        raise error
    raw = r.stdout.strip()
    try:
        duration = float(raw)
    except ValueError:
        # A corrupt-but-readable container can make ffprobe exit 0 and print
        # "N/A". Treat as unknown duration (0.0) so transcription still runs
        # — faster-whisper decodes the audio independently; only the
        # progress %% is unavailable — instead of crashing with a raw
        # "could not convert string to float: 'N/A'".
        logger.warning("get_duration: non-numeric ffprobe output %r for %s", raw, path)
        return 0.0
    return duration if duration > 0 else 0.0


def require_audio_stream(path: str) -> None:
    """Raise a readable error when ``path`` has no audio track.

    A video-only file (screen recording without sound, a GIF-like MP4)
    passes ``get_duration`` but makes PyAV fail inside faster-whisper with a
    bare "tuple index out of range". Any other ffprobe problem is left to the
    decoder, which reports it itself.
    """
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True, "text": True, "encoding": "utf-8",
        "errors": "replace", "timeout": 60,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        r = subprocess.run(
            [bundled_binary("ffprobe"), "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", path],
            **kwargs,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if r.returncode == 0 and not r.stdout.strip():
        raise RuntimeError(
            f"{os.path.basename(path)} has no audio track, so there is "
            "nothing to transcribe."
        )


def _report_audio_length(task: TranscriptionTask, seconds: float) -> None:
    """Tell the caller how much audio is about to be decoded; it can only advise."""
    report = getattr(task, "audio_length_cb", None)
    if report is None or seconds <= 0:
        return
    try:
        report(seconds)
    except Exception:  # noqa: BLE001 - an advisory must never stop the job
        logger.debug("Could not report the audio length", exc_info=True)


def _prepare_transcription_audio(path: str, log_cb: Callable[[str], None] | None) -> float:
    try:
        duration = get_duration(path)
    except RuntimeError as exc:
        if not isinstance(exc.__cause__, subprocess.TimeoutExpired):
            raise
        # The decoder probes the audio independently. Avoid waiting on a
        # second ffprobe call against the same slow source.
        log("The duration probe timed out. Continuing without a duration estimate.", log_cb)
        return 0.0
    require_audio_stream(path)
    return duration


def fmt(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    return f"{h:02}:{m:02}:{s:02}"


def _vad_parameters() -> dict[str, Any] | None:
    """Build the VAD options dict from config — None when VAD disabled."""
    if not config.get("vad_enabled", True):
        return None
    return {
        "min_silence_duration_ms": int(config.get("vad_min_silence_ms", 500)),
        "threshold": float(config.get("vad_threshold", 0.5)),
        "speech_pad_ms": int(config.get("vad_speech_pad_ms", 400)),
    }


def _vad_window_seconds() -> float:
    """Fresh-VAD-state window from config (``vad_window_s``); 0 = one pass."""
    return _vad_window.window_seconds(config)


def _loop_guard_restart(
    runner: Any,
    audio_path: str,
    transcribe_kwargs: dict[str, Any],
    offset: float,
    language: str,
    temp_files: list[str],
    check_input: Callable[[], None] = lambda: None,
    *,
    keep_prompt: bool = False,
    on_restart: Callable[[], None] | None = None,
) -> Callable[[float], Iterator[Any]]:
    """Restart callback for :func:`core.loop_guard.guard_repeats`.

    ``restart(at)`` decodes *audio_path* again from *at* (seconds on the
    timeline the guarded segments use, which is *audio_path*'s own timeline
    shifted by *offset*) without the previous text as a prompt, and returns
    the new segments shifted onto that timeline. The language is pinned to
    the one already in use so the tail does not re-detect it. The ffmpeg
    slice is added to *temp_files* for the caller's cleanup. ``keep_prompt``
    leaves the setting for the previous text as it is.
    """
    # The language audit reports whole-file times, so keep the runner's own
    # origin (the tail origin on a resume, the clip start in a time-range run)
    # and add each restart's position within the guarded audio. ``offset``
    # alone is the guarded timeline's origin, which a resumed tail holds at
    # zero while its decode position sits hours into the file.
    origin = getattr(runner, "language_offset", 0.0)

    def restart(at: float) -> Iterator[Any]:
        if on_restart:
            on_restart()
        rel = max(0.0, float(at) - offset)
        check_input()
        sliced = _slice_audio_from(audio_path, rel, _checkpoint.scratch_dir())
        temp_files.append(sliced)
        before_pull = getattr(runner, "before_pull", None)
        if before_pull is not None and not before_pull():
            return iter(())
        check_input()
        kwargs = dict(transcribe_kwargs)
        if not keep_prompt:
            kwargs["condition_on_previous_text"] = False
        # Mixed-language audio keeps per-stretch detection: pinning one
        # language would make Whisper translate the other one.
        if language and not kwargs.get("language") and not kwargs.get("multilingual"):
            kwargs["language"] = language
        with _vad_window.windowed_vad(_vad_window_seconds()):
            runner.language_offset = origin + rel
            segments, _info = runner.transcribe(sliced, **kwargs)
        return _shift_segments(segments, offset + rel)

    return restart


def _log_loop_guard_summary(
    stats: _loop_guard.LoopGuardStats, log_cb: Callable[[str], None] | None
) -> None:
    if stats.restarts or stats.dropped or stats.marked:
        log(
            f"Loop guard: {stats.restarts} restart(s), "
            f"{stats.dropped} repeated line(s) dropped, "
            f"{stats.marked} kept and marked for review.",
            log_cb,
        )


def _task_paused(task: Any) -> bool:
    # Called on the decoding thread, where the sleep request was made.
    # Cancellation can also clear the pause flag. Leave the request as
    # it is through cleanup instead of starting a new helper to exit.
    paused = bool(task.paused)
    if task.cancelled:
        return False
    set_job_paused(paused)
    return paused


def _wait_while_paused(task: Any, meter: "_speed_meter.SpeedMeter", draft: CueStream | None = None) -> None:
    """Block while the task is paused, with the speed clock stopped."""
    if not _task_paused(task):
        return
    if draft is not None:
        draft.flush()
    meter.pause()
    try:
        while _task_paused(task):
            time.sleep(0.2)
    finally:
        meter.resume()


def _may_decode(task: Any, meter: "_speed_meter.SpeedMeter", draft: CueStream) -> bool:
    # The loop guard and resume overlap can consume several cues before
    # the outer progress loop sees one, or start another decode entirely.
    if task.paused:
        _wait_while_paused(task, meter, draft)
    return not task.cancelled


def _publish_speed(task: Any, meter: "_speed_meter.SpeedMeter") -> None:
    """Live speed + time left for the next "progress" event."""
    task.live_speed_x = meter.speed_x
    task.live_eta_s = meter.eta_s
    # How much audio is done: the Queue shows it while the speed is still being measured.
    task.live_audio_s = meter.audio_s


def _finish_speed(
    task: Any, meter: "_speed_meter.SpeedMeter", *, resumed: bool = False
) -> None:
    """Freeze the decode clock and record the run's overall speed.

    Called when the decode loop ends, before diarisation and the writers,
    so neither counts as transcription time. A "progress" event sent after
    this (diarisation) carries the final speed and a time left of 0.
    """
    meter.finish()
    task.speed_x = float(meter.average_x or 0.0)
    task.speed_audio_s = float(meter.audio_s)
    task.speed_seconds = float(meter.elapsed())
    task.speed_resumed = bool(resumed)
    _publish_speed(task, meter)


def _segment_to_dict(seg: Any, want_words: bool) -> dict[str, Any]:
    from .segment_ops import remember_edge_spaces

    payload: dict[str, Any] = {
        "start": float(seg.start),
        "end": float(seg.end),
        "text": (seg.text or "").strip(),
    }
    remember_edge_spaces(payload, seg.text or "")
    if corrupt_repetition(seg):
        payload.update(suspect=True, suspect_reason="repetition")
    decoded_language = getattr(seg, "decoded_language", None)
    if decoded_language:
        payload["language"] = decoded_language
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
    return payload


class _TimingBoundsError(RuntimeError):
    """Decoded text has no valid timing inside the known audio extent."""


def _positive_duration(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        duration = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def _decode_percent(position: float, span: float, *, ceiling: int = 100) -> int:
    if not math.isfinite(position) or not span > 0:
        return 0
    return int(min(ceiling, max(0.0, position / span * 100)))


def _pcm_duration(path: str, *, include_empty: bool = False) -> float | None:
    """Verify the final PCM frame, without decoding another whole input."""
    import wave

    try:
        with wave.open(path, "rb") as source:
            frames = source.getnframes()
            width = source.getnchannels() * source.getsampwidth()
            if source.getcomptype() != "NONE" or width <= 0:
                return None
            if frames == 0:
                return 0.0 if include_empty else None
            source.setpos(frames - 1)
            if len(source.readframes(1)) != width:
                return None  # A declared duration is not proof of complete samples.
            return _positive_duration(frames / source.getframerate())
    except (OSError, EOFError, ValueError, RuntimeError, wave.Error):  # RuntimeError: a length of 0xFFFFFFFF
        return None


def _wave_header_seconds(path: str) -> float:
    """The length that the header of a cut-off WAV states, 0 when nothing is missing or it is unclear.

    FFprobe reports only what is there, so a recording that was cut off looks complete.
    """
    try:
        with open(path, "rb") as source:
            head = source.read(12)
            if head[:4] != b"RIFF" or head[8:] != b"WAVE":
                return 0.0
            rate = 0  # bytes in a second
            for _ in range(100):
                name, size = source.read(4), int.from_bytes(source.read(4), "little")
                if name == b"data":
                    missing = source.tell() + size > os.fstat(source.fileno()).st_size
                    # A writer that could not go back leaves 0 or some very large length.
                    return size / rate if rate and missing and size < 0x70000000 else 0.0
                if name == b"fmt ":
                    _, channels, samples, _, block, bits = struct.unpack("<HHIIHH", source.read(16))
                    # Not the stated bytes per second: some writers get it wrong, and players ignore it.
                    rate = samples * block if block == channels * ((bits + 7) // 8) else 0
                    size -= 16
                if size < 0 or not name:
                    break
                source.seek(size + size % 2, os.SEEK_CUR)
    except (OSError, struct.error):
        pass
    return 0.0


def _report_damage(path: str, log_cb: Callable[[str], None] | None, announced: float = 0.0) -> None:
    """Name what the decoder could not read; ``announced`` is the length in the file's header."""
    found = _speech_collect.decoding_of(path)
    if found is None:
        return
    if found.damaged:
        log(f"WARN: {found.damaged} damaged audio packet(s) skipped; the rest of the file was read.", log_cb)
    # The transcript ends early too, so the person is told; a header may also be only an estimate.
    if announced - found.seconds > max(5.0, announced * 0.02):
        says, ends = (f"{int(s // 3600)}:{int(s // 60 % 60):02d}:{int(s % 60):02d}" for s in (announced, found.seconds))
        log(f"WARN: the file says it is {says} long, but its sound ends at {ends}.", log_cb)


def _remember_audio_end(
    task: TranscriptionTask, path: str, info: Any = None, *, offset: float = 0.0,
) -> None:
    # faster-whisper's duration is decoded sample count / sample rate BEFORE
    # VAD. duration_after_vad is on a condensed timeline and is never used.
    replaced = os.path.abspath(task.file_path) if _source_change(task) else ""

    def measured_end(name: str) -> float | None:
        # A file that replaced the recording must not shorten the decoded text.
        return None if os.path.abspath(name) == replaced else _pcm_duration(name)

    pcm_end = measured_end(path)
    duration = _positive_duration(getattr(info, "duration", None)) or pcm_end
    if duration is not None and pcm_end is not None:
        duration = min(duration, pcm_end)  # Resampling can add a fractional frame.
    end = offset + duration if duration is not None else None
    source_path = _audio_input(task)
    source_end = (pcm_end if os.path.abspath(path) == os.path.abspath(source_path)
                  else measured_end(source_path))
    if end is not None and source_end is not None:
        end = min(end, source_end)
    requested_end = _positive_duration(task.clip_end)
    if end is not None and requested_end is not None and requested_end > offset:
        end = min(end, requested_end)
    task._audio_end = end


def _recovery_rows(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in row.items() if k != "_subtitle_words"}
            if isinstance(row, dict) and "_subtitle_words" in row else row for row in segments]


def _keep_timing_recovery(source: str, segments: list[dict[str, Any]], reason: str) -> str:
    """Publish a new, durable raw record; never replace a checkpoint/output."""
    import json
    import tempfile

    descriptor, name = tempfile.mkstemp(prefix="timing-", suffix=".tmp",
                                         dir=_checkpoint.partials_dir())
    final = str(Path(name).with_suffix(".timing-recovery.json"))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"source_path": source, "segments": _recovery_rows(segments), "reason": reason},
                      handle, ensure_ascii=True)
            _checkpoint._flush_to_disk(handle)
            saved = os.fstat(handle.fileno())
    except BaseException:
        _remove_quietly(name)
        raise
    # Windows may update the last-write time only when the writer closes.
    modified = os.stat(name, follow_symlinks=False).st_mtime_ns
    try:
        _checkpoint._replace_with_retry(name, final)
    except OSError:
        # The closed, flushed original is already a complete recovery record.
        # Report its actual location even when a scanner prevents renaming it.
        current = os.stat(name, follow_symlinks=False)
        if (not os.path.samestat(saved, current) or saved.st_size != current.st_size
                or current.st_mtime_ns != modified):
            raise
        logger.warning("Could not rename timing record %s", name, exc_info=True)
        return name
    return final


def _cap_segment(segment: dict[str, Any], audio_end: float) -> dict[str, Any] | None:
    """Validate raw clocks before dropping padding cues or capping crossings."""
    def interval(item: dict[str, Any]) -> tuple[float, float]:
        if not isinstance(item, dict):
            raise _TimingBoundsError("Decoded timing is not a mapping; the text was preserved.")
        start, end = float(item.get("start", 0.0)), float(item.get("end", 0.0))
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start:
            raise _TimingBoundsError("Decoded timing is outside the audio; the text was preserved.")
        return start, end

    start, end = interval(segment)
    words = segment.get("words")
    # Validate even the words of a cue that will be dropped: corrupt clocks
    # are decoder faults, and must not be hidden by a padding hallucination.
    clocks = [interval(word) for word in words] if isinstance(words, list) else []
    if start >= audio_end:
        return None
    result = dict(segment)
    # Adapted from whisper.cpp (https://github.com/ggml-org/whisper.cpp/pull/4137)
    # — bound model timestamps by actual audio length, not predicted token ends.
    result["end"] = min(end, audio_end)
    if isinstance(words, list):
        kept = [dict(word, end=min(finish, audio_end))
                for word, (begin, finish) in zip(words, clocks) if begin < audio_end]
        if len(kept) != len(words):
            if not kept:
                return None
            # Locate retained tokens in the original text to preserve punctuation,
            # spacing and scripts without spaces. Decoder word labels may be stripped.
            import unicodedata

            text = str(segment.get("text", ""))
            cursor = 0
            pieces = []
            for word, (begin, _) in zip(words, clocks):
                token = str(word.get("word", "")).strip()
                at = text.find(token, cursor) if token else -1
                if at < 0:
                    # Legacy checkpoints can carry labels unrelated to cue text.
                    pieces = [" ".join(str(w.get("word", "")).strip() for w in kept)]
                    break
                stop = at + len(token)
                # Closing punctuation touching a retained token belongs to it,
                # even when the next word is an invented padding token.
                while stop < len(text) and unicodedata.category(text[stop]) in {"Pe", "Pf", "Po"}:
                    stop += 1
                if begin < audio_end:
                    pieces.append(text[cursor:stop])
                cursor = stop
            result["text"] = "".join(pieces).strip()
        result["words"] = kept
    return result


def _bounded_segments(
    segments: list[dict[str, Any]], end: float,
) -> tuple[list[dict[str, Any]], int, int]:
    bounded = []
    cues = words = 0
    for segment in segments:
        capped = _cap_segment(segment, end)
        if capped is None:
            cues += 1
            words += len(segment.get("words") or [])
        else:
            words += len(segment.get("words") or []) - len(capped.get("words") or [])
            bounded.append(capped)
    return bounded, cues, words


def _warn_dropped_timing(
    source: str, raw: list[dict[str, Any]], cues: int, words: int,
    log_cb: Callable[[str], None] | None = None,
) -> None:
    kept = _keep_timing_recovery(source, raw, "Dropped timing at or after the audio end.")
    message = f"Note: dropped {cues} cue(s) and {words} word(s) at the audio end; raw record: {kept}."
    if log_cb:
        log(message, log_cb)
    else:
        logger.warning(message)



def _recover_checkpoint_timing(
    task: "TranscriptionTask", data: dict[str, Any],
    log_cb: Callable[[str], None] | None,
) -> tuple[dict[str, Any], bool]:
    """Keep raw legacy timing before using only its verified valid prefix."""
    end = _positive_duration(getattr(task, "_audio_end", None))
    segments = data.get("segments")
    if end is None or not isinstance(segments, list):
        return data, False
    try:
        bounded, cues, words = _bounded_segments(segments, end)
    except (ValueError, TypeError, OverflowError, _TimingBoundsError):
        pass  # Keep the legacy valid-prefix recovery for corrupt checkpoints.
    else:
        if cues or words:
            _warn_dropped_timing(task.file_path, segments, cues, words, log_cb)
            data = dict(data, segments=bounded, segment_count=len(bounded))
            cursor = _cursor_or_none(data.get("last_end_time"))
            if (data.get("transcription_completed") is not True and cursor is not None
                    and (cursor > end or (cues and cursor == end))):
                # An out-of-range legacy cue end is not a usable decode
                # cursor. Restart from the text that survived timing repair.
                data["last_end_time"] = max((float(s["end"]) for s in bounded), default=0.0)
                return data, True
            return data, False
    prefix: list[dict[str, Any]] = []
    reason = ""
    for segment in segments:
        try:
            if not isinstance(segment, dict):
                raise _TimingBoundsError("Saved checkpoint timing is not a segment mapping.")
            words = segment.get("words")
            if isinstance(words, list) and any(not isinstance(word, dict) for word in words):
                raise _TimingBoundsError("Saved checkpoint timing contains a non-mapping word.")
            capped = _cap_segment(segment, end)
            if capped is not None:
                prefix.append(capped)
        except (ValueError, TypeError, OverflowError, _TimingBoundsError) as error:
            reason = str(error)
            break
    if not reason:
        cursor = _cursor_or_none(data.get("last_end_time"))
        if data.get("transcription_completed") is True or cursor is None or cursor <= end:
            return data, False
        reason = "Saved checkpoint cursor is outside the known audio extent."
    # This strict durable write must succeed before a later checkpoint can
    # replace the rejected cues. Preserve the entire list, including good
    # segments after the first rejected one; never invent clocks for its text.
    kept = _keep_timing_recovery(task.file_path, segments, reason)
    recovered = dict(data)
    recovered.update(segments=prefix, segment_count=len(prefix),
                     last_end_time=max((float(s["end"]) for s in prefix), default=0.0),
                     transcription_completed=False)
    log(f"WARN: saved timing was outside the audio; the original text is kept at {kept}. "
        "Resuming only the valid prefix.", log_cb)
    return recovered, True


def _enforce_audio_end(
    task: TranscriptionTask, segments: list[dict[str, Any]],
    *, recovery: Callable[[], list[dict[str, Any]]] | None = None,
    log_cb: Callable[[str], None] | None = None,
    audio_end: float | None = None,
) -> None:
    end = _positive_duration(audio_end if audio_end is not None else getattr(task, "_audio_end", None))
    if end is None:
        return
    try:
        # Build each replacement before publishing it, so a rejected word
        # cannot mutate away the original decoded text or timing evidence.
        bounded, cues, words = _bounded_segments(segments, end)
        if cues or words:
            _warn_dropped_timing(task.file_path, recovery() if recovery else segments,
                                 cues, words, log_cb)
        segments[:] = bounded
    except (ValueError, TypeError, OverflowError, _TimingBoundsError) as error:
        kept = _keep_timing_recovery(task.file_path, recovery() if recovery else segments, str(error))
        raise _TimingBoundsError(f"{error} Recovery data: {kept}") from error



_TIMING_TAIL_SEGMENTS = 64
_TIMING_TAIL_SECONDS = 2.0
_TIMING_TAIL_TEXT_CHARS = 128 * 1024


def _capture_timing_tail(
    task: TranscriptionTask, original: list[dict[str, Any]], remaining: Iterator[Any],
    convert: Callable[[Any], dict[str, Any]], reason: str,
) -> tuple[str | None, str]:
    """Keep a bounded further tail without admitting any cue to the checkpoint.

    The time budget is checked between iterator steps; it cannot preempt a native
    decoder call. The existing worker watchdog still owns a blocked decoder.
    """
    captured = list(original)
    deadline = time.monotonic() + _TIMING_TAIL_SECONDS
    chars = 0
    stopped = "segment-limit"
    for _ in range(_TIMING_TAIL_SEGMENTS):
        if task.cancelled or task.paused:
            stopped = "cancelled" if task.cancelled else "paused"
            break
        if time.monotonic() >= deadline:
            stopped = "time-limit"
            break
        try:
            segment = next(remaining)
        except StopIteration:
            stopped = "exhausted"
            break
        except Exception as error:  # noqa: BLE001 - preserve the original timing failure
            stopped = f"decoder-error:{type(error).__name__}"
            try:
                if isinstance(error, RuntimeError):
                    from .backends.faster_whisper_be import _cuda_failure
                    category = _cuda_failure(error)
                    if category:
                        stopped += f"/{category}"
                # Keep useful known categories without copying private paths or
                # arbitrary decoder messages into the error or log breadcrumb.
                logger.warning("Additional timing recovery stopped: %s", stopped)
            except Exception:  # noqa: BLE001 - diagnostics cannot mask saved recovery
                pass
            break
        if isinstance(segment, _loop_guard.LoopGuardTick):
            continue
        try:
            raw = convert(segment)
        except Exception as error:  # noqa: BLE001 - keep available text without inventing clocks
            text = getattr(segment, "text", None)
            if isinstance(text, str):
                captured.append({"text": text, "timing_unavailable": True})
            stopped = f"conversion-error:{type(error).__name__}"
            break
        captured.append(raw)
        text = raw.get("text")
        chars += len(text) if isinstance(text, str) else 0
        if chars >= _TIMING_TAIL_TEXT_CHARS:
            stopped = "text-limit"
            break
    # The initial record already contains the full prefix. A stop reason alone
    # belongs in the error message, not another full-transcript copy.
    if len(captured) == len(original):
        return None, stopped
    kept = _keep_timing_recovery(task.file_path, captured,
                                 f"{reason}; additional tail capture: {stopped}")
    return kept, stopped


def _enforce_decoded_audio_end(
    task: TranscriptionTask, bounded: list[dict[str, Any]], *,
    recovery: Callable[[], list[dict[str, Any]]], remaining: Iterator[Any],
    convert: Callable[[Any], dict[str, Any]],
    runner: Any = None,
    log_cb: Callable[[str], None] | None = None,
    audio_end: float | None = None,
) -> None:
    try:
        # This writes the initial raw record BEFORE advancing the lazy decoder.
        original_count = len(bounded)
        _enforce_audio_end(task, bounded, recovery=recovery, log_cb=log_cb, audio_end=audio_end)
        if len(bounded) < original_count and runner is not None:
            # Preserve subsequent raw tail cues without a loop-guard restart.
            runner._timing_tail_seen = True
    except _TimingBoundsError as error:
        retry_enabled = runner.retry_enabled if runner is not None else None
        if runner is not None:
            runner.retry_enabled = False
        try:
            kept, stopped = _capture_timing_tail(task, recovery(), remaining, convert, str(error))
        except OSError as storage_error:
            # Preserve the storage exception's type/errno/winerror for callers
            # and classification, while exposing the record already on disk.
            if storage_error.errno is not None or getattr(storage_error, "winerror", None) is not None:
                # OSError renders its own errno and filename around strerror.
                # Reusing str(error) here would duplicate both wrappers.
                storage_error.strerror = (
                    f"{storage_error.strerror or ''} Additional timing recovery failed. {error}"
                ).strip()
            else:
                storage_error.args = (f"{storage_error} Additional timing recovery failed. {error}",)
            raise
        finally:
            if runner is not None:
                runner.retry_enabled = retry_enabled
        if kept is not None:
            raise _TimingBoundsError(
                f"{error} Additional timing recovery ({stopped}): {kept}"
            ) from error
        raise _TimingBoundsError(
            f"{error} Additional timing recovery: {stopped}; no additional text was recovered."
        ) from error


def _segments_for_writer(
    segments: list[dict[str, Any]], audio_end: float | None, fmt_name: str,
    *, source: str = "",
) -> list[dict[str, Any]]:
    end = _positive_duration(audio_end)
    if end is None:
        return segments
    bounded, cues, words = _bounded_segments(segments, end)
    if fmt_name in {"json", "txt"}:
        if cues or words:
            _warn_dropped_timing(source, segments, cues, words)
        return bounded
    scale = {"ass": 100, "lrc": 100, "inqscribe": 100,
             "smtv_docx": 10, "express_scribe": 1}.get(fmt_name, 1000)
    last_tick = math.floor(end * scale)
    limit = last_tick / scale
    intervals = {"srt", "vtt", "ass", "tsv", "elan"}

    def quantize(item: dict[str, Any], *, interval: bool) -> dict[str, Any]:
        out = dict(item)
        start, finish = float(item["start"]), float(item["end"])
        out["start"], out["end"] = min(start, limit), min(finish, limit)
        if interval:
            end_tick = min(round(finish * scale), last_tick)
            start_tick = min(round(start * scale), last_tick)
            if end_tick <= start_tick:
                # Preserve native tiny/zero-cue repair away from EOF. SRT/VTT
                # may display it for one second or merge it with the next cue;
                # the other interval formats already allow a zero tick.
                if ((fmt_name in {"srt", "vtt"} and start_tick + 1000 <= last_tick)
                        or (fmt_name not in {"srt", "vtt"} and start_tick < last_tick)):
                    return out
                start_tick = math.floor(start * scale)
                if end_tick <= start_tick:
                    if fmt_name in {"srt", "vtt"} and start_tick < last_tick:
                        out["end"] = limit  # Bound the existing display-time repair.
                        return out
                    raise _TimingBoundsError("This format cannot represent the final timing inside the audio.")
                out["start"] = start_tick / scale
        return out

    result = []
    for segment in bounded:
        try:
            item = quantize(segment, interval=fmt_name in intervals)
        except _TimingBoundsError:
            # This format has no positive tick left before EOF. Keep the raw
            # cue, then omit it rather than failing the other valid output.
            cues += 1
            continue
        if isinstance(item.get("words"), list):
            # VTT renders word starts only; ASS fits cumulative karaoke ticks
            # inside its Dialogue. Zero-length words retain their text.
            item["words"] = [quantize(word, interval=False)
                             for word in item["words"]]
        result.append(item)
    if cues or words:
        _warn_dropped_timing(source, segments, cues, words)
    return result


def _guarded_segment_to_dict(
    seg: Any, want_words: bool, stats: _loop_guard.LoopGuardStats, *, batched: bool = False,
) -> dict[str, Any]:
    """:func:`_segment_to_dict` plus the loop guard's review mark, if any."""
    private = batched and not want_words and bool(getattr(seg, "words", None))
    payload = _segment_to_dict(seg, want_words or private)
    if private:
        payload["_subtitle_words"] = payload.pop("words")
        # Alignment shrinks a window to its first and last words. Keep
        # the original VAD bounds for gap rescue, checkpoints and JSON.
        window = unaligned_window(seg)
        if window:
            payload["start"], payload["end"] = window
    reason = _loop_guard.take_mark(stats, seg)
    if reason:
        payload["suspect"] = True
        payload["suspect_reason"] = reason
    return payload


class _MacBundleError(RuntimeError):
    pass


def _check_mac_import(error: BaseException | None = None, *, needs_binary: bool = False) -> None:
    # A broken bundle is not a recoverable failure of an optional enhancement.
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        changed = getattr(sys, "_wts_bundle_changed", None)
        # An ImportError in an unchanged bundle is only a missing optional part.
        if (getattr(sys, "_wts_archive_failed", False)
                or ((needs_binary or error is not None) and changed and changed())
                or (isinstance(error, ImportError) and changed is None)
                or isinstance(error, (zlib.error, SystemExit, _MacBundleError))):
            raise _MacBundleError("The app was moved or updated. Reopen it to continue.") from error
    if isinstance(error, SystemExit):
        raise error


def _rescue_collapsed(
    task: Any,
    segments_data: list[dict[str, Any]],
    audio_path: str,
    transcribe_kwargs: dict[str, Any],
    want_words: bool,
    language: str,
    duration: float,
    log_cb: Callable[[str], None] | None,
    before_piece: Callable[[], None] = lambda: None,
    check_input: Callable[[], None] = lambda: None,
    original_audio: str = "",
) -> list[dict[str, Any]]:
    """Read collapsed windows and long gaps of a finished transcript again (ADR 0017).

    Keep the first reading on ordinary retry failures. A broken Mac bundle
    raises so the caller checkpoints the original segments without publishing them.
    """
    from . import collapse_rescue as cr

    # Keep cues, words and warnings on the source clock. Only the audio
    # reader seeks relative to the slice. Budget by its measured length.
    origin = float(getattr(task, "clip_start", None) or 0.0)
    clipped = _clip_timestamps_arg(task) is not None
    if clipped and task._audio_end is not None:
        duration = max(0.0, task._audio_end - origin)
    if not clipped and original_audio and original_audio != audio_path and cr.filtered_loop(segments_data, duration):
        audio_path = original_audio
        suspects = [cr.Span(0, duration, 0, len(segments_data), "collapsed")]
    else:
        suspects = cr.find_suspect_spans(segments_data, duration, origin, getattr(task, "_audio_end", None))
    lm_slot = getattr(_LM_RUNNER, "slot", None)  # a web job on a Whisper language model (ADR 0018)
    model = lm_slot.model if lm_slot is not None else MODEL
    if not suspects or model is None:
        return segments_data
    _check_mac_import(needs_binary=True)  # The second reading starts a fresh ffmpeg.
    log(f"Checking {len(suspects)} stretch(es) where speech may have been skipped...", log_cb)
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        from .backends.nvidia_asr import _decode_window

        pair = mixed_language_pair(task)
        rescue_runner = _whisper_runner(task, log_cb=log_cb)
        del model

        def save_before_retry() -> None:
            if segments_data and not clipped:
                _write_periodic_checkpoint(
                    task, segments_data, float(segments_data[-1]["end"]), language,
                    float(getattr(task, "language_probability", 0.0) or 0.0), log_cb,
                    transcription_completed=True,
                )

        def may_decode() -> bool:
            if getattr(task, "paused", False):
                before_piece()
            return not task.cancelled

        rescue_runner.before_pull = may_decode
        rescue_runner.before_retry = save_before_retry
        kwargs = {k: v for k, v in transcribe_kwargs.items()
                  if k not in ("batch_size", "clip_timestamps", "vad_parameters")}
        kwargs.update(vad_filter=False, condition_on_previous_text=False)
        if not pair and language:
            kwargs["language"] = language
        vad = VadOptions(threshold=float(config.get("vad_threshold", 0.5)),
                         max_speech_duration_s=cr.PIECE_MAX_S, min_silence_duration_ms=300)

        # Selection and reading happen in different orders. Remember which
        # gaps passed VAD only on the original, including its selected track.
        stem = getattr(task, "vocal_render", "") not in ("", "raw")
        gaps = {(s.start, s.end): s.first == len(segments_data) for s in suspects if s.kind == "gap"} if stem else {}
        original_gaps: list[tuple[float, float]] = []

        def read_window(start: float, end: float, original: bool = False) -> Any:
            check = task._check_post_audio if original else check_input
            path = _audio_input(task) if original else audio_path
            offset = 0.0 if original else origin
            check()
            _check_mac_import(needs_binary=True)
            audio = _decode_window(media_audio.cut_source(path), start - offset, end - offset)
            check()
            return audio

        def detect(start: float, end: float, original: bool = False) -> list[tuple[float, float]]:
            if not may_decode():
                return []
            audio = read_window(start, end, original)
            if not len(audio) or not may_decode():
                return []
            with _vad_window.windowed_vad(_vad_window_seconds()):
                runs = get_speech_timestamps(audio, vad)
            if not may_decode():
                return []
            return [(start + r["start"] / cr.SAMPLE_RATE, start + r["end"] / cr.SAMPLE_RATE) for r in runs]

        def speech_in(start: float, end: float) -> list[tuple[float, float]]:
            speech = detect(start, end)
            short_gap = end - start < cr.MIN_GAP_S
            tail = gaps.get((start, end), False)
            if ((start, end) in gaps and not task.cancelled and task._check_post_audio
                    and not cr.enough_speech(speech, short_gap=short_gap, tail=tail)):
                try:
                    dry = detect(start, end, True)
                except (Exception, SystemExit) as e:
                    _check_mac_import(e)
                    logger.warning("Could not check the original recording", exc_info=True)
                    return speech
                if cr.enough_speech(dry, short_gap=short_gap, tail=tail):
                    original_gaps.append((start, end))
                    return dry
            return speech

        def transcribe_piece(start: float, end: float) -> list[dict[str, Any]]:
            original = any(a <= start < b for a, b in original_gaps)
            try:
                audio = read_window(start, end, original)
            except (Exception, SystemExit) as error:
                _check_mac_import(error)
                if not original:
                    raise
                raise cr.OriginalUnavailable from error
            if not len(audio) or not may_decode():
                return []
            rescue_runner.language_offset = start
            segs, _info = rescue_runner.transcribe(audio, **kwargs)
            raw = [_segment_to_dict(s, want_words) for s in _shift_segments(segs, start)]
            # Padding must not count towards the gain that displaces real speech.
            audio_end = _positive_duration(getattr(task, "_audio_end", None))
            _enforce_audio_end(task, raw, audio_end=min(end, audio_end or end), log_cb=log_cb)
            return raw

        result, report = cr.rescue(segments_data, duration, speech_in, transcribe_piece, spans=suspects,
                                   cancelled=lambda: bool(task.cancelled), before_piece=before_piece, origin=origin)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a second reading must never cost the first one
        _check_mac_import(e)
        logger.exception("collapsed-window rescue failed")
        log(f"Could not read a suspect stretch again ({e}); the transcript stays as it was.", log_cb)
        return segments_data
    _check_mac_import()
    for line in report.lines():
        log(line, log_cb)
    if report.rescued or report.kept:
        logger.info("collapse_rescue file=%s found=%d rescued=%d kept=%d", task.file_path,
                    report.found, len(report.rescued), len(report.kept))
    return result


def _position_after_rescue(before: list[dict[str, Any]], after: list[dict[str, Any]], position: float) -> float:
    """Where a resume goes on: behind the lines that the second reading found at the end."""
    if not after or (before and after[-1] == before[-1]):
        return position
    return max(position, float(after[-1]["end"]))


def _vocal_input(task: Any, log_cb: Callable[[str], None] | None) -> str:
    """Remember what the decoder actually got, including a fallback to the recording.

    A cache filename changes when a selected track is extracted again. Hash the
    finished stem once instead, so even a regenerated result must match on resume.
    """
    import hashlib

    from . import separator
    from .vocal_split import wait_for_resume

    source = _audio_input(task)
    task.vocal_render = ""

    _wait_for_preparation(task)
    if task.cancelled:
        return source
    token = wait_for_resume.set(lambda: _wait_for_preparation(task))
    try:
        prepared = separator.separate_vocals(source, enabled=True, log=log_cb)
    finally:
        wait_for_resume.reset(token)
    if task.cancelled:
        return source
    if prepared == source:
        task.vocal_render = "raw"
        return source
    digest = hashlib.sha256()
    try:
        with open(prepared, "rb") as stream:
            while block := stream.read(1024 * 1024):
                if task.cancelled:
                    return source
                digest.update(block)
    except OSError as error:
        task.vocal_render = "raw"
        log(f"WARN: Could not read the separated voice ({error.strerror}). Using the original recording.", log_cb)
        return source
    task.vocal_render = f"{separator.RENDER_REVISION}:{digest.hexdigest()}"
    return prepared


def _rescue_resumed(
    task: Any,
    segments_data: list[dict[str, Any]],
    transcribe_kwargs: dict[str, Any],
    want_words: bool,
    language: str,
    duration: float,
    log_cb: Callable[[str], None] | None,
    before_piece: Callable[[], None],
    audio_path: str,
    prepared: tuple[str, Callable[[], None]] | None = None,
) -> list[dict[str, Any]]:
    """Check the whole transcript of a resumed run: the run that was stopped never got to it."""
    from . import collapse_rescue

    original_audio = audio_path
    if not (collapse_rescue.find_suspect_spans(segments_data, duration, 0.0, task._audio_end)
            or (config.get("denoise_enabled") and collapse_rescue.filtered_loop(segments_data, duration))):
        return segments_data
    check_source = task._check_post_audio or audio_input_guard(_audio_input(task), require_stamp=True)
    if prepared is None:
        audio_path, _ = _maybe_denoise(audio_path, duration=duration, log_cb=log_cb)
        check_prepared = audio_input_guard(audio_path, require_stamp=True)
    else:
        audio_path, check_prepared = prepared
    if task.cancelled:
        return segments_data

    def check_input() -> None:
        check_source()
        check_prepared()

    rescued = _rescue_collapsed(task, segments_data, audio_path, transcribe_kwargs, want_words, language,
                                duration, log_cb, before_piece=before_piece, check_input=check_input,
                                original_audio=original_audio)
    _enforce_audio_end(task, rescued, log_cb=log_cb)
    return rescued


#: Peak sample (of 1.0) below which audio counts as silent: -60 dBFS, above a muted microphone's noise.
_SILENT_PEAK = 0.001


def _remember_empty_reason(
    task: Any, info: Any, *, vad_active: bool = False, mixed: bool = False,
) -> None:
    """Keep telemetry compatible, but only explain a measured whole-file result."""
    task.empty_hint = ""
    digital = getattr(info, "digital_silence", False) is True
    speech = getattr(info, "duration_after_vad", None)
    valid = isinstance(speech, (int, float)) and not isinstance(speech, bool) and 0 <= speech < math.inf
    reason = "no_text"
    if digital:
        reason = "silent_audio"
    elif valid and speech == 0:
        peak = _vad_window.last_peak()
        reason = "silent_audio" if peak is not None and peak < _SILENT_PEAK else "no_speech_detected"
    task._telemetry_empty_reason = reason
    # Without filtering, faster-whisper reports the full duration as retained.
    if (not mixed and not getattr(task, "resume", False) and _clip_timestamps_arg(task) is None
            and (digital or (vad_active and valid))):
        task.empty_hint = reason


def _note_input_origin(task: Any, before: str, after: str, origin: str) -> None:
    """Remember which copy the decoder reads once a step replaced its input."""
    if after != before:
        task._telemetry_input_origin = origin


def _note_no_speech(
    task: Any, segments_data: list[dict[str, Any]], log_cb: Callable[[str], None] | None
) -> None:
    """Flag a finished run whose transcript holds no text at all.

    The flag travels in the worker's "done" event so the result card and
    history explain why the selected output files contain no speech.
    """
    empty = not any(
        str(d.get("text") or "").strip()
        for d in segments_data if isinstance(d, dict)
    )
    task.no_speech = empty
    if empty:
        # An empty SRT is a valid zero-cue transcript. Write the selected
        # formats as usual so a missing file cannot masquerade as an export
        # failure; the visible no-speech notice explains the empty result.
        log("No speech recognised in this file; saved outputs without speech.", log_cb)


def _record_transcript_stats(
    task: Any, segments_data: list[dict[str, Any]]
) -> None:
    """Attach ``word_count`` / ``audio_duration`` to *task* from the
    in-memory segments, so the worker's "done" event can report them.

    The parent app previously re-parsed a produced output file for these
    numbers, which fails whenever the selected formats include no
    machine-readable transcript (txt/docx/pdf/smtv_docx only) — those runs
    always recorded ``word_count=0``. Best-effort: never raises.
    """
    try:
        from .stats import audio_duration_from_segments, count_words_in_segments

        task.word_count = count_words_in_segments(segments_data)
        task.audio_duration = audio_duration_from_segments(segments_data)
        if getattr(task, "separate_channels", False) and segments_data:
            task.audio_duration = max(float(row["end"]) for row in segments_data)
        if getattr(task, "no_speech", False):
            # Segment ends cannot measure silence. The finished speed meter
            # already knows the processed span (including a selected clip),
            # without another probe or any change to the stats contract.
            covered = float(getattr(task, "speed_audio_s", 0.0) or 0.0)
            if math.isfinite(covered) and covered > 0.0:
                task.audio_duration = covered
    except Exception:  # noqa: BLE001 — stats must never fail a transcription
        pass


def _offset_segments(segments_data: list[dict[str, Any]], offset: float) -> None:
    """Shift every segment (and its words) by ``offset`` seconds, in place.

    Moves slice-relative timestamps (a clip transcribed from a temp WAV
    that starts at 0 s) back onto the original file's timeline.
    """
    if not offset:
        return
    for d in segments_data:
        try:
            d["start"] = float(d.get("start", 0.0)) + offset
            d["end"] = float(d.get("end", 0.0)) + offset
        except (TypeError, ValueError):
            continue
        for words in (d.get("words"), d.get("_subtitle_words")):
            if not isinstance(words, list):
                continue
            for w in words:
                try:
                    w["start"] = float(w.get("start", 0.0)) + offset
                    w["end"] = float(w.get("end", 0.0)) + offset
                except (TypeError, ValueError):
                    continue


#: Two decodes of one track may end this far apart: codec padding, rounded container times.
_AUDIO_END_SLACK_S = 1.0


def _move_to_media_timeline(data: dict[str, Any], delay: float) -> None:
    """Shift a checkpoint whose times count from the first sound of a late track."""
    segments = data.get("segments")
    if isinstance(segments, list):
        _offset_segments([segment for segment in segments if isinstance(segment, dict)], delay)
    for key in ("last_end_time", "audio_end"):
        moved = _positive_duration(data.get(key))
        if moved is not None:
            data[key] = moved + delay


def _current_backend_and_model() -> tuple[str, str]:
    """Snapshot the (backend, model_name) pair the checkpoint records.

    Reads the module-level ``config`` (which honours runtime overrides
    via ``_runtime_overrides_scope``). Centralised so the periodic
    writer and the resume validator agree on what "the current
    backend / model" means.
    """
    backend = (
        str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
    )
    lm_slot = getattr(_LM_RUNNER, "slot", None)
    if lm_slot is not None:
        # A web job on a language model (ADR 0018 / ADR 0016): a checkpoint from it must not
        # pass as one of the general model. A Whisper-engine language model only carries the
        # id (its engine is faster_whisper, matching ``backend``); a transformers-engine
        # language model runs on ``nvidia_asr``, so it also carries the engine it actually
        # used, or a desktop resume would match a general-model checkpoint of its own config.
        return (
            str(getattr(lm_slot, "backend", "") or backend),
            str(getattr(lm_slot, "model_id", "") or ""),
        )
    if backend == "scribe":
        return backend, "scribe_v2"
    if backend == "kirinki":
        from .backends.kirinki_be import PIN
        return backend, PIN
    if backend == "tinyasr":
        from .backends.tinyasr import PIN as tiny_pin
        return backend, tiny_pin
    model_info = config.get("model") or {}
    model_name = ""
    if isinstance(model_info, dict):
        model_name = str(model_info.get("name") or "")
    if not model_name:
        # Fallback to the model slug if the dict form isn't populated.
        model_name = str(config.get("whisper_model") or "")
    return backend, model_name


def _decode_input_stamp(path: str) -> InputStamp | None:
    try:
        return input_stamp(os.stat(path))
    except OSError:
        return None


_NO_RECORDING = (0, 0, 0, 0)


def _publication_stamp(path: str) -> tuple[int, ...] | None:
    """The recording (zeros when it cannot be read) and its containing folder."""
    media = _decode_input_stamp(path)
    try:
        folder = os.stat(os.path.dirname(os.path.abspath(path)))
    except OSError:
        return None
    return (*(media[:4] if media else _NO_RECORDING), folder.st_dev, folder.st_ino)


def _folder_identifies_disk(path: str) -> bool:
    """POSIX reuses device and root inode numbers for the next disk mounted here."""
    return os.name == "nt" or not os.path.ismount(os.path.dirname(os.path.abspath(path)))


def _source_change_kind(path: str, expected: tuple[int, ...] | None) -> str | None:
    """The closed name of what differs from the publication stamp, for the usage statistics."""
    if expected is None:
        return None

    def read(target: str, *fields: str) -> tuple[int, ...] | OSError:
        try:
            info = os.stat(target)
        except OSError as error:
            return error
        return tuple(getattr(info, field) for field in fields)

    return _classify_source_change(
        expected, read(path, "st_dev", "st_ino", "st_size", "st_mtime_ns"),
        read(os.path.dirname(os.path.abspath(path)), "st_dev", "st_ino"),
    )


def _check_publication(path: str, expected: tuple[int, ...] | None) -> None:
    """Refuse another folder or disk; the recording itself may have moved or changed."""
    if expected is None:
        return
    current = _publication_stamp(path)
    if expected and current is None:
        with suppress(OSError):
            stat_when_ready(os.path.dirname(os.path.abspath(path)))
            current = _publication_stamp(path)
    if not expected or current is None:
        raise _PublicationChanged(unverified=True, change=_source_change_kind(path, expected))
    if current[-2:] != expected[-2:] or (current != expected and not _folder_identifies_disk(path)):
        raise _PublicationChanged(unverified=False, change=_source_change_kind(path, expected))


def _source_change(task: TranscriptionTask) -> str:
    """What to tell about a recording that is not the one this run decoded."""
    expected = getattr(task, "publication_stamp", None)
    current = _publication_stamp(task.file_path) if expected else None
    if not expected or current is None or current == expected:
        return ""
    if current[:4] == _NO_RECORDING:
        return "The recording was moved, renamed or deleted during the transcription."
    sample = getattr(task, "run_source_sample", "")
    same_file = (current[0], current[2]) == (expected[0], expected[2]) and (
        current[1] == expected[1] or not keeps_file_identity(task.file_path))
    if same_file and sample and input_sample(task.file_path) == sample:
        return ""  # only its write time (a sync program, a mark of the web) or an ID its volume does not keep
    return "The recording was changed during the transcription; the text is from before that change."


def _guard_publication(
    task: TranscriptionTask, segments: list[dict[str, Any]], language: str,
    chapters: list[dict[str, Any]] | None = None,
) -> None:
    """A different disk can reuse the same mount point while the decoder runs."""
    try:
        _check_publication(task.file_path, getattr(task, "publication_stamp", None))
    except _PublicationChanged as error:
        # Never associate the recovered words with the replacement recording.
        kept = _keep_output_recovery("", segments, language, chapters, str(error))
        raise _OutputRecoveryError(str(error), kept, segments) from error


def _start_checkpoint_digest(task: TranscriptionTask, st: os.stat_result) -> None:
    path = task.file_path
    if st.st_size <= media_audio._FULL_DIGEST_LIMIT:
        # The run sample already covered every byte in this format.
        try:
            if input_stamp(os.stat(path)) == input_stamp(st):
                task.checkpoint_digest = task.run_source_sample
        except OSError:
            pass
        return

    def stopped() -> bool:
        return task.checkpoint_reader is not reader or getattr(task, "cancelled", False)

    def collect() -> None:
        try:
            digest = _checkpoint.source_digest(path, st, stopped)
            if digest and input_stamp(os.stat(path)) == input_stamp(st) and not stopped():
                task.checkpoint_digest = digest
        except Exception:
            pass  # Optional evidence must never interrupt transcription.

    reader = threading.Thread(target=collect, daemon=True)
    task.checkpoint_reader = reader
    try:
        reader.start()
    except RuntimeError:
        task.checkpoint_reader = None


def _note_run_identity(task: "TranscriptionTask", *, observed: os.stat_result | None = None,
                       completed: bool = False) -> None:
    """Record the identity of the media this run starts on for its checkpoints.

    A task owns its observation. In particular, clips never delete a
    whole-file checkpoint, so process-wide entries would outlive each upload.
    """
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        _preload_mac_export(task.output_formats or config.get("output_formats"))
    identity = _checkpoint.note_source_identity(task.file_path, observed=observed, cache=False)
    try:
        task.checkpoint_source_stat = identity
        task.checkpoint_reader = None
        task.checkpoint_digest = _checkpoint.cached_digest(task.file_path, identity) if identity else ""
        small = identity is not None and identity.st_size <= media_audio._FULL_DIGEST_LIMIT
        task.run_source_sample = (small and task.checkpoint_digest) or input_sample(task.file_path)
        if not completed and not task.checkpoint_digest and identity is not None and _clip_timestamps_arg(task) is None:
            _start_checkpoint_digest(task, identity)
        task.run_source_head = input_head(task.file_path, identity.st_size) if identity is not None else ""
        task.identity_noted = True
        if identity is not None and str(task.file_path).lower().endswith(".wav"):
            try:
                from . import live_sidecar

                live_sidecar.prefetch(task, identity)
            except Exception:
                logger.warning("Could not prepare Live speaker labels")
        task.publication_stamp = _publication_stamp(task.file_path)
        if task.publication_stamp is None and identity is not None:
            # We saw the recording but could not verify its output directory.
            # Never treat that as permission to publish on a later mount.
            task.publication_stamp = ()
    except AttributeError:
        pass


def _protect_existing_checkpoint(
    task: "TranscriptionTask", log_cb: Callable[[str], None] | None
) -> None:
    """Keep an earlier run's checkpoint aside before a fresh whole-file run.

    A fresh run may supersede the checkpoint it saw at startup, never a
    newer one. A new job added for a path whose
    media was replaced meanwhile never passes ``resume_transcription``'s
    check, so this runs at the start of every fresh route. Only the media
    identity is judged: a checkpoint that is unreadable or not verified to
    belong to the media now at the path is kept aside (with its text copy);
    one for the same unchanged media stays until the first successful save,
    which keeps an independent copy before replacing it. Clipped runs never touch
    the checkpoint and are skipped. A failure to keep it aside propagates and
    stops the task.
    """
    task.checkpoint_guard = ("", b"")
    task.keep_previous_checkpoint = False
    if _clip_timestamps_arg(task) is not None or getattr(task, "retry_output_id", ""):
        return
    if not _checkpoint.has_checkpoint(task.file_path):
        return
    data = _checkpoint.load_offered_checkpoint(task.file_path, getattr(task, "resume_offer_token", ""))
    if data is not None:
        task.checkpoint_guard = _checkpoint.checkpoint_guard(data)
    if getattr(task, "preserve_existing_run", False):
        kept = _keep_checkpoint_aside(task, "starting a separate run", log_cb)
        log(f"Kept the earlier checkpoint aside ({kept}) before starting fresh.", log_cb)
        return
    if data is None:
        reason = "the saved checkpoint file is unreadable"
    else:
        reason = _checkpoint.media_identity_problem(data) or _checkpoint_track_problem(task, data)
        if not reason:
            task.keep_previous_checkpoint = True
            return
    kept = _keep_checkpoint_aside(task, reason, log_cb)
    log(
        f"Found an earlier checkpoint that is not for this media ({reason}); "
        f"it is kept aside ({kept}) and the run starts fresh.",
        log_cb,
    )


def _preserves_earlier_run(task: TranscriptionTask) -> bool:
    return bool(getattr(task, "preserve_existing_run", False) or getattr(task, "retry_output_id", ""))


def _clear_finished_checkpoint(task: TranscriptionTask, *, resumed: bool = False) -> None:
    """Retire only what this run saved or explicitly consumed on resume."""
    receipt = getattr(task, "published_checkpoint_id", "") or getattr(task, "resume_checkpoint_id", "")
    legacy = b""
    if resumed and not receipt:
        receipt, legacy = getattr(task, "checkpoint_guard", None) or ("", b"")
        receipt = receipt or getattr(task, "resume_from_checkpoint", "")
    if receipt or legacy:
        _checkpoint.delete_checkpoint(task.file_path, expected_resume_id=receipt, expected_legacy=legacy)
    elif owner := getattr(task, "run_id", ""):
        _checkpoint.delete_checkpoint(task.file_path, expected_owner=owner)


def _checkpoint_track_problem(task: TranscriptionTask, data: dict[str, Any]) -> str:
    repair_name = getattr(task, "repair_name", None)
    if data.get("repair_name") != repair_name:
        return "the audio repair copy has changed since the checkpoint"
    if repair_name:
        path = media_audio.repair_input(_checkpoint.partials_dir(), repair_name)
        try:
            identity = list(media_audio.repair_identity(path)) if path else None
        except OSError:
            identity = None
        if identity is None or data.get("repair_identity") != identity:
            return "the audio repair copy has changed since the checkpoint"
    saved = data.get("audio_track")
    if saved is not None and media_audio.audio_ordinal(saved) is None:
        return "the saved audio track is invalid"
    if saved != getattr(task, "audio_track", None):
        return "the audio track has changed since the checkpoint"
    return ""


def _choose_default_track(
    task: TranscriptionTask, log_cb: Callable[[str], None] | None,
) -> tuple[str, tuple[int, ...], float] | None:
    if getattr(task, "audio_track", None) is None and not getattr(task, "repair_name", None):
        try:
            path = task.file_path
            # FFprobe's absolute name can resolve ".." differently from the
            # decoder on a path through a symlink. Only reuse identical names.
            exact = os.path.normcase(path) == os.path.normcase(os.path.abspath(path))
            stamp = media_audio.probe_stamp(path) if exact else None
            task.audio_track, duration = media_audio.track_and_duration(path)
            if duration and stamp and keeps_file_identity(path):
                return path, stamp, duration
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if is_memory_os_error(error):
                raise
            logger.warning("Could not read the audio tracks: %s", type(error).__name__)
            log("Note: could not read the audio tracks of this file; using the first one.", log_cb)
    return None


def _audio_input(task: TranscriptionTask) -> str:
    return getattr(task, "_prepared_audio", None) or task.file_path


_CHANGED_IN_PREPARATION = "The recording changed during audio preparation. Start a new transcription."
_SELECTION_CHANGED = "The selected recording changed. Choose it again."


def _source_before_processing(task: TranscriptionTask) -> os.stat_result | None:
    """Use the run's observation if available, including across model loading."""
    if not getattr(task, "run_source_sample", ""):
        task.run_source_sample = input_sample(task.file_path)
    observed = getattr(task, "checkpoint_source_stat", None)
    if observed is None:
        observed = getattr(task, "source_identity", None)
    if isinstance(observed, os.stat_result) and observed.st_mtime_ns is not None:
        return observed
    try:
        return os.stat(task.file_path)
    except OSError:
        return None


def _check_processed_source(task: TranscriptionTask, before: os.stat_result | None) -> None:
    # A processor can fall back to the original path. If a new recording
    # now occupies it, do not send it to the decoder under the old job.
    if getattr(task, "repair_name", None) and task._check_post_audio:
        try:
            task._check_post_audio()
        except OSError as error:
            raise RuntimeError("The repaired audio changed. Repair the recording again.") from error
    selected = getattr(task, "source_identity", None)
    has_selection = isinstance(selected, tuple) and len(selected) == 3
    if before is None and not has_selection:
        return
    now = stat_when_ready(task.file_path)

    def is_selection(info: os.stat_result) -> bool:
        if not isinstance(selected, tuple):
            return False
        stamp = (info.st_size, info.st_mtime_ns, info.st_ino)
        # Some shares give a file another ID once it was opened.
        return selected == stamp or selected[:2] == stamp[:2] and not keeps_file_identity(task.file_path)

    moved = has_selection and not is_selection(now)
    # The sample is of the start of the run: it speaks for the selection when that was the same then.
    if moved and (before is None or not is_selection(before)):
        raise RuntimeError(_SELECTION_CHANGED)
    if before is None:
        return
    old, new = input_stamp(before), input_stamp(now)
    if not same_input(old, new, getattr(task, "run_source_sample", ""), lambda: input_sample(task.file_path)):
        growing = input_growing(old, new, getattr(task, "run_source_head", ""), task.file_path)
        raise RuntimeError(SOURCE_GROWING if growing else
                           _SELECTION_CHANGED if moved else _CHANGED_IN_PREPARATION)


class _RepairChanged(RuntimeError):
    """The repair selected for this run no longer matches the prepared audio."""


def _prepare_task_input(task: TranscriptionTask, stack: ExitStack) -> bool:
    from core.paths import track_audio_readers

    track_audio_readers(stack)
    stack.callback(media_audio.drop_decoded_copies)
    token = media_audio.job_cancelled.set(lambda: task.cancelled)
    stack.callback(media_audio.job_cancelled.reset, token)

    def ready(observed: Callable[[], None] | None = None) -> bool:
        # Optional post-processing reopens this file, even when the decoder
        # itself reads a temporary denoised or clipped copy.
        task._check_post_audio = observed or audio_input_guard(_audio_input(task), require_stamp=True)
        stack.callback(setattr, task, "_check_post_audio", None)
        return not task.cancelled

    task._telemetry_input_origin = "original"
    repair_name = getattr(task, "repair_name", None)
    if repair_name:
        path = media_audio.repair_input(_checkpoint.partials_dir(), repair_name)
        if path is None:
            raise FileNotFoundError("The repaired audio copy is missing.")
        task._telemetry_input_origin = "repaired"
        _checkpoint.retain_repair(path, stack)
        # Pin the observation before sampling. Otherwise a rewrite between
        # the stamp and the first read could become the trusted input.
        check_repair = audio_input_guard(str(path), require_stamp=True, repair=True)
        current = media_audio.repair_identity(path)
        selected = getattr(task, "repair_identity", None)
        digest = getattr(task, "repair_digest", "")
        if selected and media_audio.recording_changed(path, selected, current, digest):
            raise _RepairChanged("The repaired audio changed. Repair the recording again.")
        try:
            check_repair()
        except OSError as error:
            raise _RepairChanged("The repaired audio changed. Repair the recording again.") from error
        task.repair_identity = current
        task._prepared_audio = str(path)
        stack.callback(setattr, task, "_prepared_audio", None)
        return ready(check_repair)
    ordinal = getattr(task, "audio_track", None)
    if ordinal is None:
        if not task._audio_delay:
            delay = media_audio.audio_delay(task.file_path)
            if delay is None:
                logger.warning("The start time of the audio track is unknown; assuming it starts with the media")
            elif delay > _speech_collect.SILENCE_MAX:
                logger.warning("The audio starts after %.0f hours; its times count from the first sound", delay / 3600)
            elif delay >= media_audio.AUDIO_DELAY_MIN:
                task._audio_delay = delay
        if not task._audio_delay:
            return ready()
        # The copy begins with silence, so every later step counts from the start
        # of the media. No track is recorded: players need no selection here.
        ordinal = 0
    _clue_phase(task, "worker.prepare")
    try:
        path = media_audio.prepare_audio_track(
            task.file_path, ordinal, _checkpoint.scratch_dir(), lambda: task.cancelled,
        )
    except media_audio.AudioPreparationCancelled:
        return False
    except OSError as error:
        if getattr(task, "audio_track", None) is not None:
            raise  # the file itself would give another track
        # No room for the silence: the decoder puts it in while it reads the file.
        logger.warning("Could not prepare the late audio track; reading the file itself: %s", error)
        return ready()
    task._telemetry_input_origin = "slice"  # the chosen audio track, extracted to a temporary file
    task._prepared_audio = str(path)
    stack.callback(setattr, task, "_prepared_audio", None)
    stack.callback(_remove_quietly, str(path))
    return ready()


def _write_periodic_checkpoint(
    task: "TranscriptionTask",
    segments_data: list[dict[str, Any]],
    last_end_time: float,
    detected_language: str,
    language_probability: float,
    log_cb: Callable[[str], None] | None,
    *,
    periodic: bool = False,
    transcription_completed: bool = False,
) -> None:
    """Persist a partial checkpoint; never raises — logs and moves on.

    The periodic writer must not interrupt transcription on any error:
    a full disk or a permissions glitch should not kill a 2-hour run.
    ``periodic=True`` (the in-loop timer) is skipped once
    ``_CHECKPOINT_MAX_CONSECUTIVE_FAILURES`` writes in a row have failed, so
    a permanently stuck target does not stall every few segments; the
    cancel and final writes still try.
    """
    if getattr(task, "separate_channels", False):
        return  # Even a rescue retry must never offer one side as a mono transcript.
    if periodic and task.checkpoint_failures >= _CHECKPOINT_MAX_CONSECUTIVE_FAILURES:
        return
    if not getattr(task, "identity_noted", False):
        # Last line of defence at the single place that writes checkpoints:
        # a route that never noted its media still must not inherit the
        # identity of an earlier run on this path. Late, but never stale.
        _note_run_identity(task)
    backend, model_name = _current_backend_and_model()
    whisper_task = _translate.normalise_task(getattr(task, "whisper_task", None))
    try:
        import uuid

        resume_id = uuid.uuid4().hex
        selected = getattr(task, "resume_from_checkpoint", "")
        guard = getattr(task, "checkpoint_guard", None)
        previous, legacy = guard or ("", b"")
        receipt = (getattr(task, "published_checkpoint_id", "") or
                   getattr(task, "resume_checkpoint_id", "") or selected or previous)
        published: list[str] = []
        _checkpoint.write_checkpoint(
            task.file_path,
            source_identity=getattr(task, "checkpoint_source_stat", None),
            source_sample=getattr(task, "checkpoint_digest", ""),
            backend=backend,
            model_name=model_name,
            language=detected_language or "",
            language_probability=float(language_probability or 0.0),
            cfg_fingerprint=_checkpoint.config_fingerprint(config, whisper_task),
            last_end_time=float(last_end_time),
            segments=segments_data,
            checkpoint_time=time.time(),
            whisper_task=whisper_task,
            transcription_completed=transcription_completed,
            languages=list(mixed_language_pair(task) or ()) or None,
            word_timestamps=effective_word_timestamps(config),
            audio_end=getattr(task, "_audio_end", None),
            audio_delay=getattr(task, "_audio_delay", 0.0),
            vocal_render=getattr(task, "vocal_render", ""),
            timeline="decoder" if _speech_collect.has_own_clock(_audio_input(task)) else "media",
            audio_track=getattr(task, "audio_track", None),
            repair_name=getattr(task, "repair_name", None),
            repair_identity=getattr(task, "repair_identity", None),
            resume_id=resume_id,
            owner_run_id=getattr(task, "run_id", ""),
            protect_foreign=guard is not None or _preserves_earlier_run(task),
            keep_previous=getattr(task, "keep_previous_checkpoint", False),
            requested_language=getattr(task, "language", None) or "",
            expected_resume_id=receipt,
            expected_legacy=legacy if not receipt else b"",
            allow_missing=not selected and not _preserves_earlier_run(task),
            published_receipts=published,
            published_digests=getattr(task, "checkpoint_digests", None),
        )
        # Advance the writer's guard at publication. A transient failure
        # reading the new file may suppress a UI offer but must never make
        # the next write expect the predecessor we just replaced.
        task.published_checkpoint_id = published[0] if published else ""
        task.keep_previous_checkpoint = False
        task.checkpoint_guard = ("", b"")
        # A source without a file ID is saved with only the run owner.
        # Never offer a generated receipt that the writer did not persist.
        resumable = segments_data and (transcription_completed or backend in _checkpoint.PARTIAL_BACKENDS)
        task.resume_checkpoint_id = (
            resume_id if resumable and _checkpoint.has_resume_checkpoint(task.file_path, resume_id) else ""
        )
        task.checkpoint_failures = 0
    except Exception as e:  # noqa: BLE001
        task.checkpoint_failures += 1
        logger.warning("Periodic checkpoint write failed: %s", e)
        log(f"Note: could not write partial checkpoint: {e}", log_cb)
        if task.checkpoint_failures == _CHECKPOINT_MAX_CONSECUTIVE_FAILURES:
            log(
                ("WARN: The disk is full. " if _is_disk_full(e) else "WARN: ")
                + "partial checkpoints disabled for this run after "
                f"{task.checkpoint_failures} consecutive failures; "
                "will try again on cancellation or completion.",
                log_cb,
            )


def _same_finished_text(path: str, source: str, segments: list[dict[str, Any]], language: str) -> bool:
    """Reuse only a readable copy of this exact transcript, before or after corrections."""
    import json

    if not path:
        return False
    try:
        saved = json.loads(Path(path).read_bytes())
        return (isinstance(saved, dict) and saved.get("source_path") == source
                and saved.get("language") == language and saved.get("segments") == _recovery_rows(segments))
    except (OSError, ValueError, RecursionError):
        return False


def _display_cues(rows: list[dict], language: str) -> list[dict]:
    """Only subtitle layout sees private clocks. Never enable karaoke with them."""
    from .subtitle_split import _word_edges

    display = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        words = row.get("_subtitle_words")
        if isinstance(words, list) and words and not row.get("words") and "recognized_text" not in row:
            try:
                lo, hi = row["start"], row["end"]
                bounded = [dict(w, start=max(lo, min(hi, w["start"])), end=max(lo, min(hi, w["end"])))
                           for w in words]
                if (_word_edges(dict(row, words=bounded), row["text"], lo, hi) is not None
                        and bounded[0]["start"] < bounded[-1]["end"]):
                    row = dict(row, words=bounded, start=bounded[0]["start"], end=bounded[-1]["end"])
            except (KeyError, TypeError, ValueError):
                pass  # An old checkpoint without usable alignment still has a complete cue.
        display.append(row)
    cues = subtitle_cues(display, language)
    if cues and "_channel" in cues[0]:
        cues.sort(key=lambda row: (row["start"], row.get("_channel", 0)))
    return [{k: v for k, v in cue.items() if k not in ("words", "_subtitle_words")}
            if "_subtitle_words" in cue else cue for cue in cues]


def _save_partial_subtitles(
    task: "TranscriptionTask",
    segments: list[dict[str, Any]],
    log_cb: Callable[[str], None] | None,
    language: str = "",
    *,
    corrected: bool = False,
) -> str:
    """Keep accepted segments under the first free partial subtitle name.

    ``corrected``: the post steps applied the corrections list to them already.
    Return a diagnostic for the original error only after publication.
    """
    # Even on failure an explicit empty result prevents a legacy directory
    # scan from crediting an earlier partial to this attempt.
    written = _WrittenOutputs()
    task.output_paths = written
    try:
        retry_id = getattr(task, "retry_output_id", "")
        stem = task_output_stem(task.file_path, retry_id)
        if not retry_id and getattr(task, "preserve_existing_run", False):
            from uuid import uuid4

            stem += f".relocated-{task.run_id or uuid4().hex[:16]}"
        path = stem + ".partial.srt"
        _enforce_audio_end(task, segments, log_cb=log_cb)
        try:
            bounded = _segments_for_writer(segments, getattr(task, "_audio_end", None), "srt", source=task.file_path)
        except _TimingBoundsError as error:
            kept = _keep_timing_recovery(task.file_path, segments, str(error))
            raise _TimingBoundsError(f"{error} Recovery data: {kept}") from error
        final_lines = bounded if corrected else _apply_corrections(bounded, log_cb)
        text = get_writer("srt")(_display_cues(final_lines, language), task.file_path)
        import hashlib
        from .convert import _publish_new_output
        _check_publication(task.file_path, getattr(task, "publication_stamp", None))
        payload = text.encode("utf-8")
        path = _publish_new_output(path, payload)
        written.append(path)
        written.by_format["partial_srt"] = path
        written.digests[path] = hashlib.sha256(payload).digest()
        detail = f"Kept the {len(segments)} finished segment(s) in {path}."
        previous = getattr(task, "_finished_copy", "")
        if previous and getattr(task, "is_server", False):
            # The interruption may come after corrections. A different raw
            # transcript is still valuable, even with a readable partial.
            written.previous_recovery = previous
            try:
                if (payload and Path(path).read_bytes() == payload
                        and _same_finished_text(previous, task.file_path, final_lines, language)):
                    written.previous_recovery = ""
            except OSError:
                pass
    except Exception as e:  # noqa: BLE001
        written.partial_unsaved = bool(segments)
        logger.warning("Could not save the partial subtitles: %s", e)
        detail = f"WARN: could not save the partial subtitles: {e}"
        # Timing errors already carry a recovery path. A separate profile
        # copy can still save paid text when the source drive is full.
        if segments and not isinstance(e, _TimingBoundsError) and not _caused_by_memory_error(e):
            try:
                source = "" if isinstance(e, _PublicationChanged) else task.file_path
                previous = getattr(task, "_finished_copy", "")
                if _same_finished_text(previous, source, segments, language):
                    kept = previous
                else:
                    kept = _keep_output_recovery(source, segments, language, None, "Partial transcript")
                    if previous and os.path.isfile(previous):
                        written.previous_recovery = previous
            except Exception as recovery_error:
                logger.warning("Could not keep partial output recovery: %s", recovery_error)
            else:
                detail = f"Recovery data: {kept}"
                written.partial_unsaved = False
                task._finished_copy = kept
                _tell_kept_text(task)
    try:
        log(detail, log_cb)
    except Exception:
        logger.warning("Could not report partial output status", exc_info=True)
    return detail


def has_resumable_checkpoint(source_path: str) -> bool:
    """Public helper for the UI: is there a partial on disk for this file?

    Only checks existence; the resume path does the full
    backend/model/mtime validation later. The UI uses this just to
    decide whether to surface a "Resume" right-click entry.
    """
    return _checkpoint.has_checkpoint(source_path)


def _indexed_path(path: str, index: int) -> str:
    """Insert a `` (N)`` suffix before the extension for de-duplication.

    ``index <= 0`` returns ``path`` unchanged (the first, normal write).
    Otherwise: ``video.srt`` -> ``video (1).srt`` -> ``video (2).srt`` …
    so a re-run never overwrites a previous output.
    """
    if index <= 0:
        return path
    root, ext = os.path.splitext(path)
    return f"{root} ({index}){ext}"


# Registry-key -> on-disk extension (core.writers.FORMAT_EXTENSIONS, shared
# with core.convert so a transcript and a conversion use the same names).
_FMT_EXTENSIONS: dict[str, str] = dict(FORMAT_EXTENSIONS)


def _smtv_output_path(base: str, lang: str) -> str:
    """Path for the SMTV team file: a fixed, recognisable filename.

    ``<work title> -Transcription in <language> – Translation in
    English.docx`` next to the source media. ``base`` carries the source
    directory + stem; the language name comes from the core-side ISO map
    (falls back to the raw code, or ``...`` when unknown — matching the
    template's own placeholder). Filesystem-illegal characters in the
    language label are stripped so the name is always writable.
    """
    from .writers.smtv_docx_writer import language_name

    directory = os.path.dirname(base)
    stem = os.path.basename(base)
    label = language_name(lang) or "..."
    # Strip characters Windows forbids in filenames from the language
    # label (the stem is reused verbatim from the existing source name,
    # so it is already a legal filename).
    for bad in '<>:"/\\|?*':
        label = label.replace(bad, "")
    label = label.strip() or "..."
    # en-dash (U+2013) matches the template title exactly.
    suffix = f" -Transcription in {label} – Translation in English.docx"
    # A long source name leaves no room for the fixed ending; the ending stays whole.
    stem = shorten_stem(stem + ".docx", name_excess(os.path.join(directory, stem + suffix))).removesuffix(".docx")
    return os.path.join(directory, stem + suffix) if directory else stem + suffix


class _WrittenOutputs(list[str]):
    """Keep successful format identity for in-process consumers, alongside paths."""

    def __init__(self) -> None:
        super().__init__()
        self.by_format: dict[str, str] = {}
        self.pdf_segments: list[dict[str, Any]] = []
        self.digests: dict[str, bytes] = {}
        self.partial_unsaved = False
        self.missing_glyphs = False
        self.previous_recovery = ""
        self.failure: Exception | None = None
        self.errors: list[tuple[str, str]] = []


class _OutputRecoveryError(RuntimeError):
    def __init__(self, message: str, recovery_path: str, segments: list[dict[str, Any]]) -> None:
        if any(str(s.get("text") or "").strip() for s in segments if isinstance(s, dict)):
            message += f" {OPEN_KEPT_TEXT}"
        super().__init__(f"{message} Recovery data: {recovery_path}")
        self.recovery_path = recovery_path


def _is_output_destination_error(error: BaseException | None) -> bool:
    return isinstance(error, OSError) and (
        error.errno in {errno.ENOENT, errno.ENOTDIR, errno.EEXIST, errno.EACCES, errno.EPERM,
                        errno.EROFS, errno.ENOSPC, errno.EDQUOT, errno.ENAMETOOLONG,
                        errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EHOSTDOWN,
                        errno.ESTALE, errno.ENOTCONN, errno.ECONNRESET, errno.ECONNABORTED,
                        errno.ETIMEDOUT}
        # A disconnected Windows share can surface as a generic EINVAL.
        or getattr(error, "winerror", None) in {
            2, 3, 5, 19, 39, 53, 59, 64, 67, 112, 121, 123, 183, 206, 1201, 1231, 1232, 1236, 2250,
        }
    )


def _retry_output_destination(
    task: TranscriptionTask, written: _WrittenOutputs, recovery_path: str,
    segments_data: list[dict[str, Any]], audio_path: str, formats: list[str] | None,
    log_cb: Callable[[str], None] | None, writer_options: dict[str, Any], error: BaseException,
) -> bool:
    # The complete JSON is already verified on disk. An isolated folder and
    # default names avoid reusing the destination and naming template.
    try:
        from .finish_hooks import safe_note_stem

        name = safe_note_stem(Path(audio_path).stem)[:32]
        folder = tempfile.mkdtemp(prefix=f"exports-{name}-", dir=Path(recovery_path).parent)
        retry = _write_outputs_impl(
            os.path.join(folder, "transcript"), segments_data, audio_path, formats,
            **{**writer_options, "template": "{base}.{ext}"},
        )
    except Exception as retry_error:
        logger.warning("Could not export in the recovery folder: %s", retry_error)
        return False
    written.extend(retry)
    written.by_format.update(retry.by_format)
    written.pdf_segments = retry.pdf_segments
    written.digests.update(retry.digests)
    if retry.missing_glyphs:
        written.missing_glyphs = True
        log("WARN: Some PDF characters could not be drawn.", log_cb)
    if retry.failure is not None:
        return False
    written.failure = None
    written.errors.clear()
    from . import output_receipt
    output_receipt.record(getattr(task, "run_id", ""), audio_path, written, written.digests)
    if getattr(task, "_telemetry_recovery", "none") == "none":
        task._telemetry_recovery = "output_relocated"
    if _is_disk_full(error):
        original = os.path.dirname(os.path.abspath(getattr(error, "filename", None) or audio_path))
        log(f"WARN: The disk is full. {original} — Recovered exports saved in {folder} ({len(retry)})", log_cb)
    else:
        log(f"WARN: Could not save some formats at the original destination. Recovered exports saved in {folder}", log_cb)
    return True


def _write_task_outputs(
    task: TranscriptionTask, base: str, segments_data: list[dict[str, Any]], audio_path: str,
    formats: list[str] | None = None, *, log_cb: Callable[[str], None] | None = None, **kwargs: Any,
) -> list[str]:
    written = _publish_task_outputs(task, base, segments_data, audio_path, formats, log_cb=log_cb, **kwargs)
    preview = getattr(task, "speaker_preview", None)
    if preview and written and preview[0] not in written and isinstance(written, _WrittenOutputs):
        from .convert import _copied_output_matches, _retire_unchanged

        try:
            if (not written.failure and any(_copied_output_matches(p, os.lstat(p), written.digests[p])
                                             for p in written if p in written.digests)
                    and _copied_output_matches(*preview)):
                _retire_unchanged(*preview)
        except OSError:
            logger.warning("Keeping the transcript saved before speaker detection")
    if change := _source_change(task):
        task._telemetry_source_change = _source_change_kind(task.file_path, task.publication_stamp)
        log(f"WARN: {change}", log_cb)
    return written


def _publish_task_outputs(
    task: TranscriptionTask, base: str, segments_data: list[dict[str, Any]], audio_path: str,
    formats: list[str] | None = None, *, log_cb: Callable[[str], None] | None = None, **kwargs: Any,
) -> list[str]:
    _check_mac_import()
    _guard_publication(task, segments_data, kwargs.get("lang", ""), kwargs.get("chapters"))
    if getattr(task, "publication_stamp", None):
        kwargs["publication_stamp"] = task.publication_stamp
    ordinal = getattr(task, "audio_track", None)
    if ordinal is not None:
        kwargs["audio_track"] = ordinal
    if getattr(task, "repair_name", None):
        kwargs["audio_repaired"] = True
    if (getattr(task, "resume_from_checkpoint", "") or _preserves_earlier_run(task)
            or getattr(task, "separate_channels", False)):
        kwargs["preserve_existing"] = True
    if getattr(task, "retry_output_id", ""):
        # A custom template can omit the source stem entirely.
        kwargs["template"] = "{base}.{ext}"
    try:
        from .worker_exit import EXIT_FILE_ENV
        options = kwargs
        if os.environ.get(EXIT_FILE_ENV):
            options = dict(kwargs, publication_run=getattr(task, "run_id", ""))
        written = _write_outputs(base, segments_data, audio_path, formats, **options)
    except _OutputRecoveryError as error:
        if not _is_output_destination_error(error.__cause__):
            raise
        recovered = _WrittenOutputs()
        task.output_paths = recovered
        if _retry_output_destination(
            task, recovered, error.recovery_path, segments_data, audio_path, formats, log_cb, kwargs, error.__cause__ or error,
        ):
            return recovered
        raise
    task.output_paths = written
    if getattr(written, "missing_glyphs", False):
        log("WARN: Some PDF characters could not be drawn.", log_cb)
    if isinstance(written, _WrittenOutputs) and written.failure is not None:
        error = written.failure
        message = "Some output writers failed: " + "; ".join(f"{name}: {detail}" for name, detail in written.errors)
        # A clipped run may have no checkpoint. Preserve the entire decoded
        # transcript as well as the successfully published selected formats.
        if not _caused_by_memory_error(error):
            try:
                kept = _keep_output_recovery(
                    audio_path, segments_data, kwargs.get("lang", ""),
                    kwargs.get("chapters"), message,
                )
            except Exception as recovery_error:
                logger.warning("Could not keep completed output recovery: %s", recovery_error)
            else:
                message += f" Recovery data: {kept}"
                if _is_output_destination_error(error) and _retry_output_destination(
                    task, written, kept, segments_data, audio_path,
                    [name for name, _ in written.errors], log_cb, kwargs, error,
                ):
                    return written
        raise RuntimeError(message) from error
    return written


def _caused_by_memory_error(error: BaseException) -> bool:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        if isinstance(current, MemoryError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _write_outputs(
    base: str,
    segments_data: list[dict[str, Any]],
    audio_path: str,
    formats: list[str] | None = None,
    *,
    lang: str = "",
    speaker_count: int = 0,
    chapters: list[dict[str, Any]] | None = None,
    audio_end: float | None = None,
    audio_track: int | None = None,
    audio_repaired: bool = False,
    preserve_existing: bool = False,
    template: str | None = None,
    publication_stamp: tuple[int, ...] | None = None,
    publication_run: str = "",
    channel_receipt: Callable[[str, bytes], None] | None = None,
) -> list[str]:
    """Keep the completed transcript if normal output publication fails.

    Recovery JSON is separate from successful outputs and whole-file resume
    checkpoints, so a clipped run cannot replace another run's partial text.
    The worker still reports the original failure with its OS cause and the
    durable recovery location; a recovery file never makes the task a success.
    """
    try:
        written = _write_outputs_impl(
            base, segments_data, audio_path, formats, lang=lang,
            speaker_count=speaker_count, chapters=chapters, audio_end=audio_end,
            audio_track=audio_track, audio_repaired=audio_repaired,
            preserve_existing=preserve_existing, template=template, publication_stamp=publication_stamp,
            **({"channel_receipt": channel_receipt} if channel_receipt else {}),
        )
        if isinstance(written, _WrittenOutputs) and written.failure is None:
            from . import output_receipt
            output_receipt.record(publication_run, audio_path, written, written.digests)
        return written
    except Exception as error:
        # Per-format failures can wrap the backend's OOM in RuntimeError.
        # Do not allocate another large representation anywhere in that chain.
        if _caused_by_memory_error(error):
            raise
        try:
            source = "" if isinstance(error, _PublicationChanged) else audio_path
            kept = _keep_output_recovery(source, segments_data, lang, chapters, str(error))
        except Exception as recovery_error:
            logger.warning("Could not keep completed output recovery: %s", recovery_error)
            raise error
        raise _OutputRecoveryError(str(error), kept, segments_data) from (error.__cause__ or error)


def _keep_output_recovery(
    source: str, segments: list[dict[str, Any]], language: str,
    chapters: list[dict[str, Any]] | None, reason: str, run: dict[str, Any] | None = None,
    *, raw_receipts: dict[str, bytes] | None = None,
) -> str:
    """Save an independently named JSON transcript; never rotate or remove it."""
    import json
    import uuid
    from .convert import _publish_new_output

    folder = _checkpoint.user_data_dir() / "transcript-recovery"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = folder / f"output-{uuid.uuid4().hex}.output-recovery.json"
    payload = json.dumps({"source_path": source, "segments": _recovery_rows(segments),
                          "language": language, "chapters": chapters or [], "reason": reason,
                          **({"run": run} if run else {})},
                         ensure_ascii=True).encode("utf-8")
    kept = _publish_new_output(str(target), payload)
    # The general publisher tolerates unsupported fsync, but this final check
    # must reject genuine storage errors before advertising the recovery copy.
    # Keep the new artifact even if verification/sync fails; never delete text.
    with open(kept, "r+b") as stream:
        if stream.read() != payload:
            raise OSError("Completed transcript recovery could not be verified")
        _checkpoint._strict_sync(stream)
    if raw_receipts is not None:
        import hashlib

        raw_receipts[kept] = hashlib.sha256(payload).digest()
    return kept


def _keep_finished_text(
    task: TranscriptionTask, segments: list[dict[str, Any]], language: str,
    log_cb: Callable[[str], None] | None,
) -> None:
    """Copy recognised text that no checkpoint holds, until its files are written.

    A checkpoint is keyed to the whole file, so a time range never writes one;
    a whole-file save can fail. The post steps run native code for minutes.
    """
    task._finished_copy = ""
    if not segments or (not getattr(task, "lan_code", "") and _clip_timestamps_arg(task) is None
                        and not task.checkpoint_failures):
        return
    try:
        source = _source_before_processing(task)
        backend, model_name = _current_backend_and_model()
        run = {"clip_start": getattr(task, "clip_start", None), "clip_end": getattr(task, "clip_end", None),
               "source_size": getattr(source, "st_size", None), "source_mtime": getattr(source, "st_mtime", None),
               "audio_track": getattr(task, "audio_track", None), "backend": backend, "model": model_name,
               "whisper_task": _translate.normalise_task(getattr(task, "whisper_task", None))}
        task._finished_copy = _keep_output_recovery(
            task.file_path, segments, language, None, "The output files were not written yet.", run,
            raw_receipts=getattr(task, "raw_receipts", None))
    except Exception as e:  # noqa: BLE001 - the outputs can still be written
        logger.warning("Could not keep the finished text: %s", e)
        log(f"Note: could not keep a copy of the finished text: {e}", log_cb)
    else:
        _tell_kept_text(task)
        log(f"Recognised text kept until the files are written: {task._finished_copy}", log_cb)


def _tell_kept_text(task: TranscriptionTask) -> None:
    """After a crash only the app is left to name the copy."""
    tell = getattr(task, "kept_text_cb", None)
    if tell is None:
        return
    try:
        tell(task._finished_copy)
    except Exception:  # noqa: BLE001 - the copy is on disk and in the log
        logger.warning("Could not report the copy of the finished text", exc_info=True)


def _drop_finished_text(task: TranscriptionTask) -> None:
    """The text now has another durable home (its files or a checkpoint)."""
    if getattr(getattr(task, "output_paths", None), "previous_recovery", ""):
        return
    if task._finished_copy:
        _remove_quietly(task._finished_copy)
        task._finished_copy = ""
        _tell_kept_text(task)


def _keep_interrupted_text(
    task: TranscriptionTask, segments: list[dict[str, Any]], language: str,
    log_cb: Callable[[str], None] | None,
    *, clipped: bool = False, corrected: bool = False,
) -> None:
    """Leave a readable prefix when a whole-file checkpoint cannot help."""
    if not segments:
        return
    if getattr(task, "speaker_preview", None):
        return
    if not clipped and not task.checkpoint_failures and not getattr(task, "is_server", False):
        _drop_finished_text(task)
        return
    _save_partial_subtitles(task, segments, log_cb, language, corrected=corrected)
    if task.output_paths:
        _drop_finished_text(task)


def _output_claim_path(path: str) -> str:
    """Reserve a name without leaving a public file to replace or unlink."""
    from .paths import output_claim_path
    return output_claim_path(path)


def _write_outputs_impl(
    base: str,
    segments_data: list[dict[str, Any]],
    audio_path: str,
    formats: list[str] | None = None,
    *,
    lang: str = "",
    speaker_count: int = 0,
    chapters: list[dict[str, Any]] | None = None,
    audio_end: float | None = None,
    audio_track: int | None = None,
    audio_repaired: bool = False,
    template: str | None = None,
    preserve_existing: bool = False,
    publication_stamp: tuple[int, ...] | None = None,
    channel_receipt: Callable[[str, bytes], None] | None = None,
) -> _WrittenOutputs:
    """Write each requested format atomically.

    Each writer stages the payload privately. Indexed outputs are installed
    exclusively so even a file restored during rendering survives.

    When *chapters* is non-empty the auto-chapter sidecar is written as
    part of the same set and shares the outputs' one collision index
    (``name (1).chapters.json`` next to ``name (1).srt``). The
    transcript viewer derives the sidecar path from the JSON it opened,
    so without the shared index a re-run's chapters were invisible from
    the newly indexed transcript (and its sidecar overwrote the previous
    run's file at the un-indexed name).

    Text formats produce UTF-8 bytes without newline translation;
    binary formats (``docx``) use the unchanged payload from
    ``get_binary_writer``. Only an owned staging file is cleaned up.

    The final path is composed by expanding the
    ``output_filename_template`` config key (default ``"{base}.{ext}"``).
    """
    import datetime

    export_date = datetime.date.today().isoformat()
    template = template or str(config.get("output_filename_template") or "{base}.{ext}")
    written = _WrittenOutputs()
    timing_recovery: str | None = None
    write_errors: list[tuple[str, str]] = []
    last_write_error: Exception | None = None
    allocation_error: Exception | None = None
    available = supported_formats()
    # Not list()-ed: a malformed override must reach the TypeError guard
    # below instead of raising here, so the value stays typed as Any.
    fmts: Any = formats or config.get("output_formats") or ["srt", "json"]
    if isinstance(fmts, list) and fmts:
        fmts = distribution.filter_output_formats(fmts) or ["srt", "json"]
    # Catch the "user asked for formats but every name we got is
    # unknown" case up front — otherwise the function silently
    # returns [] and the caller reports "Done in 0.02s, Wrote 0
    # output file(s)". Treat it as a hard error so the user knows
    # their config is broken.
    #
    # F5 class at the consumption point: a raw-JSON project override (or a
    # hand-edited app config) can make this a non-iterable (``5`` /
    # ``true``) or hold unhashable members (``[["srt"]]``), so the registry
    # membership test below would raise a raw ``TypeError`` after the
    # transcription already ran instead of the module's clear per-file
    # error. _apply_runtime_overrides' coercion table deliberately covers
    # only scalar keys, so the guard lives here, where the value is
    # actually used; a task-provided formats list is never reinterpreted.
    try:
        # dict.fromkeys: a format listed twice is written once.
        requested_known: list[str] = list(dict.fromkeys(f for f in fmts if f in available))
    except TypeError as e:
        raise RuntimeError(
            f"Invalid 'output_formats' value: {fmts!r} "
            f"(expected a list of format names): {e}"
        ) from e
    if fmts and not requested_known:
        raise RuntimeError(
            f"None of the requested output formats are known: "
            f"{fmts!r}. Supported: {sorted(available)!r}."
        )
    # Render every requested format's path up front, then pick ONE
    # shared index so re-running a transcription never overwrites the
    # previous output: name.srt + name.json become name (1).srt +
    # name (1).json together (a consistent set, not mismatched indices).
    planned: list[tuple[str, str]] = []
    # The fixed name is kept when free and published exclusively below; an
    # existing export moves the new one to a claimed ".resumed" name.
    smtv_moved = False
    for fmt_name in requested_known:
        if fmt_name not in available:
            continue
        # Map the registry key to the on-disk extension. Most formats
        # use their own name; a couple need an override so the file is
        # one a downstream tool can actually open. ``json`` already used
        # this; ``smtv_docx`` MUST become ``.docx`` (a ".smtv_docx" file
        # is not a Word document).
        ext = _FMT_EXTENSIONS.get(fmt_name, fmt_name)
        if fmt_name == "smtv_docx":
            # The transcription team's file uses a fixed, recognisable
            # name rather than the user's output_filename_template, so
            # it never collides with a normal ".docx" export.
            rendered = _smtv_output_path(base, lang)
            if preserve_existing and os.path.lexists(rendered):
                # A resumed failed job never replaces an export another attempt
                # published; when the exact name is free it keeps that name.
                root, extension = os.path.splitext(rendered)
                rendered = f"{root}.resumed{extension}"
                smtv_moved = True
        else:
            rendered = _render_filename_template(
                template, base=base, ext=ext, lang=lang, speaker_count=speaker_count,
                date=export_date,
            )
        planned.append((fmt_name, rendered))
    # Two formats can share an extension (txt and express_scribe both
    # write .txt): the one whose key is not its extension is written as
    # "name.<format>.txt" (after the shared index: "name (1).express_scribe.txt")
    # so neither overwrites the other, whatever order they were listed in.
    seen_paths: set[str] = set()
    tagged: set[str] = set()
    for fmt_name, rendered in sorted(
        planned, key=lambda fp: _FMT_EXTENSIONS.get(fp[0], fp[0]) != fp[0]
    ):
        key = os.path.normcase(rendered)
        if key in seen_paths:
            tagged.add(fmt_name)
        seen_paths.add(key)

    # A source name can be so long that " (1)" or a longer extension no longer
    # fits. The whole set loses the same characters, so it keeps one stem.
    cut = 0

    def _final_path(fmt_name: str, rendered: str, index: int) -> str:
        path = _indexed_path(shorten_stem(rendered, cut), index)
        if fmt_name in tagged:
            root, ext = os.path.splitext(path)
            path = f"{root}.{fmt_name}{ext}"
        return path

    # smtv_docx is excluded from the shared index: it is a fixed,
    # recognisable filename (see _smtv_output_path), not part of the
    # re-run-safety numbering the other formats share. Including it here
    # was a real bug -- an unrelated pre-existing .srt/.json from an
    # earlier run bumped the shared index, so a transcription's SMTV
    # file could get an unexpected " (1)" suffix on its very first write,
    # even though no smtv_docx file had ever been written for this
    # source before. The team relies on the exact fixed name to find it.
    indexed_planned = [
        (f, p) for f, p in planned if f != "smtv_docx" or smtv_moved
    ]
    # A chapter sidecar belongs to the same numbered set as the transcript
    # outputs, so it takes part in the collision probe too: a re-run must
    # not leave its chapters at the previous run's name while the
    # transcripts move to " (1)".
    if chapters and _positive_duration(audio_end) is not None:
        try:
            chapters = _segments_for_writer(chapters, audio_end, "json", source=audio_path)
        except _TimingBoundsError as error:
            kept = _keep_timing_recovery(audio_path, chapters, str(error))
            logger.warning("Automatic chapter timing could not be represented; recovery data: %s", kept)
            chapters = []
    want_sidecar = bool(chapters)
    json_name = dict(planned).get("json")
    if want_sidecar and json_name is None:
        json_name = _render_filename_template(
            template, base=base, ext="json", lang=lang, speaker_count=speaker_count,
            date=export_date,
        )
    # Hold private claims until the whole set is finished. Public paths are
    # never used for cleanup, even when another format forces an index retry.
    from .convert import OutputClaim, reclaim_output_name

    claimed: dict[str, OutputClaim] = {}
    claim_permission_failures = 0

    def _claim(path: str) -> bool:
        """Claim exclusively; retry collisions and one transient access denial."""
        nonlocal claim_permission_failures
        out_dir = os.path.dirname(path)
        if out_dir and not os.path.isdir(out_dir):
            try:
                os.makedirs(out_dir, exist_ok=True)
            except OSError as exc:
                # An existing file in the parent path is not a collision
                # with the final output name; changing its index cannot help.
                raise RuntimeError("Could not create the output directory.") from exc
        marker = _output_claim_path(path)
        try:
            try:
                fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                # An export that crashed here must not block its name for good.
                if not reclaim_output_name(marker):
                    return False
                fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        except PermissionError as exc:
            # Windows can deny an existing destination rather than report
            # EEXIST. Never publish to a name we failed to claim. One retry
            # also permits a transient scanner denial on an absent name.
            if os.path.lexists(marker) or os.path.lexists(path):
                return False
            claim_permission_failures += 1
            if claim_permission_failures < 2:
                return False
            raise RuntimeError("Could not create an output file.") from exc
        except OSError as exc:
            # Changing the collision index cannot fix a full disk or an
            # invalid destination. Keep the OS identity for failure clues.
            raise RuntimeError("Could not create an output file.") from exc
        claimed[path] = claim = OutputClaim(marker, fd)
        claim.record_owner()
        return not os.path.lexists(path)

    def _release(path: str) -> None:
        if claim := claimed.pop(path, None):
            try:
                if publication_stamp is not None:
                    parent = os.stat(os.path.dirname(os.path.abspath(audio_path)))
                    if publication_stamp[-2:] != (parent.st_dev, parent.st_ino):
                        return
                claim.release()
            except OSError:
                pass
            finally:
                claim.close()

    def check_destination() -> None:
        _check_publication(audio_path, publication_stamp)

    try:
        index = 0
        while True:
            cut = 0
            cut = max((name_excess(_final_path(f, p, index)) for f, p in indexed_planned), default=0)
            # The chapter file alone never renames the transcripts: a player finds
            # subtitles by the media's own name.
            if cut and want_sidecar and json_name is not None:
                sidecar_path = os.path.splitext(_final_path("json", json_name, index))[0] + ".chapters.json"
                cut += name_excess(sidecar_path)
            candidates = [_final_path(f, p, index) for f, p in indexed_planned]
            json_path = sidecar_path = ""
            if json_name is not None:
                # Match the viewer: only the final suffix changes, even
                # when {ext} also appears in a directory or file stem.
                json_path = _final_path("json", json_name, index)
                sidecar_path = os.path.splitext(json_path)[0] + ".chapters.json"
                # Reserve the pair even if only one half will be published.
                # A later export with disjoint formats must skip this index.
                if json_path not in candidates:
                    candidates.append(json_path)
                candidates.append(sidecar_path)
            taken = False
            for cand in candidates:
                if not _claim(cand):
                    taken = True
                    break
            if not taken:
                break
            for cand in candidates:
                _release(cand)
            if index >= 10000:
                raise RuntimeError(
                    "Could not claim a free output file name next to "
                    f"{base!r}; nothing was written."
                )
            index += 1

        import hashlib
        from .convert import _copied_output_matches

        owned: dict[str, os.stat_result] = {}
        digests: dict[str, bytes] = {}

        def still_ours(path: str) -> bool:
            try:
                return _copied_output_matches(path, owned[path], digests[path])
            except OSError:
                return False

        def replaceable_document(path: str) -> tuple[os.stat_result, bytes] | None:
            """Only the window holding the claim may update a pre-existing document."""
            import stat

            if _claim(path) or path not in claimed:
                return None
            try:
                before = os.lstat(path)
                if stat.S_ISREG(before.st_mode):
                    with open(path, "rb") as stream:
                        return before, hashlib.file_digest(stream, "sha256").digest()
            except OSError:
                pass  # Leave an unreadable original alone.
            return None

        for fmt_name, rendered in planned:
            path = (
                rendered if fmt_name == "smtv_docx" and not smtv_moved
                else _final_path(fmt_name, rendered, index)
            )
            # A stale staging name can alias another transcript. Allocate
            # exclusively, and only clean up a file this call created.
            part_path: str | None = None
            previous = None
            try:
                try:
                    format_segments = _segments_for_writer(segments_data, audio_end, fmt_name, source=audio_path)
                    if fmt_name in {"srt", "vtt", "ass"}:
                        format_segments = _display_cues(format_segments, lang)
                except _TimingBoundsError as error:
                    if timing_recovery is None:
                        timing_recovery = _keep_timing_recovery(audio_path, segments_data, str(error))
                    raise _TimingBoundsError(f"{error} Recovery data: {timing_recovery}") from error
                # Directory preparation belongs to this format's error
                # boundary, so a failure keeps its original OS cause and
                # cannot prevent another format from being saved.
                out_dir = os.path.dirname(path)
                if out_dir and not os.path.isdir(out_dir):
                    os.makedirs(out_dir, exist_ok=True)
                if fmt_name == "smtv_docx":
                    # Special case: the SMTV writer needs the detected
                    # language + work title beyond the frozen 2-arg writer
                    # contract, so call it directly (the registry's 2-arg
                    # adapter raises). work_title = source stem; language =
                    # the ISO code threaded in via ``lang``.
                    from .writers import smtv_docx_writer
                    if not smtv_moved and not preserve_existing:
                        previous = replaceable_document(path)
                    payload = smtv_docx_writer.write_bytes(
                        format_segments,
                        audio_path,
                        language=lang,
                        work_title=os.path.basename(base),
                    )
                elif is_binary(fmt_name):
                    payload = get_binary_writer(fmt_name)(format_segments, audio_path)
                else:
                    if fmt_name == "json" and (audio_track is not None or audio_repaired):
                        format_segments = [dict(segment, audio_track=audio_track, audio_repaired=audio_repaired)
                                           for segment in format_segments]
                    payload = get_writer(fmt_name)(format_segments, audio_path).encode("utf-8")
                from .convert import (_install_new_output, _publish_staged_output, _remove_staging, _settled,
                                      _stage_output)
                check_destination()
                part_path = _stage_output(path, payload)
                check_destination()
                if fmt_name == "json" and os.path.lexists(sidecar_path):
                    raise FileExistsError(errno.EEXIST, "Chapters appeared during export", sidecar_path)
                if fmt_name == "smtv_docx" and not smtv_moved:
                    from .writers import smtv_docx_writer

                    # The name may have been taken while the writer rendered.
                    # Only an exclusive publication can preserve that export.
                    try:
                        moved = _install_new_output(part_path, path, ownership=owned)
                    except FileExistsError:
                        moved = True
                        if preserve_existing:
                            root, extension = os.path.splitext(path)
                            path = _publish_staged_output(part_path, f"{root}.resumed{extension}", ownership=owned)
                        elif (previous is not None
                              and smtv_docx_writer.same_source(path, audio_path, payload)
                              and _copied_output_matches(path, *previous)):
                            # The claim coordinates app windows. An external editor
                            # can still win the final check-to-replace interval.
                            staged = os.stat(part_path, follow_symlinks=False)
                            os.replace(part_path, path)
                            owned[path] = _settled(path, staged)
                        else:
                            # Reuse an identical export without writing to it.
                            try:
                                stamp = os.stat(path, follow_symlinks=False)
                                identical = (os.path.getsize(path) == len(payload)
                                             and Path(path).read_bytes() == payload)
                                if identical:
                                    owned[path] = stamp
                                    moved = False
                            except OSError:
                                identical = False
                            if not identical:
                                path = _publish_staged_output(part_path, path, ownership=owned)
                    digests[path] = hashlib.sha256(payload).digest()
                    if not moved:
                        _remove_staging(part_path)
                else:
                    digests[path] = hashlib.sha256(payload).digest()
                    if not _install_new_output(part_path, path, ownership=owned):
                        _remove_staging(part_path)
            except _PublicationChanged:
                # A staging name on the replacement volume is not ours.
                raise
            except Exception as e:  # noqa: BLE001
                if part_path is not None:
                    try:
                        os.unlink(part_path)
                    except OSError:
                        pass
                # Isolate per-format failures: one broken writer (a missing
                # optional dependency, or a single format's encoding bug) must
                # NOT discard the formats that wrote fine. Each format is
                # published independently, so there's nothing to roll back — log and move
                # on to the next format.
                logger.warning("output format %r failed: %s", fmt_name, e)
                write_errors.append((fmt_name, str(e)))
                last_write_error = e
                if allocation_error is None and _caused_by_memory_error(e):
                    allocation_error = e
                continue
            if channel_receipt:
                if not still_ours(path):
                    raise OSError("The channel transcript changed during export.")
                channel_receipt(path, digests[path])
            written.append(path)
            written.by_format[fmt_name] = path
            if requested_known == ["pdf"]:
                written.pdf_segments = format_segments
            written.missing_glyphs |= getattr(payload, "missing_glyphs", False)
            written.digests[path] = digests.get(path) or hashlib.sha256(payload).digest()

        # Auto-chapter sidecar: same set, same index. A sidecar failure is
        # non-fatal (chapters are an optional extra, never worth failing the
        # transcript over) — _write_chapter_sidecar returns None on error.
        def partner_unchanged() -> bool:
            if "json" not in requested_known:
                return not os.path.lexists(json_path)
            return json_path in owned and still_ours(json_path)

        written_sidecar = None
        if written and want_sidecar and sidecar_path and partner_unchanged():
            check_destination()
            written_sidecar = _write_chapter_sidecar(
                sidecar_path, chapters or [], can_publish=partner_unchanged,
                ownership=owned, digests=digests,
            )
        # A restore can displace any indexed format while later writers run.
        # Use the private staging identity, never a first stat of the public name.
        for name, result in list(written.by_format.items()):
            if result in owned and not still_ours(result):
                written.remove(written.by_format.pop(name))
                written.digests.pop(result, None)
                last_write_error = FileExistsError(errno.EEXIST, "Transcript changed during export", result)
                write_errors.append((name, str(last_write_error)))
                if name == "json":
                    written_sidecar = None
        # The viewer reads chapters by stem even on a JSON-only request.
        # A late restore may have won the sidecar name or changed our file
        # in place. Recover the transcript away from that unrelated title.
        if written_sidecar and (written_sidecar not in owned or not still_ours(written_sidecar)):
            written_sidecar = None
        if written_sidecar and "json" not in requested_known and not partner_unchanged():
            written_sidecar = None
        if "json" in written.by_format and not written_sidecar and os.path.lexists(sidecar_path):
            written.remove(written.by_format.pop("json"))
            last_write_error = FileExistsError(errno.EEXIST, "Chapters changed during export", sidecar_path)
            write_errors.append(("json", str(last_write_error)))
        if written_sidecar:
            written.append(written_sidecar)
            if written_sidecar in digests:
                written.digests[written_sidecar] = digests[written_sidecar]
        if planned and not written:
            last_format, last_detail = write_errors[-1]
            raise RuntimeError(
                f"All output writers failed; last error: {last_format}: {last_detail}"
            ) from (allocation_error if allocation_error is not None else last_write_error)
        written.errors = write_errors
        written.failure = allocation_error if allocation_error is not None else last_write_error
        return written
    finally:
        for leftover in list(claimed):
            _release(leftover)


_ALT_BACKEND_LOCK = threading.Lock()
_DEFAULT_BACKEND_LOCK = threading.Lock()


def _deep_merge_dict(dest: dict[str, Any], src: dict[str, Any]) -> None:
    """Recursively merge ``src`` into ``dest`` in place.

    Unlike ``dict.update``, nested dicts are walked depth-first so a
    user override of `{"model": {"name": "tiny"}}` keeps any other
    keys under ``model`` (e.g. ``url``, ``md5``) intact.
    """
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dest.get(k), dict):
            _deep_merge_dict(dest[k], v)
        else:
            dest[k] = v


def _new_alt_backend(name: str) -> Any:
    from .live_model import LIVE_MAIN_ENV

    if name == "whisper_cpp":
        import json
        from .backends.whisper_cpp import WhisperCppBackend, model_path_for_load

        path = model_path_for_load(str(config.get("hub_folder") or ""))
        if os.environ.get(LIVE_MAIN_ENV) and os.environ[LIVE_MAIN_ENV] != json.dumps([name, os.path.normcase(str(path))]):
            raise RuntimeError("Live model settings changed. Check the model and press Start again.")
        return WhisperCppBackend(model_path=path)
    if name == "nvidia_asr" and os.environ.get(LIVE_MAIN_ENV):
        from .backends.nvidia_asr import NvidiaAsrBackend

        return NvidiaAsrBackend(config)
    if name == "mlx_whisper":
        # The retry guard compares the worker's snapshot. Warm up the
        # matching weights even if another window has saved new settings.
        from .backends.mlx_whisper_be import MlxWhisperBackend

        return MlxWhisperBackend(config=config)
    from .backends import get_backend

    return get_backend(name)


def _get_alt_backend(
    name: str, status_cb: Callable[[str], None] | None = None
) -> Any:
    """Lazy-construct (and load) the alt backend for ``name``.

    Worker processes only need one backend per run, so we cache the
    instance here. The Advanced dialog's "Download model..." button is
    expected to have populated the model file before the user picks
    the matching backend in config. ``status_cb`` surfaces load-time
    progress (e.g. an on-demand cloud-library install) in the worker log.

    Thread-safe: guarded by ``_ALT_BACKEND_LOCK`` so two concurrent
    ``transcribe()`` calls don't both load (and one overwrite the
    other) on first use.
    """
    global _ALT_BACKEND, _ALT_BACKEND_NAME
    with _ALT_BACKEND_LOCK:
        if _ALT_BACKEND is not None and _ALT_BACKEND_NAME == name:
            return _ALT_BACKEND
        try:
            backend = _new_alt_backend(name)
        except Exception as e:  # noqa: BLE001
            # Mirror load_existing_model's graceful message instead of
            # letting a raw ValueError/KeyError escape transcribe().
            raise RuntimeError(f"Backend {name} not available: {e}") from e
        try:
            loaded = backend.load(status_cb)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"{name} load failed: {e}") from e
        if not loaded:
            err = backend.get_error() or f"failed to load {name} backend"
            raise RuntimeError(err)
        _ALT_BACKEND = backend
        _ALT_BACKEND_NAME = name
        return backend


def _ensure_default_backend_loaded(
    status_cb: Callable[[str], None] | None = None,
) -> None:
    """Lazy-load the default faster-whisper model when per-file dispatch needs it.

    ``load_existing_model()`` loads only the STARTUP backend: when the worker
    started on an alt backend, ``MODEL``/``PIPELINE`` stay None while
    ``MODEL_READY`` is True. ``transcribe()``/``resume_transcription()`` then
    re-resolve the backend PER FILE (a project file can override
    ``transcribe_backend``). If that resolves to the default backend, the old
    code sailed through the ``MODEL_READY`` wait and hit
    ``assert MODEL is not None`` (or a None-AttributeError under ``-O``).

    This mirrors ``_get_alt_backend`` for the opposite direction: when the
    default path is taken but ``MODEL`` was never loaded, load it now using
    the same self-healing constructor ``load_existing_model`` uses. Raises
    ``RuntimeError`` with a clear message when the model cannot be loaded.
    Thread-safe via ``_DEFAULT_BACKEND_LOCK`` with double-checked ``MODEL``.
    """
    global MODEL, PIPELINE, MODEL_READY, MODEL_ERROR
    if MODEL is not None and not (_DEVICE_DOWNGRADED and device == "cpu"):
        return
    with _DEFAULT_BACKEND_LOCK:
        if MODEL is not None:
            from .hardware import classify_cuda_load_failure, cpu_forced, cuda_free_memory_mb, cuda_memory_recovered
            if (_DEVICE_DOWNGRADED and device == "cpu"
                    and classify_cuda_load_failure(_DEVICE_FALLBACK_REASON) == "out_of_memory"
                    and not cpu_forced(config)
                    and cuda_memory_recovered(_current_backend_and_model()[1])):
                requested, compute = detect_device()
                free = cuda_free_memory_mb() or 0
                # A model that never fits must not be tried again for every file.
                if requested == "cuda" and (len(_FAILED_CUDA_RETURNS) < 2 or free >= _FAILED_CUDA_RETURNS[-1] + 512):
                    # Keep the working CPU model if another job takes the memory first.
                    MODEL = _load_whisper_model_self_healing(
                        str(config["model_path"]), requested, compute, status_cb, cpu_model=MODEL)
                    PIPELINE = _wrap_for_batched(MODEL)
                    if _DEVICE_DOWNGRADED:
                        _FAILED_CUDA_RETURNS.append(free)
                    else:
                        _FAILED_CUDA_RETURNS.clear()
            return
        # Match load_existing_model()/load_model(): a fresh attempt resets
        # the previous attempt's error, and any failure records a new one.
        # Without this a successful lazy load after a failed one left the
        # stale message visible via get_model_error() (and a RuntimeError
        # from the loader was re-raised without recording anything at all).
        MODEL_ERROR = None
        try:
            model_path = Path(config["model_path"])
        except Exception as e:  # noqa: BLE001
            MODEL_ERROR = f"Model path misconfigured: {e}"
            if status_cb:
                try:
                    status_cb(MODEL_ERROR)
                except Exception:  # noqa: BLE001
                    pass
            raise RuntimeError(MODEL_ERROR) from e
        if not model_path.exists():
            MODEL_ERROR = f"Model folder missing: {model_path}"
            if status_cb:
                try:
                    status_cb(MODEL_ERROR)
                except Exception:  # noqa: BLE001
                    pass
            raise RuntimeError(MODEL_ERROR)
        try:
            if status_cb:
                try:
                    status_cb("Loading existing Whisper model (per-file backend)...")
                except Exception:  # noqa: BLE001
                    pass
            logger.info(
                "model_load backend=faster_whisper model_path=%s "
                "device=%s compute_type=%s (lazy per-file)",
                model_path, device, compute_type,
            )
            MODEL = _load_selected_whisper_model(
                str(model_path), device, compute_type, status_cb
            )
            PIPELINE = _wrap_for_batched(MODEL)
            MODEL_READY = True
            if status_cb:
                try:
                    status_cb("Model loaded")
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            MODEL_ERROR = str(e)
            if status_cb:
                try:
                    status_cb(f"Existing model failed to load: {e}")
                except Exception:  # noqa: BLE001
                    pass
            raise RuntimeError(MODEL_ERROR) from e


# --- language models for web / LAN jobs (ADR 0016) -------------------------
#
# The server runs its jobs one at a time in the app's own process, on this module's engine. A job in a
# language whose language model (core.language_models, transformers engine) is installed runs on that
# model instead; only one model stays in memory: the general Whisper model is freed before a language
# model loads, and the language model is freed before a general job (each loads again on next use).

class LanguageModelLoadError(RuntimeError):
    """The language model could not be loaded (nothing was transcribed yet)."""


_LM_SLOT: dict[str, Any] = {"model_id": "", "backend": None}
_LM_SLOT_LOCK = threading.Lock()


def _reset_decode_recovery() -> None:
    global device, compute_type, _DEVICE_DOWNGRADED, _CUDA_BATCH_SIZE
    if _DEVICE_DOWNGRADED:
        device, compute_type = detect_device()
    _DEVICE_DOWNGRADED = False
    _CUDA_BATCH_SIZE = 0


def release_default_model() -> bool:
    """Free the general Whisper model, if loaded; True when something was freed.

    ``MODEL_READY`` stays as it is, so the next general job reloads the model lazily
    (``_ensure_default_backend_loaded``).
    """
    global MODEL, PIPELINE
    with _DEFAULT_BACKEND_LOCK:
        _reset_decode_recovery()
        if MODEL is None and PIPELINE is None:
            return False
        MODEL = None
        PIPELINE = None
    gc.collect()
    return True


def release_alternate_backend() -> None:
    """Unload the cached alternate engine before a standalone server switches models."""
    global _ALT_BACKEND, _ALT_BACKEND_NAME
    with _ALT_BACKEND_LOCK:
        backend = _ALT_BACKEND
        _ALT_BACKEND = None
        _ALT_BACKEND_NAME = ""
    if backend is not None:
        try:
            backend.unload()
        except Exception:
            logger.debug("Alternate backend unload failed", exc_info=True)
        del backend
        gc.collect()


def release_language_model() -> bool:
    """Free the web/LAN language model, if one is loaded; True when something was freed."""
    with _LM_SLOT_LOCK:
        backend = _LM_SLOT["backend"]
        if backend is None:
            return False
        _LM_SLOT["backend"] = None
        _LM_SLOT["model_id"] = ""
    try:
        backend.unload()
    except Exception:  # noqa: BLE001 - freeing must never fail a job
        logger.debug("language model unload failed", exc_info=True)
    gc.collect()
    return True


class _WhisperLanguageModel:
    """A Whisper-engine language model (CTranslate2 files, ADR 0018) held in the slot.

    Same surface the slot uses for a transformers backend (``load`` / ``get_error`` /
    ``unload``); ``transcribe`` runs it through the general Whisper path (``model`` and
    ``pipeline`` stand in for ``MODEL`` / ``PIPELINE`` while :data:`_LM_RUNNER` names it).
    """

    def __init__(self, model_id: str, folder: str) -> None:
        self.model_id = model_id
        self.folder = folder
        self.model: Any = None
        self.pipeline: Any = None
        self._error = ""

    def load(self, status_cb: Callable[[str], None] | None = None) -> bool:
        from .hub import model_weights_present

        if not model_weights_present(self.folder or None):
            self._error = f"model files missing in {self.folder or '(no folder)'}"
            return False
        self.model = _load_selected_whisper_model(self.folder, device, compute_type, status_cb)
        self.pipeline = _wrap_for_batched(self.model)
        return True

    def get_error(self) -> str:
        return self._error

    def unload(self) -> None:
        self.model = None
        self.pipeline = None
        _reset_decode_recovery()


#: The Whisper language model the current thread's ``transcribe`` call runs on instead of the
#: general model (``slot`` attribute; unset = the general model). Thread-local: a desktop call on
#: another thread never sees it.
_LM_RUNNER = threading.local()


class _LmSlot:
    """The language model a web/LAN job's checkpoints are stamped with.

    ``backend`` / ``model_id`` are what :func:`_current_backend_and_model` records. A
    Whisper-engine language model (a :class:`_WhisperLanguageModel`) sits in ``_LM_RUNNER.slot``
    itself and only exposes ``model_id``; this lightweight shape is used for the transformers
    engine so its ``nvidia_asr`` backend is recorded too.
    """
    __slots__ = ("backend", "model_id")

    def __init__(self, backend: str, model_id: str) -> None:
        self.backend = backend
        self.model_id = model_id


def _language_model_backend(model_id: str, status_cb: Callable[[str], None] | None = None) -> Any:
    """The loaded language model for ``model_id`` (the slot keeps one): a transformers backend,
    or a :class:`_WhisperLanguageModel` for a Whisper-engine row (ADR 0018).

    Built from this module's ``config`` with the model id set, never from the file on disk, so
    the desktop's own engine choice is not touched. Raises :class:`LanguageModelLoadError`.
    """
    with _LM_SLOT_LOCK:
        if _LM_SLOT["backend"] is not None and _LM_SLOT["model_id"] == model_id:
            return _LM_SLOT["backend"]
    release_language_model()
    from . import language_models as _lm

    row = _lm.by_model(model_id)
    if row is not None and row.engine == _lm.ENGINE_WHISPER:
        backend: Any = _WhisperLanguageModel(model_id, _lm.whisper_model_folder(config, row))
    else:
        from .backends.nvidia_asr import NvidiaAsrBackend

        backend = NvidiaAsrBackend(config={**config, "nvidia_asr_model_id": model_id})
    try:
        loaded = backend.load(status_cb)
    except Exception as e:  # noqa: BLE001
        raise LanguageModelLoadError(str(e) or type(e).__name__) from e
    if not loaded:
        raise LanguageModelLoadError(backend.get_error() or f"could not load {model_id}")
    with _LM_SLOT_LOCK:
        _LM_SLOT["backend"] = backend
        _LM_SLOT["model_id"] = model_id
    return backend


def transcribe_with_language_model(
    model_id: str,
    task: "TranscriptionTask",
    progress_cb: Callable[[int], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
    language_cb: Callable[[str, float], None] | None = None,
) -> None:
    """Transcribe ``task`` on the language model ``model_id`` (web/LAN jobs, ADR 0016).

    Frees the general model first. The job's per-folder options apply as in ``transcribe``.
    Raises :class:`LanguageModelLoadError` when the model cannot load (the caller may then use the
    general model); any later error propagates as it would from ``transcribe``.
    """
    from . import language_models as _lm

    row = _lm.by_model(model_id)
    if row is not None and row.engine == _lm.ENGINE_WHISPER:
        engine = str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
        if engine != "faster_whisper":
            # The desktop switched engines after this job was queued: the general path would
            # run another engine and never use the slot.
            raise LanguageModelLoadError(f"this computer now uses the {engine} engine")
        release_default_model()
        _LM_RUNNER.slot = _language_model_backend(model_id, log_cb)
        try:
            transcribe(task, progress_cb, log_cb, language_cb)
        finally:
            _LM_RUNNER.slot = None
        return
    release_default_model()
    backend = _language_model_backend(model_id, log_cb)
    # Stamp this run's checkpoints with the language model it actually runs on
    # (engine + id), exactly as the Whisper-engine path does. Without it, the
    # transformers engine dispatched from _transcribe_via_alt_backend still
    # reported the desktop's general model via _current_backend_and_model, and a
    # later resume could splice general-model segments onto this transcript.
    _LM_RUNNER.slot = _LmSlot(backend="nvidia_asr", model_id=model_id)
    try:
        _choose_default_track(task, log_cb)
        _protect_existing_checkpoint(task, log_cb)
        with _runtime_overrides_scope(task), ExitStack() as media:
            _note_run_identity(task)
            media.callback(setattr, task, "checkpoint_reader", None)
            if not _prepare_task_input(task, media):
                return
            logger.info("transcribe_backend=nvidia_asr language_model=%s file=%s", model_id, task.file_path)
            _transcribe_via_alt_backend("nvidia_asr", task, progress_cb, log_cb, language_cb, backend=backend)
    finally:
        _LM_RUNNER.slot = None


def _release_asr_for_diarization() -> None:
    """Release Whisper before the native child; callers drop local runners first.

    The normal lazy loader reloads Whisper for the next job. Language-model
    identity stays on the thread-local slot for checkpoint metadata, with its
    weights unloaded.
    """
    release_default_model()
    if isinstance(getattr(_LM_RUNNER, "slot", None), _WhisperLanguageModel):
        release_language_model()
    gc.collect()


def _tidy_for_corrections(segments: list[dict], deferred: list[BaseException] | None = None) -> list[dict]:
    """Keep a matched phrase together until post-processing corrects its timed words."""
    def protected(text: str, offset: int) -> bool:
        return any(start < offset < end for start, end, _ in _corrections.find_edits(text, rules))

    try:
        rules, _ = _corrections.parse(config.get("corrections"))
        if rules:
            return tidy_decoded_times(segments, protected=protected)
    except (Exception, SystemExit) as e:  # Optional corrections must never prevent the completed checkpoint.
        if deferred is not None and sys.platform == "darwin" and getattr(sys, "frozen", False):
            deferred.append(e)
        elif isinstance(e, SystemExit):
            raise
        logger.warning("Could not check corrections before dividing cues")
    return tidy_decoded_times(segments)


def _apply_corrections(
    segments: list[dict[str, Any]], log_cb: Callable[[str], None] | None,
) -> list[dict[str, Any]]:
    """The segments with the user's own corrections; the same list when nothing changed.

    A problem with the list must never cost the transcript: the text is then saved as
    recognised. The log names counts only, never a word of the transcript or the list.
    """
    try:
        rules, refused = _corrections.parse(config.get("corrections"))
        if refused:
            log(f"WARN: {len(refused)} line(s) in the corrections list cannot be used "
                "(expected: wrong = right).", log_cb)
        corrected, count = _corrections.correct_segments(segments, rules) if rules else (segments, 0)
        if count:
            log(f"Your corrections changed {count} place(s) in the transcript.", log_cb)
        return corrected if count else segments
    except (Exception, SystemExit) as e:  # noqa: BLE001 - save first; a correction is an extra
        _check_mac_import(e)
        log(f"WARN: The corrections list was not applied ({type(e).__name__}).", log_cb)
        return segments


def _save_before_speakers(task: TranscriptionTask, segments: list[dict[str, Any]],
                          language: str, log_cb: Callable[[str], None] | None) -> None:
    """Publish a viewer-ready transcript without promising a completed export."""
    if not segments or getattr(task, "is_server", False):
        return
    import hashlib
    from .convert import _publish_new_output

    try:
        _guard_publication(task, segments, language)
        rows = _apply_corrections(segments, log_cb)
        if task.audio_track is not None or task.repair_name:
            rows = [dict(row, audio_track=task.audio_track, audio_repaired=bool(task.repair_name)) for row in rows]
        payload = get_writer("json")(rows, task.file_path).encode("utf-8")
        owned: dict[str, os.stat_result] = {}
        base = _task_output_base(task)
        # Never replace a public pathname. The normal writers publish the
        # labelled set first, then retire this copy only if it is unchanged.
        path = _publish_new_output(base + ".before-speakers.json", payload, ownership=owned)
        written = _WrittenOutputs()
        written.append(path)
        written.by_format["before_speakers"] = path
        written.digests[path] = digest = hashlib.sha256(payload).digest()
        task.speaker_preview = (path, owned[path], digest)
        task.output_paths = written
    except Exception:
        logger.warning("Could not save the transcript before speaker detection", exc_info=True)


def _review_script(
    task: TranscriptionTask, rows: list[dict[str, Any]], log_cb: Callable[[str], None] | None,
    backend: str, checkpoint: dict[str, Any] | None = None,
) -> None:
    """Review only known local, single-language file decodes, before corrections."""
    try:
        if (getattr(task, "is_server", False) or task.cancelled or not task.language
                or task.implicit_language or task.languages or task.whisper_task != "transcribe"
                or backend not in ("faster_whisper", "whisper_cpp", "mlx_whisper", "nvidia_asr", "tinyasr", "kirinki")):
            return
        # Completed checkpoints return before the saved language pair is restored.
        if checkpoint is not None and (
            checkpoint.get("languages") or checkpoint.get("requested_language") != task.language
            or checkpoint.get("whisper_task") != "transcribe" or checkpoint.get("backend") != backend
        ):
            return
        from .script_review import unexpected_script

        start = unexpected_script(task.language, rows)
        if start is not None and not task.cancelled:
            from app.i18n import _
            from .transcript_qa import format_timestamp

            log("WARN: " + _("Check the language near {time}. The writing system differs.",
                             time=format_timestamp(start)), log_cb)
    except Exception:
        logger.warning("Could not review the writing system")


def _divide_for_speakers(segments: list[dict], turns: list) -> tuple[list[dict], list[dict]]:
    """The lines divided where the speaker changes, and those that still need a label.

    A corrected phrase stays in one line, as in :func:`_tidy_for_corrections`.
    """
    try:
        from .subtitle_split import divide_at_speaker_changes

        rules, _ = _corrections.parse(config.get("corrections"))
        return divide_at_speaker_changes(
            segments, turns, keep=lambda text: [edit[:2] for edit in _corrections.find_edits(text, rules)])
    except (Exception, SystemExit) as e:  # noqa: BLE001 - one name per line is still worth having
        _check_mac_import(e)
        logger.warning("Could not divide lines between speakers (%s)", type(e).__name__)
        return list(segments), list(segments)


def _run_post_pipeline(
    task: TranscriptionTask,
    segments_data: list[dict[str, Any]],
    detected_lang: str,
    log_cb: Callable[[str], None] | None,
    progress_cb: Callable[[float], None] | None = None,
    *, native_speakers: bool = False,
) -> int:
    """Diarisation + alignment + speaker_count for the writer.

    Returns the number of distinct speakers detected (0 if
    diarisation is disabled / unavailable / failed). Mutates
    ``segments_data`` in place with speaker labels.
    """
    speaker_count = 0
    task.speaker_labels_failed = False
    task.has_speaker_labels = False
    task.speaker_labels_missing = False
    task.speaker_shortfall = None
    requested = None
    check_input = getattr(task, "_check_post_audio", None) or audio_input_guard(_audio_input(task))
    if native_speakers:
        # Scribe already supplied labels. Avoid replacing them with a second pass.
        requested = 0
    elif config.get("diarization_enabled", False) and not task.cancelled:
        _check_mac_import(needs_binary=True)
        try:
            from . import diarization as _diar

            if _diar.is_available():
                _save_before_speakers(task, segments_data, detected_lang, log_cb)
                _clue_phase(task, "worker.postprocess", stage="diarize")
                log("Diarising speakers...", log_cb)
                num_speakers = int(config.get("diarization_num_speakers", -1))
                threshold = float(config.get("diarization_cluster_threshold", 0.5))

                def _diar_progress(fraction: float) -> None:
                    if progress_cb:
                        progress_cb(fraction)

                _release_asr_for_diarization()
                if progress_cb:
                    progress_cb(0.0)
                check_input()
                clip = None
                if _clip_timestamps_arg(task) is not None:
                    start = float(task.clip_start or 0.0)
                    end = float(task.clip_end or 0.0)
                    clip = (start, end if end > start else None)
                diar_segments = _diar.diarize(
                    _audio_input(task),
                    **({"clip": clip} if clip is not None else {}),
                    num_speakers=num_speakers,
                    cluster_threshold=threshold,
                    progress_cb=_diar_progress,
                    cancelled=lambda: bool(task.cancelled),
                )
                check_input()
                divided, whole = _divide_for_speakers(segments_data, diar_segments)
                _diar.assign_speakers_to_segments(whole, diar_segments)
                segments_data[:] = divided
                requested = num_speakers
            else:
                task.speaker_labels_failed = True
                log(f"Diarisation skipped: {_diar.availability_reason()}", log_cb)
        except (Exception, SystemExit) as e:  # noqa: BLE001
            _check_mac_import(e)
            task.speaker_labels_failed = True
            labelled = any(s.get("speaker") for s in segments_data)
            detail = "" if labelled else "; the transcript is saved without speaker labels"
            log(f"Speaker detection failed: {e}{detail}", log_cb)

    # Word-level alignment refinement via stable-ts (opt-in). Skipped for a
    # translate run: the English text does not match the spoken language, so
    # re-aligning it to the audio would only damage the timings.
    translating = (
        _translate.normalise_task(getattr(task, "whisper_task", None))
        == _translate.TASK_TRANSLATE
    )
    if translating and config.get("alignment", "none") == "stable_ts":
        log("Word alignment skipped: the text is a translation.", log_cb)
    elif task.cancelled and config.get("alignment", "none") == "stable_ts":
        # Same guard as diarisation/chapters: a cancelled task's outputs are
        # dropped by the caller, so the whole-file stable-ts pass would be
        # minutes of CPU for a result nobody writes.
        log("Word alignment skipped: the task was cancelled.", log_cb)
    elif config.get("alignment", "none") == "stable_ts":
        _check_mac_import(needs_binary=True)
        try:
            from . import alignment as _align
            if _align.is_available():
                log("Refining word timestamps via stable-ts...", log_cb)
                # Optional refinement cannot replace usable ASR clocks with
                # timings that the subsequent media-bound guard would reject.
                aligned_segments = copy.deepcopy(segments_data)
                check_input()
                _cancel_point(task, lambda: bool(task.resume_checkpoint_id or task.resume_from_checkpoint
                                                 or task._finished_copy or task.speaker_preview))
                try:
                    ok = _align.refine_word_timestamps_in_place(
                        media_audio.timeline_source(_audio_input(task)),
                        aligned_segments,
                        language=detected_lang or None,
                        log_cb=log_cb,
                    )
                finally:
                    _cancel_point(task, None)
                check_input()
                if ok:
                    audio_end = _positive_duration(getattr(task, "_audio_end", None))
                    if audio_end is not None:
                        try:
                            for segment in aligned_segments:
                                capped = _cap_segment(segment, audio_end)
                                if capped is None or len(capped.get("words") or []) != len(segment.get("words") or []):
                                    ok = False
                                    break
                        except (ValueError, TypeError, OverflowError, _TimingBoundsError):
                            ok = False
                if ok:
                    segments_data[:] = aligned_segments
                    log("Word alignment refined.", log_cb)
                else:
                    # Surfaced as a WARN-style line — alignment was
                    # requested but produced no refinement (most
                    # commonly a tokenizer / language mismatch). The
                    # user sees this in the console; previous code
                    # silently swallowed the skip.
                    log(
                        "WARN: Word alignment requested but stable-ts "
                        "returned no refined words. Keeping original "
                        "word timestamps.",
                        log_cb,
                    )
            else:
                log(
                    f"WARN: Alignment skipped — {_align.availability_reason()}. "
                    "Install stable-ts to enable.",
                    log_cb,
                )
        except (Exception, SystemExit) as e:  # noqa: BLE001
            _check_mac_import(e)
            log(f"WARN: Alignment failed (continuing without refinement): {e}", log_cb)

    # Rescue, mixed-language and resume paths can introduce cues after the
    # streaming guard. Filter their final timings too, including alignment.
    segments_data[:] = _loop_guard.collapse_micro_cues(segments_data)

    # Hallucination detector (opt-in, default ON). Runs last so it
    # sees the final diarised/aligned text. Any flagged segments get
    # ``suspect=True`` + ``suspect_reason``; the JSON writer carries
    # both fields through to disk (core/writers/json_writer.py) and the
    # transcript viewer renders those segments as red rows.
    if config.get("hallucination_detect_enabled", True):
        try:
            from . import hallucination as _hall
            flagged = _hall.annotate_segments(segments_data)
            if flagged:
                log(
                    f"Hallucination detector flagged {flagged} segment(s) "
                    "as suspect — open the transcript viewer to review.",
                    log_cb,
                )
        except (Exception, SystemExit) as e:  # noqa: BLE001
            _check_mac_import(e)
            log(f"Hallucination detector failed (continuing): {e}", log_cb)

    # Live's clocks refer to the full recording. Never re-stat the input or
    # scan its folder here: the job already owns its original source stamp.
    source = getattr(task, "checkpoint_source_stat", None)
    if (source is not None and not getattr(task, "clip_start", None)
            and not getattr(task, "clip_end", None) and not task.cancelled
            and str(task.file_path).lower().endswith(".wav")):
        try:
            from . import live_sidecar

            count = live_sidecar.apply(source, segments_data, getattr(task, "live_labels", {}))
            if count is not None:
                speaker_count = count
        except (Exception, SystemExit) as e:
            _check_mac_import(e)
            log("WARN: Could not add speaker labels from Live.", log_cb)
        if marks := getattr(task, "live_marks", None):
            try:
                from .live_sidecar import apply_marks

                apply_marks(marks, segments_data)
            except (Exception, SystemExit) as e:
                _check_mac_import(e)
                log("WARN: Live marks were not applied.", log_cb)

    # After every check of the recognised text and before the chapter titles, which
    # quote it. The checkpoint keeps the raw text, so a resume corrects it once too.
    segments_data[:] = _apply_corrections(segments_data, log_cb)

    # Auto-chapter detection (v0.8 Phase 3). Pure heuristic by
    # default; if the LLM is enabled + loaded, chapter titles are
    # LLM-generated. Chapters land in a sidecar JSON next to the
    # other writer outputs (``<base>.chapters.json``) so existing
    # writers (SRT / VTT / TXT / JSON) keep their shape and the
    # viewer / external tools can read chapters independently.
    task._chapters_for_writer = []  # type: ignore[attr-defined]
    if (not getattr(task, "separate_channels", False) and config.get("auto_chapters_enabled", True)
            and not task.cancelled):
        try:
            from contextlib import nullcontext

            from . import chapters as _chap
            if config.get("ai_enabled", False):
                _check_mac_import(needs_binary=True)
            runner = _maybe_get_llm_runner()
            # LLM chapter-title generation is a silent, GIL-holding C call
            # (llama-cpp). Unlike Demucs / alignment / whisper.cpp it emitted
            # no periodic event, so a slow generation on weak hardware could
            # exceed the parent's 120 s liveness watchdog and get the worker
            # restarted mid-chapter. Tick while the LLM runs (audit P2-32);
            # the pure-heuristic path (runner is None) is fast — no tick.
            from ._liveness_tick import liveness_tick
            tick = (
                liveness_tick(log_cb, "chapter titles")
                if runner is not None
                else nullcontext()
            )
            with tick:
                chapter_list = _chap.build_chapters(
                    segments_data,
                    runner=runner,
                    cancelled=lambda: task.cancelled,
                    min_chapter_seconds=float(config.get("chapter_min_seconds", 60.0)),
                    gap_seconds=float(config.get("chapter_gap_seconds", 2.5)),
                )
            if chapter_list and not task.cancelled:
                task._chapters_for_writer = chapter_list  # type: ignore[attr-defined]
                log(
                    f"Detected {len(chapter_list)} chapter(s) in the transcript.",
                    log_cb,
                )
        except (Exception, SystemExit) as e:  # noqa: BLE001
            _check_mac_import(e)
            log(f"WARN: Auto-chapter detection failed (continuing): {e}", log_cb)

    task.has_speaker_labels = any(s.get("speaker") for s in segments_data)
    if requested is not None:
        # Cleanup may remove the only cue bearing a label.
        speakers = sorted({str(s["speaker"]) for s in segments_data
                           if s.get("speaker") and str(s.get("text") or "").strip()})
        speaker_count = len(speakers)
        task.speaker_labels_missing = not speakers and any(
            str(s.get("text") or "").strip() for s in segments_data)
        log(f"Diarisation: {speaker_count} speaker(s) — {', '.join(speakers)}", log_cb)
        if 0 < speaker_count < requested:
            task.speaker_shortfall = (speaker_count, requested)
            log(f"WARN: Diarisation: Speakers: {speaker_count}/{requested} — Auto", log_cb)
    return speaker_count


def _maybe_get_llm_runner() -> Any | None:
    """Return a loaded LLM runner when the AI Layer is on, else None.

    Delegates to core.llm.build_runner_from_config, which also honours
    ``llm_provider`` ("local" Qwen vs. a "remote" OpenAI-compatible
    endpoint) — so a chapter-titling pass benefits from whichever
    provider the user configured, the same as the transcript viewer's
    AI panel. Wraps every failure mode (dep missing, model file
    missing, load error) so a broken LLM never blocks transcription.
    """
    try:
        from . import llm as _llm
        cfg = config
        if (
            config.get("ai_enabled", False)
            and str(config.get("llm_provider") or "local").strip().lower() == "remote"
        ):
            # The API key is a secret, so it is not in the per-task snapshot
            # that crosses the worker pipe (core.task_settings.SECRET_KEYS):
            # read the current one from config.json, so a key the user
            # replaced after this worker started is the one that gets used.
            disk = load_config(fetch_online=False)
            fresh = disk.get("llm_remote_api_key")
            cfg = dict(config, llm_remote_api_key=(
                fresh if fresh is not None else config.get("llm_remote_api_key") or ""
            ))
            # A base URL that carries credentials (user:pw@host, ?api-key=)
            # is kept out of the snapshot for the same reason.
            disk_url = disk.get("llm_remote_base_url")
            if _task_settings.url_has_credentials(disk_url):
                cfg["llm_remote_base_url"] = disk_url
        return _llm.build_runner_from_config(cfg)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        _check_mac_import(e)
        return None


def _write_chapter_sidecar(
    path: str, chapters: list[dict[str, Any]], *, can_publish: Callable[[], bool] = lambda: True,
    ownership: dict[str, os.stat_result] | None = None, digests: dict[str, bytes] | None = None,
) -> str | None:
    """Write the auto-chapter sidecar atomically. Returns *path* or None.

    *path* is the full target derived from the indexed JSON path.
    """
    if not chapters:
        return None
    import hashlib
    import json as _json
    part: str | None = None
    try:
        from .convert import _install_new_output, _remove_staging, _stage_output_chunks

        digest = hashlib.sha256()

        def chunks() -> Iterator[bytes]:
            for piece in _json.JSONEncoder(indent=2, ensure_ascii=False).iterencode(chapters):
                chunk = piece.encode("utf-8")
                digest.update(chunk)
                yield chunk
            digest.update(b"\n")
            yield b"\n"

        part = _stage_output_chunks(path, chunks())
        # A long chapter list can take time to stream and sync. Check its
        # partner again immediately before publishing the finished file.
        if not can_publish():
            _remove_staging(part)
            return None
        if digests is not None:
            digests[path] = digest.digest()
        if not _install_new_output(part, path, ownership=ownership):
            _remove_staging(part)
    except Exception:
        if part is not None:
            try:
                os.unlink(part)
            except OSError:
                pass
        return None
    return path


# Keys ``_apply_runtime_overrides`` unconditionally fills into the shared
# module ``config`` when absent. _runtime_overrides_scope MUST snapshot
# these too (not just the override's own keys) or they leak into every
# later file the long-lived worker handles (audit P2-29 / the residual of
# P0-6): a file processed after one whose project file enabled diarisation
# could inherit diarisation defaults materialised during that run.
_RUNTIME_OVERRIDE_DEFAULTS: tuple[tuple[str, Any], ...] = (
    ("diarization_enabled", False),
    ("diarization_num_speakers", -1),
    ("diarization_cluster_threshold", 0.5),
    ("alignment", "none"),
)


def _coerce_bool_value(value: Any) -> bool:
    """Parse a config override into bool without the ``bool("false")`` trap.

    ``bool("false")`` is True in Python, so a project file setting
    ``"diarization_enabled": "false"`` (string) would silently ENABLE the
    feature. Accept common string spellings explicitly; raise ValueError
    for unrecognised strings so the caller can report a clear per-file
    error instead of guessing.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "y", "on", "enabled"):
            return True
        if text in ("0", "false", "no", "n", "off", "disabled", ""):
            return False
        raise ValueError(f"cannot interpret {value!r} as bool")
    if isinstance(value, (list, dict)):
        raise ValueError(f"cannot interpret {value!r} as bool")
    return bool(value)


# Remaining scalar (bool/int/float) config keys the transcriber reads later
# in the per-file path with bare int()/float()/`bool()`/truthiness. A
# project override arrives as raw JSON, so a typo like
# ``"batch_size": "big"`` previously raised a raw builtin exception deep
# inside transcribe(), and ``"vad_enabled": "false"`` / ``"demucs_enabled":
# "false"`` silently inverted the setting (bool("false") is True). The F5
# fix closed the diarisation/alignment coercions in
# _apply_runtime_overrides; this closes the same class for the remaining
# scalar keys, at the same choke point, so a bad override fails as a clear
# per-file RuntimeError before any work starts.
_OVERRIDE_SCALAR_COERCIONS: tuple[tuple[str, str, Callable[[Any], Any]], ...] = (
    ("batch_size", "int", int),
    ("vad_min_silence_ms", "int", int),
    ("vad_speech_pad_ms", "int", int),
    ("vad_threshold", "float", float),
    ("vad_enabled", "bool", _coerce_bool_value),
    ("word_timestamps", "bool", _coerce_bool_value),
    ("demucs_enabled", "bool", _coerce_bool_value),
    ("denoise_enabled", "bool", _coerce_bool_value),
    ("auto_chapters_enabled", "bool", _coerce_bool_value),
    ("hallucination_detect_enabled", "bool", _coerce_bool_value),
)


def _project_overrides(task: TranscriptionTask) -> dict[str, Any]:
    options = getattr(task, "server_overrides", None)
    if isinstance(options, dict):
        return options
    from .config import load_project_overrides
    try:
        overrides = load_project_overrides(task.file_path)
    except Exception:
        logger.exception("project-overrides load raised for %s", task.file_path)
        return {}
    if not isinstance(overrides, dict):
        logger.warning("project-overrides for %s is not a dict; ignoring", task.file_path)
        return {}
    return overrides


def _apply_runtime_overrides(
    task: "TranscriptionTask", project_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply per-folder overrides + refresh diarisation defaults.

    Mutates the module-level ``config`` dict in place (existing
    contract). Returns the freshly-loaded ``runtime_cfg`` so callers
    that need it (backend-name resolution) don't have to call
    ``load_config()`` twice.

    Extracted from ``transcribe()`` (audit A6 / MR-03). Keeping the
    side-effects on ``config`` preserves backwards compat with
    tests that monkeypatch ``transcriber.config``.
    """
    runtime_cfg = load_config(fetch_online=False) if getattr(task, "lan_code", "") else load_config()
    if project_overrides is None:
        project_overrides = _project_overrides(task)
    for k, v in project_overrides.items():
        if isinstance(v, dict) and isinstance(config.get(k), dict):
            _deep_merge_dict(config[k], v)
        else:
            config[k] = v

    for key, default in _RUNTIME_OVERRIDE_DEFAULTS:
        if key not in config:
            config[key] = runtime_cfg.get(key, default)
    # Project overrides arrive as raw JSON: a value like
    # "diarization_num_speakers": "auto" would previously raise a bare
    # ValueError out of transcribe(), failing the worker call with a raw
    # traceback. Wrap each coercion so an invalid value becomes a clear,
    # per-file RuntimeError (recoverable: the worker marks this file failed
    # and continues) instead of a raw int()/float() exception.
    try:
        config["diarization_enabled"] = _coerce_bool_value(
            config["diarization_enabled"]
        )
    except (ValueError, TypeError) as e:
        raise RuntimeError(
            f"Invalid project override for 'diarization_enabled': "
            f"{config.get('diarization_enabled')!r} (expected bool): {e}"
        ) from e
    try:
        config["diarization_num_speakers"] = int(
            config["diarization_num_speakers"]  # type: ignore[arg-type]
        )
    # OverflowError too: JSON's ``1e999`` parses to float('inf'), and
    # int(inf) raises it. The R2 scalar table already catches OverflowError;
    # this original coercion predates that and was the last hole (R2's
    # self-critique declined it believing JSON could not express it).
    except (ValueError, TypeError, OverflowError) as e:
        raise RuntimeError(
            f"Invalid project override for 'diarization_num_speakers': "
            f"{config.get('diarization_num_speakers')!r} (expected int): {e}"
        ) from e
    try:
        config["diarization_cluster_threshold"] = float(
            config["diarization_cluster_threshold"]  # type: ignore[arg-type]
        )
    # OverflowError too: a huge integer JSON literal parses to an
    # arbitrary-precision int, and float(huge_int) raises it.
    except (ValueError, TypeError, OverflowError) as e:
        raise RuntimeError(
            f"Invalid project override for 'diarization_cluster_threshold': "
            f"{config.get('diarization_cluster_threshold')!r} (expected float): {e}"
        ) from e
    try:
        config["alignment"] = str(config["alignment"])
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(
            f"Invalid project override for 'alignment': "
            f"{config.get('alignment')!r} (expected str): {e}"
        ) from e
    # Scalar keys consumed later with bare int()/float()/truthiness (see
    # _OVERRIDE_SCALAR_COERCIONS). Only keys the project file actually set
    # are validated: the F5 threat model is raw-JSON project overrides, and
    # the app-level config is typed by the settings UI. A successful
    # coercion is restored by _runtime_overrides_scope like any other
    # override key.
    if isinstance(project_overrides, dict):
        for key, expected, caster in _OVERRIDE_SCALAR_COERCIONS:
            if key not in project_overrides:
                continue
            try:
                config[key] = caster(config.get(key))
            except (ValueError, TypeError, OverflowError) as e:
                raise RuntimeError(
                    f"Invalid project override for '{key}': "
                    f"{config.get(key)!r} (expected {expected}): {e}"
                ) from e
    return runtime_cfg


@contextmanager
def _runtime_overrides_scope(
    task: "TranscriptionTask",
) -> Iterator[dict[str, Any]]:
    """Apply per-folder ``.whisperproject.json`` overrides for one
    file, then restore ``config`` to its pre-override state.

    The worker subprocess is long-lived: it transcribes many files
    in sequence reusing the module-level ``config`` dict. Before
    this scope existed, ``_apply_runtime_overrides`` would mutate
    ``config`` in place with the keys from a file's nearest project
    file — and those mutations leaked into every later file the
    worker handled. Example: file A in ``/A`` sets
    ``diarization_enabled=true`` via its project file; file B in
    ``/B`` (no project file) then inherited diarisation silently.
    Same shape for any other key an override can set
    (``output_formats``, ``hotwords``, ``vad_enabled``, …; the keys a
    project file may set are ``core.config.PROJECT_ALLOWED_KEYS``) —
    audit P0-6.

    The fix: snapshot exactly the keys the override is about to
    write (from the server task or project file), then on exit put each
    one back to its pre-override value. Keys that didn't exist in
    ``config`` before the override are removed on exit. We snapshot
    ONLY the keys the override touches — not the whole ``config`` —
    so the restore is precise and doesn't fight with the
    unconditional diarisation-default block at the tail of
    ``_apply_runtime_overrides``.

    Yields the freshly-loaded ``runtime_cfg`` so callers don't have
    to call ``load_config()`` a second time.
    """
    # Snapshot and apply the exact same read, including a failed read.
    overrides = _project_overrides(task)
    snapshot: dict[str, Any] = {}
    added_keys: set[str] = set()
    try:
        # Track the override's own keys AND the diarisation/alignment keys
        # _apply_runtime_overrides unconditionally fills — both must be
        # restored on exit or they leak into the next file (audit P2-29).
        # The task's own settings snapshot (taken by the app when the task
        # was dispatched; see core.task_settings) is the base layer for this
        # task: it replaces the worker's start-up copy of the per-task
        # options, and a project file below still wins over it. Its keys are
        # restored on exit like any override, so a finished task never leaks
        # its options into the next one.
        task_layer = _task_settings.from_command(
            getattr(task, "task_settings", None)
        ) or {}

        # Reject options for unavailable features in resumed jobs and project
        # files. Keep the worker's resolved paths and selected local model.
        limits = distribution.runtime_overrides()
        if limits:
            overrides = {k: v for k, v in overrides.items() if k not in limits}
            task_layer = {k: v for k, v in task_layer.items() if k not in limits}

        # Scope the paired decoder's identity to this job, including translation
        # checks and the metadata used for recovery and output naming.
        if getattr(task, "lan_code", "") and (slug := getattr(task, "lan_model", "")):
            task_layer.update(transcribe_backend="faster_whisper", whisper_model=slug, model={"name": slug})

        keys_to_track = (
            set(overrides)
            | {k for k, _ in _RUNTIME_OVERRIDE_DEFAULTS}
            | set(task_layer)
            | {"word_timestamps"}  # resume may recover it from a legacy fingerprint
        )
        for key in keys_to_track:
            if key in config:
                value = config[key]
                if isinstance(value, dict):
                    # Deep-copy nested dicts so a later
                    # ``_deep_merge_dict`` on ``config[key]`` doesn't
                    # also mutate our snapshot value (same dict id).
                    snapshot[key] = copy.deepcopy(value)
                else:
                    snapshot[key] = value
            else:
                added_keys.add(key)

        config.update(copy.deepcopy(task_layer))
        runtime_cfg = _apply_runtime_overrides(task, overrides)
        # Keep only settings that select a code path after the scope is restored.
        task._telemetry_settings = {"diarization_enabled": bool(config.get("diarization_enabled", False)),
                                    "vad_enabled": bool(config.get("vad_enabled", True))}
        yield runtime_cfg
    finally:
        for key, value in snapshot.items():
            config[key] = value
        for key in added_keys:
            config.pop(key, None)


def _checked_whisper_task(task: "TranscriptionTask", backend_name: str) -> str:
    """The task to run for ``task``; raises when translate cannot work here.

    Translate with an engine or model that cannot do it would quietly return
    the original language (turbo does exactly that), so it fails loudly
    instead. The Transcribe tab hides the option in those cases; this guards
    the other doors (HTTP API jobs, a model changed after queueing).
    """
    wanted = _translate.normalise_task(getattr(task, "whisper_task", None))
    if wanted != _translate.TASK_TRANSLATE:
        return wanted
    reason = _translate.unsupported_reason(dict(config, transcribe_backend=backend_name))
    if reason:
        raise RuntimeError(f"Translate to English is not available: {reason}")
    return wanted


def _task_output_base(task: "TranscriptionTask") -> str:
    """Output path stem next to the source; a translate run gets ``.en-translated``."""
    base = task_output_stem(task.file_path, getattr(task, "retry_output_id", ""))
    if _translate.normalise_task(getattr(task, "whisper_task", None)) == _translate.TASK_TRANSLATE:
        return _translate.translated_base(base)
    return base


def _task_output_lang(task: "TranscriptionTask", detected_language: str) -> str:
    """Language tag for the writers: English for a translate run."""
    if _translate.normalise_task(getattr(task, "whisper_task", None)) == _translate.TASK_TRANSLATE:
        return _translate.TRANSLATED_LANGUAGE
    return detected_language


def mixed_language_pair(task: "TranscriptionTask") -> tuple[str, str] | None:
    """The task's two languages for mixed-language audio, or None.

    None unless both codes are valid and different, and never together with
    Whisper's translate task (translating while the language changes per
    stretch is not a tested combination).
    """
    pair = getattr(task, "languages", None)
    if not pair or len(pair) != 2:
        return None
    if _translate.normalise_task(getattr(task, "whisper_task", None)) == _translate.TASK_TRANSLATE:
        return None
    a, b = (_normalize_language(str(code)) for code in pair)
    if not a or not b or a == b:
        return None
    return a, b


class _TwoLanguageDetection:
    """Job-local view of a CTranslate2 Whisper model: language detection may only
    answer one of two languages.

    faster-whisper picks the language of every stretch with
    ``detect_language()`` when ``multilingual=True``; this keeps only the two
    allowed tokens of each result (in the model's own order, so the likelier
    of the two wins). Everything else goes to the real model unchanged.
    """

    def __init__(self, inner: Any, pair: tuple[str, str]) -> None:
        self._inner = inner
        self._tokens = {f"<|{code}|>" for code in pair}
        self.rows: Any = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def detect_language(self, *args: Any, **kwargs: Any) -> Any:
        results = self._inner.detect_language(*args, **kwargs)
        self.rows = [[p for p in r if p[0] in self._tokens] or r for r in results]
        return self.rows


class _DecodedLanguageSegment:
    """Segment view retaining decode language through timestamp copies."""

    def __init__(self, segment: Any, language: str) -> None:
        self._segment = segment
        self.start, self.end = segment.start, segment.end
        self.text = segment.text
        self.words = getattr(segment, "words", None)
        self.decoded_language = language

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_segment"), name)

    def _replace(self, **changes: Any) -> Any:
        import copy
        result = copy.copy(self)
        result.__dict__.update(changes)
        return result


class _DecodeLanguageAudit:
    """Observe language decisions without changing the decoder's prompts."""

    def __init__(self, inner: Any, forced: str | None) -> None:
        self.inner = inner
        self.forced = forced
        self.rows: Any = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def detect_language(self, *args: Any, **kwargs: Any) -> Any:
        self.rows = self.inner.detect_language(*args, **kwargs)
        return self.rows

    def generate(self, features: Any, *args: Any, **kwargs: Any) -> Any:
        if self.forced:
            self.rows = []
            try:
                self.rows = self.inner.detect_language(features)
            except Exception:
                logger.debug("Forced-language audit unavailable", exc_info=True)
        return self.inner.generate(features, *args, **kwargs)


def _language_audited_runner(
    runner: Any, *, mixed: bool = False, forced: str | None = None,
    log_cb: Callable[[str], None] | None = None, time_offset: float = 0.0,
) -> Any:
    """Copy a runner and retain the decision for each lazy decode window.

    Batched forward returns one group per encoded chunk, including empty groups.
    Key by seek before VAD restores timestamps, so empty chunks never shift labels.
    """
    import copy

    inner = getattr(runner, "model", None)
    batched = hasattr(runner, "forward") and hasattr(inner, "feature_extractor")
    decoder = getattr(inner, "model", None) if batched else inner
    # Auditing is optional: adapters exposing only transcribe must still decode.
    if not all(callable(getattr(decoder, hook, None)) for hook in ("detect_language", "generate")):
        return runner
    view = copy.copy(runner)
    if not hasattr(view, "transcribe"):
        return view
    model = copy.copy(view.model) if batched else view
    audit: Any = model.model if isinstance(model.model, _TwoLanguageDetection) else _DecodeLanguageAudit(model.model, forced)
    model.model = audit
    if batched:
        view.model = model
    by_seek: dict[Any, Any] = {}
    if batched:
        forward = view.forward

        def audited_forward(features: Any, tokenizer: Any, metadata: Any, options: Any) -> Any:
            groups = forward(features, tokenizer, metadata, options)
            for index, group in enumerate(groups):
                row = audit.rows[index] if index < len(audit.rows) else []
                for segment in group:
                    by_seek[segment["seek"]] = row
            return groups

        view.forward = audited_forward
    transcribe = view.transcribe

    def audited_transcribe(*args: Any, **kwargs: Any) -> Any:
        vad = kwargs.get("vad_parameters") or {}
        # Decoder frame rounding can cross a removed silence. Only cut
        # where the cue guard has enough padding to restore both edges.
        if (mixed and kwargs.get("vad_filter") and not kwargs.get("clip_timestamps")
                and isinstance(vad, dict) and vad.get("speech_pad_ms", 400) >= 20):
            with _speech_collect.mixed_cuts() as cuts:
                segments, info = transcribe(*args, **kwargs)
            # Sequential faster-whisper reads these options lazily. Adjacent
            # clips meet on the VAD speech clock, consuming every frame once.
            options = getattr(info, "transcription_options", None)
            if cuts and not batched and options is not None and getattr(options, "clip_timestamps", None) == "0":
                options.clip_timestamps = [0.0] + [point for cut in cuts for point in (cut, cut)]
        else:
            segments, info = transcribe(*args, **kwargs)

        def annotated() -> Any:
            warned: set[Any] = set()
            try:
                for segment in segments:
                    seek = getattr(segment, "seek", None)
                    row = by_seek.get(seek, []) if batched else (audit.rows[0] if audit.rows else [])
                    if row:
                        token, probability = row[0]
                        language = str(token)[2:-2]
                        if forced and language != forced and 0.9 <= probability <= 1 and seek not in warned:
                            warned.add(seek)
                            message = (f"Note: forced language={forced}, but {segment.start + time_offset:.2f}-"
                                       f"{segment.end + time_offset:.2f}s strongly detects {language} ({probability:.0%}).")
                            log(message, log_cb)
                            logger.warning(message)
                        if mixed:
                            segment = _DecodedLanguageSegment(segment, language)
                    yield segment
            finally:
                _close_iterator_quietly(segments)
        return annotated(), info

    view.transcribe = audited_transcribe
    return view


def _two_language_runner(runner: Any, pair: tuple[str, str]) -> Any:
    """A per-job copy of ``runner`` (a WhisperModel or BatchedInferencePipeline)
    whose language detection is limited to ``pair``.

    Shallow copies only: the shared model (MODEL / PIPELINE), which other jobs
    and features use at the same time, is never changed, and the copy lives as
    long as the job's lazy segment generator that holds it.
    """
    import copy

    def restricted(model: Any) -> Any:
        view = copy.copy(model)
        view.model = _TwoLanguageDetection(model.model, pair)
        # The sequential feature extractor mutates its window size in __call__.
        if hasattr(model, "feature_extractor"):
            view.feature_extractor = copy.copy(model.feature_extractor)
        return view

    inner_model = getattr(runner, "model", None)
    if inner_model is not None and hasattr(inner_model, "feature_extractor"):
        # BatchedInferencePipeline: its .model is the WhisperModel
        pipe = copy.copy(runner)
        pipe.model = restricted(inner_model)
        return _language_audited_runner(pipe, mixed=True)
    return _language_audited_runner(restricted(runner), mixed=True)


def _build_transcribe_kwargs(task: "TranscriptionTask") -> dict[str, Any]:
    """Assemble the kwargs dict passed to WhisperModel.transcribe.

    Reads from the module-level ``config`` so monkeypatched tests
    continue to drive behaviour. Pure-ish: never raises, never
    mutates ``config``.
    """
    want_words = effective_word_timestamps(config)
    kwargs: dict[str, Any] = {
        "vad_filter": _vad_parameters() is not None,
        "word_timestamps": want_words,
    }
    if kwargs["vad_filter"]:
        kwargs["vad_parameters"] = _vad_parameters()
    # Normalise here: this is the central kwargs builder for the default
    # faster-whisper path. The language picker / a download's detected
    # language can carry BCP-47 region tags or multi-value yt-dlp codes
    # ("en-US", "zh-Hans,zh-CN", "pt,pt-BR,pt-PT") that faster-whisper
    # rejects with a ValueError (silent no-output). Coerce to a single
    # accepted ISO code, or None (auto-detect).
    forced_lang = _normalize_language(getattr(task, "language", None))
    if mixed_language_pair(task):
        # Language detection per stretch, limited to the pair by the runner
        # (_two_language_runner); no single forced language. The library keeps
        # the previous text as prompt across a language change, which turns a
        # stretch into the other language, so it stays off here.
        kwargs["multilingual"] = True
        kwargs["chunk_length"] = min([15] + [window_seconds(code) or 15 for code in mixed_language_pair(task) or ()])
        kwargs["condition_on_previous_text"] = False
    elif forced_lang:
        kwargs["language"] = forced_lang
    # Whisper's own translate task: English text straight from the speech.
    # Whether the engine/model can do it is checked once per file by
    # _checked_whisper_task() before this runs.
    if _translate.normalise_task(getattr(task, "whisper_task", None)) == _translate.TASK_TRANSLATE:
        kwargs["task"] = _translate.TASK_TRANSLATE
    initial_prompt = config.get("initial_prompt") or None
    if initial_prompt:
        kwargs["initial_prompt"] = initial_prompt
    hotwords = config.get("hotwords") or None
    if hotwords:
        kwargs["hotwords"] = hotwords
    # What the running one-language model needs (Kotoba: short windows, no previous text), and its
    # language on Auto: a model trained on one language no longer detects languages reliably.
    # Last and never over a key set above.
    from .language_models import running_row
    row = running_row(_current_backend_and_model()[1])
    if row is not None:
        if "multilingual" not in kwargs:
            kwargs.setdefault("language", row.language)
        for key, value in row.decode:
            kwargs.setdefault(key, value)
    return kwargs


def transcribe_chunk_to_text(
    audio_path: str | bytes,
    *,
    language: str | None = None,
    timeout_wait_model_s: float = 120.0,
) -> dict[str, Any]:
    """Transcribe one short chunk and return its text — nothing else.

    The Live tab's hot path. Deliberately NOT :func:`transcribe`: that
    writes up to 13 output files, takes a resume checkpoint, and runs the
    post-pipeline (diarisation, alignment, chapters). Doing all that
    every few seconds for a 6-second chunk would be wasteful, would spray
    files across the disk, and — if the user happens to have diarisation
    enabled — would make live transcription unusably slow.

    Dictation supplies 16 kHz mono int16 PCM bytes instead of a file.
    Returns ``{"text", "segments", "language", "language_probability"}``.
    ``segments`` are chunk-relative (the caller shifts them onto the
    session timeline; the chunk has no idea when it was recorded).

    Raises ``RuntimeError`` if the model never becomes ready — the caller
    surfaces that once rather than per chunk.
    """
    deadline = time.monotonic() + max(0.0, timeout_wait_model_s)
    while not MODEL_READY:
        if MODEL_ERROR:
            raise RuntimeError(MODEL_ERROR)
        if time.monotonic() >= deadline:
            raise RuntimeError("Model is still loading; live transcription "
                               "cannot start yet.")
        time.sleep(0.1)
    backend_name = str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
    if backend_name != "faster_whisper":
        from .live_model import require_local_engine

        require_local_engine(backend_name)
        if isinstance(audio_path, bytes):
            raise RuntimeError("Dictation needs a local faster-whisper model.")
        if _ALT_BACKEND is None or _ALT_BACKEND_NAME != backend_name:
            raise RuntimeError("Model is not loaded.")
        segments_iter, info = _ALT_BACKEND.transcribe_to_segments(
            audio_path, language=_normalize_language(language), want_words=False,
        )
    else:
        if MODEL is None:
            raise RuntimeError("Model is not loaded.")
        task = TranscriptionTask(audio_path if isinstance(audio_path, str) else "")
        if language:
            task.language = language
        kwargs = _build_transcribe_kwargs(task)
        # A live chunk is already a bounded utterance; word timestamps and
        # batching only add latency here.
        kwargs.pop("batch_size", None)
        kwargs["word_timestamps"] = False
        audio: Any = audio_path
        if isinstance(audio_path, bytes):
            import numpy as np
            audio = np.frombuffer(audio_path, dtype="<i2").astype(np.float32) / 32768.0
        segments_iter, info = _whisper_runner(task, live_chunk=True).transcribe(audio, **kwargs)
    from .segment_ops import cue_separator

    detected = str(getattr(info, "language", "") or "")
    out: list[dict[str, Any]] = []
    parts: list[str] = []
    previous = ""
    space_after = False
    for seg in segments_iter:
        raw = str((seg.get("text") if isinstance(seg, dict) else getattr(seg, "text", "")) or "")
        text = raw.strip()
        if not text:
            continue
        out.append({
            "start": float((seg.get("start") if isinstance(seg, dict) else getattr(seg, "start", 0)) or 0.0),
            "end": float((seg.get("end") if isinstance(seg, dict) else getattr(seg, "end", 0)) or 0.0),
            "text": text,
        })
        if corrupt_repetition(seg):
            out[-1].update(suspect=True, suspect_reason="repetition")
        if previous:
            if (space_after or previous[-1].isspace() or raw[0].isspace()
                    or (isinstance(seg, dict) and seg.get("space_before") is True)):
                parts.append(" ")
            else:
                parts.append(cue_separator(previous, text, detected or language))
        parts.append(text)
        previous = raw
        space_after = isinstance(seg, dict) and seg.get("space_after") is True
    return {
        "text": "".join(parts),
        "segments": out,
        "language": detected,
        "language_probability": float(
            getattr(info, "language_probability", getattr(info, "probability", 0.0)) or 0.0
        ),
    }


def _clip_timestamps_arg(task: TranscriptionTask) -> str | None:
    """Clip marker for a Transcribe-tab time slice, or None for the whole file.

    Returns "start,end" (process only that span) or "start" (from start to
    the end of the file). Despite the historical name, the value is NOT
    passed to faster-whisper as ``clip_timestamps`` (that decodes the whole
    file and hung on multi-hour input) — it only marks a clipped task so
    the run pre-slices the span with ffmpeg (see ``_clip_slice_path``
    below). A zero/blank bound means "unset" on that side, so
    leaving both = the whole file (None).
    """
    start = getattr(task, "clip_start", None)
    end = getattr(task, "clip_end", None)
    start_s = float(start) if start else 0.0
    end_s = float(end) if end else 0.0
    if start_s <= 0.0 and end_s <= 0.0:
        return None
    if end_s > start_s:
        return f"{start_s},{end_s}"
    return f"{start_s}"


def _shifted_copy(obj: Any, offset: float, **changes: Any) -> Any:
    """Copy of a segment or word with ``start``/``end`` moved by *offset*."""
    start = obj.start + offset
    end = obj.end + offset
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.replace(obj, start=start, end=end, **changes)
    replace: Any = getattr(obj, "_replace")  # NamedTuple (faster-whisper < 1.1)
    return replace(start=start, end=end, **changes)


def _shift_segments(segments: Any, offset: float) -> Any:
    """Yield faster-whisper segments shifted by ``+offset`` seconds.

    Used by the time-range path: we transcribe a PRE-SLICED span (whose times
    start at 0) and shift the results back onto the ORIGINAL file timeline by
    ``clip_start``. Segments and words are copied with new start/end (and
    each word's start/end) without mutating the engine's objects; they are
    dataclasses since faster-whisper 1.1 and NamedTuples before it.
    """
    for s in segments:
        words = getattr(s, "words", None)
        if words:
            try:
                words = [_shifted_copy(w, offset) for w in words]
            except Exception:  # noqa: BLE001 — best-effort word shift
                pass
        try:
            shifted = _shifted_copy(s, offset, words=words)
            window_end = getattr(s, "_decode_window_end", None)
            if window_end is not None:
                shifted._decode_window_end = window_end + offset
            window_start = getattr(s, "_decode_window_start", None)
            if window_start is not None:
                shifted._decode_window_start = window_start + offset
            yield shifted
        except Exception:  # noqa: BLE001 — non-NamedTuple fallback
            try:
                s.start = s.start + offset
                s.end = s.end + offset
            except Exception:  # noqa: BLE001
                pass
            yield s


def _read_language_window(
    audio_path: str, start: float, length: float, *, timeout: float = 60.0,
    check: Callable[[], None] = lambda: None,
) -> Any:
    """Read only one bounded window as 16 kHz mono PCM, without temporary files."""
    import numpy as np

    process = subprocess.Popen(
        [bundled_binary("ffmpeg"), "-nostdin", "-loglevel", "error",
         "-ss", f"{start:.6f}", "-i", audio_path, "-t", f"{length:.6f}",
         "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        **new_session_kwargs(),
    )
    output = bytearray()
    stderr_tail = bytearray()
    read_errors: list[Exception] = []

    def drain(stream: Any, target: bytearray, limit: int | None = None) -> None:
        try:
            while chunk := stream.read(4096):
                target.extend(chunk)
                if limit is not None:
                    del target[:-limit]
        except Exception as exc:
            read_errors.append(exc)
        finally:
            stream.close()

    readers = [threading.Thread(target=drain, args=(process.stdout, output), daemon=True),
               threading.Thread(target=drain, args=(process.stderr, stderr_tail, 2048), daemon=True)]
    end = time.monotonic() + timeout
    try:
        for reader in readers:
            reader.start()
        while True:
            check()
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                process.wait(timeout=min(0.1, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for reader, stream in zip(readers, (process.stdout, process.stderr)):
            if reader.ident is not None:
                reader.join()
            elif stream is not None:
                stream.close()
    check()
    if read_errors:
        raise read_errors[0]
    if process.returncode:
        raise RuntimeError(f"Language window ffmpeg failed (exit={process.returncode}): "
                           f"{stderr_tail.decode('utf-8', errors='replace')}")
    audio = np.frombuffer(output, dtype="<f4").copy()
    if not audio.size:
        raise ValueError("Language detection window contains no audio")
    return audio


def _english_only() -> bool:
    """Whether the loaded Whisper model knows one language, so there is none to detect."""
    slot = getattr(_LM_RUNNER, "slot", None)
    model = slot.model if slot is not None else MODEL
    return getattr(getattr(model, "model", None), "is_multilingual", None) is False


def _apply_language_prior(
    task: TranscriptionTask, model: Any, audio_path: str, duration: float,
    runtime_cfg: dict[str, Any], kwargs: dict[str, Any],
    log_cb: Callable[[str], None] | None,
    *, backend_name: str = "faster_whisper",
) -> _language_prior.LanguageDecision | None:
    """Best-effort auto-only preflight; leave engine detection intact on any failure."""
    if (str(getattr(task, "language", None) or "").strip().lower() not in ("", "auto")
            or mixed_language_pair(task)
            or kwargs.get("language")  # a one-language model runs (_build_transcribe_kwargs)
            or _translate.normalise_task(getattr(task, "whisper_task", None)) != _translate.TASK_TRANSCRIBE
            or backend_name != "faster_whisper"
            or (getattr(task, "resume", False) and getattr(task, "detected_language", ""))
            or _english_only()):
        return None
    count = 0
    # One large-v3 window costs ~50 s on a CPU, so the budget grows with the file (30 %, at most 15 min).
    budget = max(_language_prior.PREFLIGHT_SECONDS, min(900.0, 0.3 * max(0.0, float(duration or 0.0))))
    deadline = time.monotonic() + budget

    def check() -> None:
        if task.cancelled:
            raise _language_prior.PreflightCancelled()
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Language preflight exceeded its {budget:.0f} s deadline")

    try:
        check()
        from app.i18n import setting_language
        from .history import HistoryDB

        ui_language = os.environ.get("WTS_UI_LANGUAGE", runtime_cfg.get("ui_language", "auto"))
        plausible = {"en", setting_language(ui_language)}
        history = HistoryDB()
        try:
            # The history keeps no probability, so one wrong detection would otherwise make that
            # language "plausible" for good. A language counts after it finished two of the last 20 jobs.
            recent: dict[str, int] = {}
            for hint in history.recent_finished_languages(20):
                if code := _normalize_language(hint):
                    recent[code] = recent.get(code, 0) + 1
            plausible.update(code for code, seen in recent.items() if seen >= 2)
        finally:
            history.close()
        # Download metadata is used only when the originating task is already present.
        source = getattr(task, "source_download", None)
        plausible.add(str(getattr(source, "detected_language", "") or ""))
        plausible = {code for hint in plausible if (code := _normalize_language(hint))}

        check()
        # The actual input may be a shorter slice or a processed file. Prefer its
        # probed duration over the source-timeline estimate, without extending a clip.
        try:
            real_duration = get_duration(audio_path)
        except Exception as exc:
            logger.warning("Language preflight duration probe failed: %s", exc)
            real_duration = 0.0
        check()
        if real_duration > 0:
            duration = min(duration, real_duration) if duration > 0 else real_duration
        cached_audio: dict[tuple[float, float], Any] = {}

        def detect_window(start: float, length: float) -> dict[str, float]:
            nonlocal count
            check()
            if real_duration > 0:
                if start >= real_duration:
                    raise _language_prior.WindowReadError("Language window starts past audio end")
                length = min(length, real_duration - start)
            try:
                audio = _read_language_window(
                    audio_path, start, length, timeout=min(60.0, deadline - time.monotonic()),
                    check=check,
                )
            except _language_prior.PreflightCancelled:
                raise
            except Exception as exc:
                check()
                raise _language_prior.WindowReadError(str(exc)) from exc
            check()
            _language, _probability, all_probabilities = model.detect_language(audio=audio)
            check()
            cached_audio[(start, length)] = audio
            count += 1
            return dict(all_probabilities)

        def decode_window(start: float, length: float, language: str) -> Any:
            check()
            segments, _info = model.transcribe(
                cached_audio[(start, length)], language=language, task="transcribe",
                beam_size=1, best_of=1, temperature=0, without_timestamps=True,
                condition_on_previous_text=False, vad_filter=False, word_timestamps=False,
            )
            return segments

        decision = _language_prior.detect_with_prior(
            duration, plausible, detect_window, decode_window, check=check,
            on_skip=lambda exc: logger.warning("Skipping language window: %s", exc),
        )
    except _language_prior.PreflightCancelled:
        logger.info("language_prior windows=%d shares=[] chosen=auto reason=cancelled", count)
        raise
    except Exception as exc:
        logger.warning("Language prior failed; using engine auto-detection: %s", exc, exc_info=True)
        logger.info("language_prior windows=%d shares=[] chosen=auto reason=fallback", count)
        return None
    logger.info(
        "language_prior windows=%d shares=%s chosen=%s reason=%s scores=%s",
        decision.window_count,
        ", ".join(f"{code}={share:.3f}" for code, share in list(decision.shares.items())[:4]),
        decision.language or "auto", decision.reason,
        ", ".join(f"{code}={score:.3f}" for code, score in decision.scores.items()),
    )
    if decision.error is not None:
        logger.warning("Language prior failed; using engine auto-detection: %s", decision.error,
                       exc_info=(type(decision.error), decision.error, decision.error.__traceback__))
    if decision.language is None:
        return None
    kwargs["language"] = decision.language
    if decision.reason == "verified_override":
        log(f"Auto language: using {decision.language} ({decision.probability:.0%} of sampled "
            "probability) after verifying the audio against the detected language.", log_cb)
    return decision


def _preload_mac_export(formats: Any) -> None:
    # PyInstaller reopens the executable for each lazy import. After a
    # bundle swap even a caught import can terminate the worker (SystemExit).
    import ctypes  # noqa: F401
    import encodings.ascii  # noqa: F401
    import encodings.utf_16_le  # noqa: F401
    from . import (  # noqa: F401
        _liveness_tick, alignment, chapters, collapse_rescue, convert, diarization, finish_hooks,
        hallucination, live_sidecar, llm, output_receipt, stats,
    )
    with suppress(ImportError):
        import psutil  # type: ignore[import-not-found]  # noqa: F401

    if isinstance(formats, list):
        from .writers import docx_writer, pdf_bidi, pdf_writer, smtv_docx_writer

        if "docx" in formats or "smtv_docx" in formats:
            import encodings.cp437  # noqa: F401
            with suppress(RuntimeError, OSError, AttributeError):
                docx = docx_writer._require_docx()
                if "docx" in formats and not docx_writer._template_bytes:
                    docx_writer._template_bytes = Path(docx.api._default_docx_path()).read_bytes()
            if "smtv_docx" in formats and not smtv_docx_writer._template_bytes:
                with suppress(OSError):
                    smtv_docx_writer._template_bytes = Path(smtv_docx_writer.template_path()).read_bytes()
        if "pdf" in formats:
            import encodings.mac_roman  # noqa: F401
            import encodings.utf_16_be  # noqa: F401
            with suppress(RuntimeError):
                pdf_writer._require_reportlab()
                pdf_bidi.engine()


# A worker runs one file at a time. Its control thread may take over a save
# only while the main thread is inside a native call with a stable prefix.
_cancel_lock = threading.Lock()


def _cancel_point(task: TranscriptionTask, save: Callable[[], bool] | None) -> None:
    with _cancel_lock:
        task.cancel_save = save


def _pull_segments(task: TranscriptionTask, rows: Iterable[Any], save: Callable[[], bool]) -> Iterator[Any]:
    iterator = iter(rows)
    while not task.cancelled:
        _cancel_point(task, save)
        try:
            row = next(iterator)
        except StopIteration:
            return
        finally:
            _cancel_point(task, None)
        yield row


def transcribe(
    task: TranscriptionTask,
    progress_cb: Callable[[int], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
    language_cb: Callable[[str, float], None] | None = None,
) -> None:
    task.empty_hint = ""
    task.resume_checkpoint_id = ""
    task.published_checkpoint_id = ""
    # QW-12 / audit B6: prefix every log message with the source
    # file basename so parallel-worker output stays attributable.
    # We wrap log_cb at the top of transcribe so every downstream
    # call (including the alt-backend dispatcher) inherits the
    # prefix without each call site having to manage it.
    _remember_task_device(task)
    _clue_phase(task, "worker.prepare")
    # The paired worker forwards only the generic timing notice, never file details.
    lan_notice = log_cb if getattr(task, "lan_code", "") else None
    log_cb = None if getattr(task, "lan_code", "") else _with_task_prefix(log_cb, task)
    if getattr(task, "cancelled", False):
        # Cancelled before it started (a control that overtook the dispatch,
        # or a lost parent): skip the model wait, vocal separation, ffprobe
        # and slicing that would run before the first cancel check.
        log("Task cancelled", log_cb)
        return
    # An earlier run's checkpoint of other media is kept aside first; then
    # remember which media this run starts on, so a later stat blip cannot
    # blank the identity stored in its checkpoints.
    probe = _choose_default_track(task, log_cb)
    if not getattr(task, "separate_channels", False):
        _protect_existing_checkpoint(task, log_cb)
    task._audio_end = None
    task._audio_delay = 0.0
    # Wrap the per-file work in ``_runtime_overrides_scope`` so any
    # ``.whisperproject.json`` mutation of the module-level ``config``
    # is reverted before the next file runs (audit P0-6). The scope
    # also returns the freshly-loaded ``runtime_cfg`` so the backend
    # dispatch below can read it without a second ``load_config``.
    with _runtime_overrides_scope(task) as runtime_cfg, ExitStack() as media:
        _note_run_identity(task)
        media.callback(setattr, task, "checkpoint_reader", None)
        # Backend dispatch — when the user has chosen a non-default
        # engine via config["transcribe_backend"], delegate to a backend
        # implementation. The original faster_whisper code below remains
        # the default path so the existing unit + smoke tests keep
        # working without monkeypatch churn.
        backend_name = (
            str(config.get("transcribe_backend")
                or runtime_cfg.get("transcribe_backend")
                or "faster_whisper").strip().lower()
        )
        if getattr(task, "lan_code", ""):
            _lan_pass(task, progress_cb, language_cb, lan_notice)
            return
        logger.info(
            "transcribe_backend=%s file=%s",
            backend_name, task.file_path,
        )
        if getattr(task, "separate_channels", False):
            if backend_name != "faster_whisper":
                raise ValueError("Separate channels require faster-whisper.")
            _checked_whisper_task(task, backend_name)
            channel_transcription.transcribe(task, runtime_cfg, progress_cb, log_cb, language_cb, media)
            return
        _checked_whisper_task(task, backend_name or "faster_whisper")
        if not _prepare_task_input(task, media):
            return
        if backend_name and backend_name != "faster_whisper":
            _transcribe_via_alt_backend(
                backend_name, task, progress_cb, log_cb, language_cb
            )
            return

        _whisper_pass(task, runtime_cfg, backend_name, progress_cb, log_cb, language_cb, probe=probe)


def _lan_pass(task: TranscriptionTask, progress_cb: Callable[[int], None] | None,
              language_cb: Callable[[str, float], None] | None,
              log_cb: Callable[[str], None] | None = None) -> None:
    from core.backends import lan_speech
    from core.task import source_unchanged

    if reason := lan_speech.refusal(task, config):
        raise lan_speech.Refused(reason)
    options = dict(model=config["whisper_model"], language=_normalize_language(task.language) or "",
                   translate=task.whisper_task == "translate", words=effective_word_timestamps(config))
    result = lan_speech.run(task, options, progress_cb or (lambda _: None))
    # The runtime override context restores both keys after this job.
    if slug := result.get("model"):
        config.update(whisper_model=slug, model={"name": slug})
    rows, language = result["segments"], result["language"]
    task.detected_language = language
    task._audio_end = result["duration"]
    _keep_finished_text(task, rows, language, None)
    if task.cancelled:
        return
    _report_audio_length(task, result["duration"])
    if not source_unchanged(task):
        raise RuntimeError("The selected file changed. Choose it again.")
    _guard_publication(task, rows, language)
    rows = _apply_corrections(rows, None)
    chapters: list[dict[str, Any]] = []
    if config.get("auto_chapters_enabled", True):
        from . import chapters as local_chapters
        chapters = local_chapters.build_chapters(
            rows, runner=None, cancelled=lambda: task.cancelled,
            min_chapter_seconds=float(config.get("chapter_min_seconds", 60.0)),
            gap_seconds=float(config.get("chapter_gap_seconds", 2.5)))
    if task.cancelled:
        return
    _clue_phase(task, "worker.output")
    task.no_speech = False
    _write_task_outputs(task, _task_output_base(task), rows, task.file_path, task.output_formats,
                        lang=_task_output_lang(task, language), audio_end=result["duration"], chapters=chapters)
    _note_no_speech(task, rows, None)
    _drop_finished_text(task)
    _record_transcript_stats(task, rows)
    if options["words"] and any(row.get("text") and not row.get("words") for row in rows):
        from app.i18n import _

        with suppress(Exception):
            log(_("Unavailable: {reason}", reason=_("Per-word timestamps")), log_cb)
    if language_cb:
        with suppress(Exception):
            language_cb(language, 0.0)


def _whisper_pass(
    task: TranscriptionTask, runtime_cfg: dict[str, Any], backend_name: str,
    progress_cb: Callable[[int], None] | None, log_cb: Callable[[str], None] | None,
    language_cb: Callable[[str, float], None] | None, *, side: channel_transcription.Side | None = None,
    probe: tuple[str, tuple[int, ...], float] | None = None,
) -> None:
    with ExitStack() as media:
        progress = JobProgress(progress_cb, diarization=bool(config.get("diarization_enabled", False)))
        progress_cb = progress.transcription

        _cancel_point(task, lambda: True)
        global MODEL
        lm_slot = getattr(_LM_RUNNER, "slot", None)  # a Whisper language model (ADR 0018)
        if lm_slot is None:
            _clue_phase(task, "worker.model")
            while not MODEL_READY:
                if MODEL_ERROR:
                    raise RuntimeError(MODEL_ERROR)
                if getattr(task, "cancelled", False):
                    # A cancel that lands while the (lazy) model reload is in
                    # flight must end the task now, like every other
                    # pre-decode stage — not pin the worker until the load
                    # finishes. Nothing has been decoded, so there is no
                    # checkpoint or output to preserve.
                    log("Task cancelled", log_cb)
                    return
                time.sleep(0.5)

            # Per-file backend re-resolution above can select the default
            # backend even when the worker started on an alt backend (in which
            # case MODEL is still None but MODEL_READY is True). Lazy-load the
            # default model now instead of crashing on `assert MODEL is not None`.
            _ensure_default_backend_loaded(log_cb)
        _cancel_point(task, None)
        _remember_task_device(task, whisper=True)

        # Optional separation of the voice from music. Returns the input path
        # unchanged when the feature is off or nothing worked.
        _clue_phase(task, "worker.prepare")
        source_before_processing = _source_before_processing(task)
        audio_path = _audio_input(task)
        task.vocal_render = ""
        if config.get("demucs_enabled", False):
            audio_path = _vocal_input(task, log_cb)
            if _stopped_early(task, log_cb, audio_path):
                return
        _note_input_origin(task, _audio_input(task), audio_path, "vocals")

        # The track probe also established that this exact input has audio.
        # Never carry an estimate over to a processed copy or another job.
        duration = task._input_duration if side and audio_path == _audio_input(task) else None
        if probe and audio_path == probe[0] and media_audio.probe_stamp(audio_path) == probe[1]:
            duration = probe[2]
        if not duration:
            duration = _prepare_transcription_audio(audio_path, log_cb)
        if duration > 0:
            task._input_duration = duration
        start = time.time()
        log(f"Processing: {task.file_path}", log_cb)

        assert (lm_slot.model if lm_slot is not None else MODEL) is not None
        base_model = _whisper_runner(task, log_cb=log_cb, language_check=True)
        base_pipeline = (lm_slot.pipeline if lm_slot is not None else PIPELINE) is not None
        want_words = effective_word_timestamps(config)

        transcribe_kwargs = _build_transcribe_kwargs(task)
        # Optional time-slice (Transcribe-tab time range): process only
        # [clip_start, clip_end]. The string below is just a clip-present
        # marker (the actual span is pre-sliced with ffmpeg further down,
        # never passed as clip_timestamps). The batched pipeline can't be
        # used for a clipped task, so it falls back to the plain model
        # (still fast for a short slice).
        clip = _clip_timestamps_arg(task)
        use_batched = base_pipeline and clip is None and _whisper_has_segmentation(transcribe_kwargs)
        runner = _whisper_runner(task, batched=use_batched, log_cb=log_cb)
        draft = CueStream(task)
        runner.before_retry = draft.restart
        if use_batched:
            transcribe_kwargs["batch_size"] = int(config.get("batch_size", 16))
        pair = mixed_language_pair(task)
        capture = None
        if (not use_batched and not pair and want_words and transcribe_kwargs.get("hotwords")
                and not _DEVICE_DOWNGRADED and not getattr(task, "resume_from_checkpoint", "")
                and transcribe_kwargs.get("task") != "translate" and config.get("hallucination_detect_enabled", True)):
            from .hallucination import HintCapture
            capture = runner.hint_capture = HintCapture()
            media.callback(capture.clear)
        if pair:
            log(f"Mixed-language audio: each stretch is transcribed as {pair[0]} or {pair[1]}", log_cb)
        # NOTE: a time range is NOT passed as clip_timestamps (that makes
        # faster-whisper decode the WHOLE file — it hung on a multi-hour
        # input). It is handled by pre-slicing just below; see _clip_slice_path.

        # Progress is measured against the clip span — segment timestamps
        # stay on the original timeline, so without this the bar would
        # barely move when slicing a few minutes out of a long file.
        _clip_start_s = float(getattr(task, "clip_start", None) or 0.0)
        _clip_end_v = getattr(task, "clip_end", None)
        progress_span = (
            float(_clip_end_v) - _clip_start_s
            if (_clip_end_v and float(_clip_end_v) > _clip_start_s)
            else max(0.0, duration - _clip_start_s)
        )
        _report_audio_length(task, progress_span)

        # Time range: pre-slice the [clip_start, clip_end] span with a fast
        # ffmpeg -ss seek and transcribe ONLY that slice — not clip_timestamps,
        # which decodes the whole file (it hung on a multi-hour input). The
        # slice is only read during runner.transcribe(); delete it right after.
        # Results are shifted back by +clip_start to stay on the original
        # timeline, and outputs keep the original file's base name.
        _ts_offset = 0.0
        _clip_slice_path = ""
        if clip is not None:
            _clip_end_arg = (
                float(_clip_end_v)
                if (_clip_end_v and float(_clip_end_v) > _clip_start_s)
                else None
            )
            _clip_slice_path = _cut_time_range(
                audio_path, _clip_start_s, _checkpoint.scratch_dir(), _clip_end_arg)
            _note_input_origin(task, audio_path, _clip_slice_path, "slice")
            audio_path = _clip_slice_path
            _ts_offset = _clip_start_s
            if duration and _clip_start_s >= duration:
                progress_span = _range_after_end(_clip_slice_path, _clip_start_s, duration)
                duration = _clip_start_s + progress_span
            elif _pcm_duration(_clip_slice_path, include_empty=True) == 0:
                # The file ends before its announced length.
                _remove_quietly(_clip_slice_path)
                raise RuntimeError(
                    "The selected time range contains no audio — nothing to transcribe. Pick an earlier start.")

        # Adaptive denoise, after any clip slice so a time range only pays
        # for the span it actually transcribes. A clipped run denoises the
        # slice (transient, uncached); a full run denoises + caches the file.
        _before_denoise = audio_path
        audio_path, _denoise_tmp = _maybe_denoise(
            audio_path,
            duration=progress_span or duration,
            transient=bool(_clip_slice_path),
            log_cb=log_cb,
        )
        if _stopped_early(task, log_cb, audio_path, _clip_slice_path, _denoise_tmp):
            return
        _note_input_origin(task, _before_denoise, audio_path, "denoised")

        # Speed meter on the source timeline (segments are shifted back by
        # the clip offset). Started after the slice/denoise pre-processing;
        # the engine's own VAD + language detection inside transcribe()
        # count as decode time.
        # Its end is the range end capped at the probed length: a start-only
        # range runs to the end of the file (not start + whole duration),
        # and an end typed past the file cannot inflate the final speed.
        _meter_end = float(duration or 0.0)
        if _clip_end_v and float(_clip_end_v) > _clip_start_s:
            _meter_end = (
                min(_meter_end, float(_clip_end_v)) if _meter_end > 0.0
                else float(_clip_end_v)
            )
        meter = _speed_meter.SpeedMeter(_meter_end, _clip_start_s)
        meter.start()
        _clue_phase(task, "worker.language")
        _cancel_point(task, lambda: True)
        try:
            check_decode_input = audio_input_guard(audio_path, require_stamp=True)
            _wait_while_paused(task, meter)
            if task.cancelled:
                raise _language_prior.PreflightCancelled()
            _check_processed_source(task, source_before_processing)
            # audio_path already represents the clip/denoised input. Cap the
            # span on the source timeline so no sample can run past the clip.
            check_decode_input()
            prior = _apply_language_prior(
                task, base_model, audio_path, _meter_end - _clip_start_s,
                runtime_cfg, transcribe_kwargs, log_cb, backend_name=backend_name,
            )
            _wait_while_paused(task, meter)
            if task.cancelled:
                raise _language_prior.PreflightCancelled()
            _check_processed_source(task, source_before_processing)
            check_decode_input()
            # faster-whisper runs the VAD inside transcribe(), before it
            # returns the lazy iterator, so the window scope covers it.
            with _vad_window.windowed_vad(_vad_window_seconds()):
                segments, info = runner.transcribe(audio_path, **transcribe_kwargs)
            _remember_empty_reason(
                task, info, vad_active=transcribe_kwargs.get("vad_filter") is True, mixed=bool(pair),
            )
        except BaseException as exc:
            # If the backend fails before returning its lazy segment iterator,
            # the temporary inputs are still ours to clean up immediately.
            for _tmp in (_clip_slice_path, _denoise_tmp):
                if not _tmp:
                    continue
                try:
                    os.remove(_tmp)
                except OSError:
                    pass
            if isinstance(exc, _language_prior.PreflightCancelled):
                log("Task cancelled", log_cb)
                return
            raise
        _cancel_point(task, None)
        _clue_phase(task, "worker.segments")
        _report_damage(audio_path, log_cb, 0.0 if clip is not None else max(
            duration, _wave_header_seconds(_audio_input(task))))
        _remember_audio_end(task, audio_path, info, offset=_ts_offset)
        audio_end = task._audio_end
        if audio_end is not None:
            meter.end_pos = audio_end
            progress_span = max(0.0, audio_end - _clip_start_s)
        if _ts_offset:
            segments = _shift_segments(segments, _ts_offset)

        lang_code = prior.language if prior and prior.language is not None else str(getattr(info, "language", "") or "")
        lang_prob = prior.probability if prior else float(getattr(info, "language_probability", 0.0) or 0.0)
        if not 0 <= lang_prob <= 1:
            lang_prob = 0.0
        if lang_code:
            # Audit B10: warn the user when language detection was a
            # low-confidence guess. Whisper has been known to return
            # "Welsh" at 5 % confidence for ambient noise; downstream
            # tools then tag the SRT with the wrong language code.
            if lang_prob < 0.5:
                log(
                    f"Language detected as {lang_code}, not sure ({lang_prob:.0%}).",
                    log_cb,
                )
                logger.warning(
                    "language_detection_low_confidence file=%s language=%s "
                    "probability=%.3f",
                    task.file_path, lang_code, lang_prob,
                )
            if language_cb:
                try:
                    language_cb(lang_code, lang_prob)
                except Exception:
                    logger.exception("language_cb raised")
            if hasattr(task, "detected_language"):
                task.detected_language = lang_code
                task.language_probability = lang_prob

        base = _task_output_base(task)

        # Resume support: periodic checkpoint cadence. Track the
        # monotonic time of the last write and the segment count
        # since the last write; whichever threshold fires first
        # triggers a new write. See module constants for the values.
        last_checkpoint_time = time.monotonic()
        segments_since_checkpoint = 0
        # An unsure guess still counts: a second one could change the language half way.
        pinned = lang_code if 0 < lang_prob <= 1 else ""
        detected_lang_so_far = lang_code
        lang_prob_so_far = lang_prob

        # Repetition-loop guard (core.loop_guard). A restart decodes the rest
        # again without the previous text as a prompt; the batched pipeline
        # never uses that prompt, so it only drops repeats.
        _guard_stats = _loop_guard.LoopGuardStats()
        _guard_tmp: list[str] = []
        may_decode = functools.partial(_may_decode, task, meter, draft)
        runner.before_pull = may_decode
        segments = _loop_guard.guard_repeats(
            segments,
            limit=_loop_guard.repeat_limit(config),
            restart=(
                None if use_batched else _loop_guard_restart(
                    runner, audio_path, transcribe_kwargs, _ts_offset,
                    pinned, _guard_tmp, check_decode_input,
                    on_restart=draft.restart,
                )
            ),
            on_event=lambda m: log(m, log_cb),
            stats=_guard_stats,
            ticks=True,
            cancelled=lambda: not may_decode(),
            passthrough=lambda: not runner.retry_enabled or getattr(runner, "_timing_tail_seen", False),
        )

        segments_data: list[dict[str, Any]] = []
        decode_cursor = 0.0
        # Set once the whole file is transcribed and saved, so a cancel during
        # the post steps keeps the checkpoint marked as complete.
        transcript_complete = False
        # The recognised lines: the post steps correct the text of segments_data, and
        # a resume runs them again.
        recognised: list[dict[str, Any]] | None = None

        def _save_before_retry() -> None:
            _cancel_point(task, None)  # retry owns the checkpoint and may start ffmpeg
            task.empty_hint = ""  # The first pass no longer describes the whole decode.
            draft.restart()
            if side is not None and segments_data:
                side.prefix(segments_data, decode_cursor)
            elif segments_data and clip is None:
                _write_periodic_checkpoint(
                    task, segments_data, decode_cursor,
                    detected_lang_so_far, lang_prob_so_far, log_cb,
                )

        runner.before_retry = _save_before_retry

        def _handle_cancelled() -> bool:
            if not task.cancelled:
                return False
            # A cancellation can arrive after the final segment, or an empty
            # iterator can finish after cancellation. Preserve resumable work
            # and never turn that request into a successful empty output.
            if side is not None and segments_data:
                side.prefix(segments_data, decode_cursor)
            elif segments_data and clip is None:
                _write_periodic_checkpoint(
                    task,
                    segments_data if recognised is None else recognised,
                    decode_cursor,
                    detected_lang_so_far,
                    lang_prob_so_far,
                    log_cb,
                    transcription_completed=transcript_complete,
                )
            if side is not None:
                side.keep_prefix(task)
                return True
            _keep_interrupted_text(task, segments_data, detected_lang_so_far, log_cb,
                                   clipped=clip is not None, corrected=transcript_complete)
            log("Task cancelled", log_cb)
            return True

        try:
            # faster-whisper returns a lazy generator. Keep the slice alive
            # until iteration finishes, not merely until transcribe() returns.
            for seg in _pull_segments(task, segments, _handle_cancelled):
                if _handle_cancelled():
                    return
                _wait_while_paused(task, meter, draft)
                if _handle_cancelled():
                    return

                percent = _decode_percent(float(seg.end) - _clip_start_s, progress_span)
                # The decoded media length is authoritative for speed readouts.
                pos = float(seg.end)
                meter.update(min(pos, audio_end) if audio_end is not None else pos)
                _publish_speed(task, meter)
                if isinstance(seg, _loop_guard.LoopGuardTick):
                    # A dropped loop copy: cancel, pause and progress only.
                    if progress_cb:
                        progress_cb(percent)
                    continue
                decoded = _guarded_segment_to_dict(seg, want_words, _guard_stats, batched=use_batched)
                if capture:
                    if getattr(seg, "temperature", 0):
                        capture.clear()
                    capture.consider(decoded, getattr(seg, "words", None))
                bounded = [decoded]
                # Publish to the resumable prefix only after validation. The
                # raw recovery keeps the rejected cue; the exception handler
                # must checkpoint only the already accepted text and cursor.
                _enforce_decoded_audio_end(
                    task, bounded, recovery=lambda: segments_data + [decoded], remaining=segments,
                    convert=lambda raw: _guarded_segment_to_dict(raw, want_words, _guard_stats, batched=use_batched),
                    runner=runner, log_cb=log_cb,
                )
                if bounded:
                    cue = bounded[0]
                    log(f"[{percent}%] {fmt(cue['start'])} --> {fmt(cue['end'])} | {cue['text']}",
                        log_cb)
                if progress_cb:
                    progress_cb(percent)
                if not bounded:
                    continue
                segments_data.append(bounded[0])
                draft.append(len(segments_data) - 1, bounded[0])
                decode_cursor = max(decode_cursor, segment_decode_end(seg, float(bounded[0]["end"])))
                segments_since_checkpoint += 1

                now = time.monotonic()
                # No checkpoints for a clipped run: the checkpoint is keyed to
                # the whole file with no clip marker, so a later resume would
                # transcribe past clip_end. Clips are short — no resume needed.
                if (side or clip is None) and (
                    segments_since_checkpoint >= _CHECKPOINT_EVERY_N_SEGMENTS
                    or (now - last_checkpoint_time) >= _CHECKPOINT_EVERY_N_SECONDS
                ):
                    if side:
                        side.prefix(segments_data, decode_cursor)
                    else:
                        _write_periodic_checkpoint(
                            task, segments_data, decode_cursor, detected_lang_so_far,
                            lang_prob_so_far, log_cb, periodic=True,
                        )
                    last_checkpoint_time = time.monotonic()
                    segments_since_checkpoint = 0
            draft.flush()
            # ADR 0017: read suspect spans while the slice or denoised input still exists.
            if segments_data and not task.cancelled:
                def check_rescue_input() -> None:
                    check_decode_input()
                    _check_processed_source(task, source_before_processing)

                rescued_segments = _rescue_collapsed(
                    task, segments_data, audio_path, transcribe_kwargs, want_words,
                    pinned, float(getattr(info, "duration", 0.0) or 0.0), log_cb,
                    before_piece=lambda: _wait_while_paused(task, meter),
                    check_input=check_rescue_input,
                    original_audio=_before_denoise,
                )
                _enforce_audio_end(task, rescued_segments, log_cb=log_cb)
                decode_cursor = _position_after_rescue(segments_data, rescued_segments, decode_cursor)
                if rescued_segments is not segments_data:
                    if capture:
                        capture.clear()
                    draft.restart(whole=True)
                    draft.replay(rescued_segments)
                segments_data = rescued_segments
        except BaseException:
            # A decoder error mid-file: keep what was decoded since the last
            # periodic checkpoint before the error reaches the worker, including
            # when cancellation arrived while that error was being raised.
            if side is not None and segments_data:
                side.prefix(segments_data, decode_cursor)
            elif segments_data and clip is None:
                _write_periodic_checkpoint(
                    task,
                    segments_data,
                    decode_cursor,
                    detected_lang_so_far,
                    lang_prob_so_far,
                    log_cb,
                )
            if side is not None:
                raise
            if clip is not None and not task.cancelled:
                _keep_finished_text(task, segments_data, detected_lang_so_far, log_cb)
            else:
                _keep_interrupted_text(task, segments_data, detected_lang_so_far, log_cb,
                                       clipped=clip is not None)
            raise
        finally:
            draft.close()
            # The iterator may perform the real decode during iteration, so
            # remove the temporary inputs only after the loop is finished (or
            # if iteration/cancellation raises).
            _close_iterator_quietly(segments)
            for _tmp in (_clip_slice_path, _denoise_tmp, *_guard_tmp):
                if not _tmp:
                    continue
                try:
                    os.remove(_tmp)
                except OSError:
                    pass
            _log_loop_guard_summary(_guard_stats, log_cb)

        if _handle_cancelled():
            return
        _finish_speed(task, meter)
        deferred: list[BaseException] = []
        segments_data = _tidy_for_corrections(segments_data, deferred)

        if side is not None:
            side.save(segments_data, lang_code, lang_prob)
            if deferred:
                _check_mac_import(deferred[0])
            return

        # Save first: the post steps (diarisation, alignment) run native code
        # that can crash the process, so persist the finished transcript as a
        # completed checkpoint before them; resume then only redoes the post
        # steps and writes the outputs.
        if segments_data and clip is None:
            transcript_complete = True
            _write_periodic_checkpoint(
                task, segments_data, decode_cursor,
                lang_code, lang_prob,
                log_cb, transcription_completed=True,
            )
        transcript_complete = bool(segments_data)
        _keep_finished_text(task, segments_data, lang_code, log_cb)
        if deferred:
            _check_mac_import(deferred[0])

        _clue_phase(task, "worker.postprocess")
        # Speaker diarization (opt-in) + word-level alignment (opt-in).
        detected_lang = lang_code
        del segments, runner, base_model, base_pipeline, info
        gc.collect()
        _guard_publication(task, segments_data, detected_lang)
        recognised = list(segments_data)
        _review_script(task, segments_data, log_cb, "faster_whisper")
        speaker_count = _run_post_pipeline(task, segments_data, detected_lang, log_cb, progress.diarization)
        if capture and not _DEVICE_DOWNGRADED and not _guard_stats.restarts:
            capture.mark(segments_data)

        if _handle_cancelled():
            return

        task.no_speech = False
        _enforce_audio_end(task, segments_data, log_cb=log_cb)
        _clue_phase(task, "worker.output")
        written = _write_task_outputs(
            task, base,
            segments_data,
            task.file_path,
            getattr(task, "output_formats", None),
            lang=_task_output_lang(task, detected_lang),
            speaker_count=speaker_count,
            chapters=getattr(task, "_chapters_for_writer", None) or [],
            audio_end=getattr(task, "_audio_end", None),
            log_cb=log_cb,
        )
        # Hand the real written paths to the UI (history + Last-result
        # card) so it never has to re-derive names from config — that
        # missed docx/pdf and the de-duped "name (1).srt" form.
        task.output_paths = written
        _note_no_speech(task, segments_data, log_cb)
        _record_transcript_stats(task, segments_data)
        log(f"Wrote {len(written)} output file(s): {', '.join(os.path.basename(p) for p in written)}",
            log_cb)

        # On success the partial is no longer useful — delete it so
        # the next "Re-run" doesn't accidentally resume from a stale
        # checkpoint of the previous (now-complete) run. Only for a
        # whole-file run: a clipped run never writes a checkpoint (keyed
        # to the whole file with no clip marker), so deleting here would
        # wipe an unrelated partial from a cancelled whole-file job.
        if clip is None:
            _clear_finished_checkpoint(task)
        _drop_finished_text(task)

        progress.finish()

        elapsed = time.time() - start
        log(f"Done in {elapsed:.2f}s", log_cb)


def _transcribe_via_alt_backend(
    backend_name: str,
    task: TranscriptionTask,
    progress_cb: Callable[[int], None] | None,
    log_cb: Callable[[str], None] | None,
    language_cb: Callable[[str, float], None] | None,
    backend: Any = None,
    prior: list[dict[str, Any]] | None = None,
    prepared_audio: str | None = None,
    checkpoint: dict[str, Any] | None = None,
) -> None:
    """Drive a non-default backend through the same writers + diarisation.

    ``backend``: an already-loaded backend to use instead of the cached one for ``backend_name``
    (the web/LAN language-model slot).
    """
    if mixed_language_pair(task):
        raise RuntimeError("Transcribing in two languages requires Faster-Whisper. Switch engines and retry.")
    progress = JobProgress(progress_cb, diarization=bool(config.get("diarization_enabled", False)))
    progress_cb = progress.transcription
    _clue_phase(task, "worker.model")
    if backend is None:
        backend = _get_alt_backend(backend_name, log_cb)
    _remember_task_device(task, backend)

    _clue_phase(task, "worker.prepare")
    source_before_processing = _source_before_processing(task)
    if prepared_audio is not None:
        # Resume has already verified the stem or the original raw fallback.
        audio_path = prepared_audio
    else:
        audio_path = _audio_input(task)
        task.vocal_render = ""
        if config.get("demucs_enabled", False):
            audio_path = _vocal_input(task, log_cb)
            if _stopped_early(task, log_cb, audio_path):
                return
    _note_input_origin(task, _audio_input(task), audio_path, "vocals")

    duration = _prepare_transcription_audio(audio_path, log_cb)
    # What a paid engine may plan for: the decoded copy, or the slice of an open range, can
    # hold more than the file announced (the backend sends only a small rest unasked).
    announced = 0.0
    readable = media_audio.cut_source(audio_path)
    if readable != audio_path:
        # The engines read their pieces with FFmpeg, which leaves out parts of this file.
        _report_damage(audio_path, log_cb)
        audio_path, announced = readable, duration
        duration = _pcm_duration(readable) or duration
    if duration > 0:
        task._input_duration = duration
    start = time.time()
    log(f"Processing ({backend_name}): {task.file_path}", log_cb)

    want_words = effective_word_timestamps(config)
    vad_params = _vad_parameters()

    # Optional Transcribe-tab time range. Alt backends have no
    # clip_timestamps parameter (see core/backends/base.py), so honour a
    # clip by transcribing a sliced temp WAV and shifting the returned
    # segments back onto the original timeline (mirrors the resume path).
    # Without this a clipped alt-backend run silently transcribed AND
    # wrote the WHOLE file. A clipped run takes no checkpoint — the
    # checkpoint is keyed to the whole file with no clip marker.
    clip_start_s = float(getattr(task, "clip_start", None) or 0.0)
    _clip_end_v = getattr(task, "clip_end", None)
    clip_end_s = float(_clip_end_v) if _clip_end_v else 0.0
    is_clipped = clip_start_s > 0.0 or clip_end_s > 0.0
    if is_clipped:
        announced = 0.0 if clip_end_s else (announced or duration) - clip_start_s
    transcribe_path = audio_path
    slice_to_clean: str | None = None
    if is_clipped:
        try:
            slice_to_clean = _cut_time_range(
                audio_path, clip_start_s, _checkpoint.scratch_dir(),
                clip_end_s if clip_end_s > clip_start_s else None)
        except RuntimeError as e:
            raise RuntimeError(
                f"Could not extract the selected time range for the "
                f"{backend_name} backend: {e}"
            ) from e
        _note_input_origin(task, transcribe_path, slice_to_clean, "slice")
        transcribe_path = slice_to_clean
        # Same guard as the faster-whisper path. Checked on the slice: the
        # announced length can be shorter than the recording.
        if duration and clip_start_s >= duration:
            _range_after_end(slice_to_clean, clip_start_s, duration)
        # Seeking past EOF can produce a valid WAV containing no frames
        # even when the source probe gave no warning. A zero duration
        # normally asks a cloud backend to plan an unknown-length job.
        measured = _pcm_duration(slice_to_clean, include_empty=True)
        if measured == 0:
            _remove_quietly(slice_to_clean)
            raise RuntimeError(
                "The selected time range contains no audio — nothing to "
                "transcribe. Pick an earlier start."
            )
        estimated_end = duration
        if clip_end_s > clip_start_s:
            estimated_end = min(duration, clip_end_s) if duration > 0 else clip_end_s
        duration = measured if measured is not None else max(0.0, estimated_end - clip_start_s)
    _report_audio_length(task, duration)

    # Noise hurts every engine, not just faster-whisper — whisper.cpp and
    # the cloud backends get the same pre-process.
    before_denoise = transcribe_path
    transcribe_path, denoise_to_clean = _maybe_denoise(
        transcribe_path,
        duration=duration,
        transient=bool(slice_to_clean),
        log_cb=log_cb,
    )
    if _stopped_early(task, log_cb, transcribe_path, slice_to_clean, denoise_to_clean):
        return
    _note_input_origin(task, before_denoise, transcribe_path, "denoised")
    _remember_audio_end(task, transcribe_path, offset=clip_start_s if is_clipped else 0.0)
    if is_clipped and task._audio_end is not None:
        # The backend chunk plan, speed and local usage all need the same
        # span, even if the requested end was well beyond the last frame.
        duration = max(0.0, task._audio_end - clip_start_s)
    planned = duration
    if backend_name in ("cloud_stt", "google_cloud_stt") and 0 < announced < duration:
        planned = announced

    from .backends.base import PartialResultError
    from .backends.cloud_stt import fit_to_audio

    def fit_model_clocks(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Gemini invents its clocks: lines past the end are speech, not padding.
        end = _positive_duration(getattr(task, "_audio_end", None))
        if backend_name != "cloud_stt" or end is None:
            return rows
        return fit_to_audio(rows, end, start=clip_start_s if is_clipped else 0.0)

    # Alternative engines return all segments at once: no live speed or
    # time left, only the final average. The clock stops while the engine
    # reports the task paused (it polls ``paused`` in its wait loop).
    meter = _speed_meter.SpeedMeter(duration)
    task.speed_live = False

    def _paused_for_backend() -> bool:
        if _task_paused(task):
            meter.pause()
            return True
        meter.resume()
        return False

    _clue_phase(task, "worker.segments")
    if _stopped_early(task, log_cb, transcribe_path, slice_to_clean, denoise_to_clean):
        return
    meter.start()
    # Check before entering the backend's accounting scope. A cached
    # engine can still carry the preceding job's completed duration.
    try:
        _check_processed_source(task, source_before_processing)
    except (OSError, RuntimeError):
        for temporary in (slice_to_clean, denoise_to_clean):
            if temporary:
                _remove_quietly(temporary)
        raise
    try:
        try:
            scribe_cleanup: list[Callable[[], None]] = []
            extra: dict[str, Any] = {}
            spoken = _normalize_language(getattr(task, "language", None))
            if backend_name == "scribe":
                extra["on_saved"] = scribe_cleanup.append
                extra["consent"] = task.scribe_consent
                extra["approved_seconds"] = task.scribe_seconds
                extra["reconfirm"] = task.scribe_reconfirm
                task.scribe_seconds = 0
                extra["check_source"] = lambda: _check_processed_source(task, source_before_processing)
                task.scribe_consent = False
            if backend_name in ("tinyasr", "kirinki"):
                from .language_models import tiny_language

                # As picked: it also writes languages Whisper does not know.
                spoken = getattr(task, "language", None) or None
                if not is_clipped:
                    extra["prior"] = prior
                    extra["checkpoint"] = lambda rows: _write_periodic_checkpoint(
                        task, rows, rows[-1]["end"], tiny_language(spoken), 0.0, log_cb, periodic=True)
            segments_data, lang_info = backend.transcribe_to_segments(
                transcribe_path,
                **extra,
                language=spoken,
                want_words=want_words,
                vad_parameters=vad_params,
                initial_prompt=config.get("initial_prompt") or None,
                hotwords=config.get("hotwords") or None,
                batch_size=int(config.get("batch_size", 16)),
                progress_cb=progress_cb,
                log_cb=log_cb,
                cancelled=lambda: bool(task.cancelled),
                paused=_paused_for_backend,
                duration=planned,
            )
        except PartialResultError as partial:
            # A paid cloud run died after some chunks. Cloud engines cannot
            # resume (and a checkpoint keyed to the source would overwrite a
            # faster-whisper one), so keep the finished text as a plain
            # subtitle file next to the source, then report the failure.
            if partial.segments:
                # The segments are relative to the slice of a clipped run:
                # put them on the source's timeline like a finished run.
                if is_clipped:
                    _offset_segments(partial.segments, clip_start_s)
                detail = _save_partial_subtitles(
                    task, fit_model_clocks(partial.segments), log_cb, partial.language)
                partial.args = (f"{partial} {detail}",)
            else:
                task.output_paths = _WrittenOutputs()
            raise
        _report_damage(transcribe_path, log_cb, 0.0 if is_clipped else max(
            duration, _wave_header_seconds(_audio_input(task))))
        # Shift slice-relative timestamps back onto the original timeline.
        if is_clipped:
            _offset_segments(segments_data, clip_start_s)
        segments_data = fit_model_clocks(segments_data)
    finally:
        # Count completed requests even on Stop, a partial result or a
        # subsequent export failure. Never bill the unsubmitted remainder.
        if backend_name == "cloud_stt":
            _accumulate_cloud_minutes(getattr(backend, "completed_seconds", 0.0), log_cb)
        for _tmp in (slice_to_clean, denoise_to_clean):
            if not _tmp:
                continue
            try:
                os.unlink(_tmp)
            except OSError:
                pass

    if backend_name in ("whisper_cpp", "nvidia_asr", "tinyasr", "kirinki"):
        from app.i18n import _

        missing_words = want_words and any(
            str(s.get("text") or "").strip() and not s.get("words") for s in segments_data
        )
        unavailable = [_("Per-word timestamps")] if missing_words else []
        if str(config.get("hotwords") or "").strip():
            unavailable.append(_("Names and unusual words"))
        if backend_name in ("nvidia_asr", "tinyasr", "kirinki") and str(config.get("initial_prompt") or "").strip():
            unavailable.append(_("Initial prompt"))
        if unavailable:
            log(backend_name + " — " + _("Unavailable: {reason}", reason=", ".join(unavailable)), log_cb)

    if lang_info.language:
        if language_cb:
            try:
                language_cb(lang_info.language, lang_info.probability)
            except Exception:  # noqa: BLE001
                pass
        if hasattr(task, "detected_language"):
            task.detected_language = lang_info.language
            task.language_probability = lang_info.probability

    def keep_stopped_cloud_text(*, corrected: bool = False) -> bool:
        # Both chunked cloud engines can stop by returning normally.
        # Their prefixes cannot resume, and clips never get checkpoints.
        if backend_name not in ("cloud_stt", "google_cloud_stt", "scribe"):
            return False
        if segments_data:
            _save_partial_subtitles(
                task, segments_data, log_cb, str(lang_info.language or ""), corrected=corrected)
        else:
            task.output_paths = _WrittenOutputs()
        return True

    _enforce_audio_end(task, segments_data, log_cb=log_cb)
    if task.cancelled:
        cloud_saved = keep_stopped_cloud_text()
        if not cloud_saved and segments_data and not is_clipped:
            _write_periodic_checkpoint(
                task,
                segments_data,
                float(segments_data[-1].get("end", 0.0)),
                str(lang_info.language or ""),
                float(getattr(lang_info, "probability", 0.0) or 0.0),
                log_cb,
            )
        if not cloud_saved:
            _keep_interrupted_text(task, segments_data, str(lang_info.language or ""), log_cb,
                                   clipped=is_clipped)
        log("Task cancelled", log_cb)
        return
    _finish_speed(task, meter)

    # Single checkpoint right after the backend returns — covers a
    # crash during the post-pipeline (diarisation can run for
    # minutes on long files). Skipped for a clipped run.
    if segments_data and not is_clipped:
        _write_periodic_checkpoint(
            task,
            segments_data,
            float(segments_data[-1].get("end", 0.0)),
            str(lang_info.language or ""),
            float(getattr(lang_info, "probability", 0.0) or 0.0),
            log_cb,
            transcription_completed=True,
        )
    _keep_finished_text(task, segments_data, str(lang_info.language or ""), log_cb)

    base = _task_output_base(task) if getattr(task, "retry_output_id", "") else os.path.splitext(task.file_path)[0]
    # Defensive str cast: backends may emit None for language when
    # they couldn't detect. The faster_whisper path already
    # normalises via str(getattr(info, "language", "") or "")
    # at the call site — mirror that defensive style here so
    # downstream consumers (writer template, post-pipeline) never
    # see "None" as a stringified language code.
    detected_lang = str(lang_info.language or "")
    _clue_phase(task, "worker.postprocess")
    _guard_publication(task, segments_data, detected_lang)
    if prior is None or checkpoint is not None:
        _review_script(task, segments_data, log_cb, backend_name, checkpoint)
    speaker_count = _run_post_pipeline(task, segments_data, detected_lang, log_cb, progress.diarization,
                                       native_speakers=backend_name == "scribe")

    # Cancellation can arrive while the post-pipeline runs — diarisation on
    # a long file takes minutes, which is exactly why a checkpoint is
    # written above before it starts. Mirror transcribe() and
    # resume_transcription(): a cancelled run must not write successful
    # outputs or delete the checkpoint that still holds its partial work.
    # Keep paid text accessible even for a clip or an expiring server upload.
    if task.cancelled:
        if keep_stopped_cloud_text(corrected=True):
            if task.output_paths:
                _drop_finished_text(task)
        else:
            _keep_interrupted_text(task, segments_data, detected_lang, log_cb,
                                   clipped=is_clipped, corrected=True)
        log("Task cancelled", log_cb)
        return

    task.no_speech = False
    _enforce_audio_end(task, segments_data, log_cb=log_cb)
    _clue_phase(task, "worker.output")
    written = _write_task_outputs(
        task, base,
        segments_data,
        task.file_path,
        getattr(task, "output_formats", None),
        lang=detected_lang,
        speaker_count=speaker_count,
        chapters=getattr(task, "_chapters_for_writer", None) or [],
        audio_end=getattr(task, "_audio_end", None),
        log_cb=log_cb,
    )
    task.output_paths = written
    _note_no_speech(task, segments_data, log_cb)
    _record_transcript_stats(task, segments_data)
    log(
        f"Wrote {len(written)} output file(s): "
        f"{', '.join(os.path.basename(p) for p in written)}",
        log_cb,
    )
    # Success — drop the partial. Only for a whole-file run: a clipped
    # run never writes a checkpoint, so deleting would wipe an unrelated
    # whole-file partial (same key, no clip marker).
    if not is_clipped:
        _clear_finished_checkpoint(task)
    if written and not getattr(written, "missing_glyphs", False):
        for discard in scribe_cleanup:
            discard()
    _drop_finished_text(task)
    progress.finish()
    elapsed = time.time() - start
    log(f"Done in {elapsed:.2f}s", log_cb)


def _accumulate_cloud_minutes(
    duration_seconds: float, log_cb: Callable[[str], None] | None
) -> None:
    """Add ``duration_seconds`` to ``cloud_stt_minutes_used`` and persist.

    Changes config.json in one locked transaction (``update_config``) so a
    concurrent worker / UI save isn't clobbered, then updates the in-memory module config too
    so a follow-up read in this process sees the new total. Best-effort:
    a persistence error is logged, never raised (it must not fail a
    successful transcription).
    """
    if duration_seconds <= 0:
        return
    minutes = duration_seconds / 60.0
    try:
        from .config import update_config
        totals: list[float] = []

        def _add(disk_cfg: dict[str, Any]) -> None:
            try:
                prior = float(disk_cfg.get("cloud_stt_minutes_used") or 0.0)
            except (TypeError, ValueError):
                prior = 0.0
            totals.append(round(prior + minutes, 4))
            disk_cfg["cloud_stt_minutes_used"] = totals[-1]

        # One locked read-modify-write of the file: the app's own save of
        # its older copy cannot revert it, and two workers cannot lose one.
        update_config(_add)
        new_total = totals[-1]
        config["cloud_stt_minutes_used"] = new_total
        log(f"Cloud minutes used this file: {minutes:.2f} "
            f"(total {new_total:.1f}).", log_cb)
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not persist cloud_stt_minutes_used: %s", e)


def _maybe_denoise(
    audio_path: str,
    *,
    duration: float = 0.0,
    transient: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[str, str]:
    """Optional adaptive denoise pre-process. Returns ``(path, temp_to_delete)``.

    ``core.denoise`` measures the audio first and returns the input
    untouched whenever denoising would not help (already clean) or could
    not be verified as safe, so this is safe to call unconditionally.

    ``transient=True`` is for an input that is itself a temp file (a
    pre-sliced clip): caching a render keyed to a path
    that will not exist next run is pure waste, so the render is written
    beside the slice and handed back as the second element for the
    caller to delete.

    The second element is ``""`` whenever nothing needs cleaning up —
    including the cached case, where the cache owns the file.
    """
    if not config.get("denoise_enabled", False):
        return audio_path, ""
    try:
        from . import denoise as _dn

        out = _dn.denoise_audio(
            audio_path,
            enabled=True,
            level=str(config.get("denoise_level", "auto") or "auto"),
            duration_s=duration,
            cache=not transient,
            work_dir=_checkpoint.scratch_dir() if transient else None,
            log=log_cb,
        )
    except Exception as e:  # noqa: BLE001
        log(f"WARN: Denoise pre-process failed (using original audio): {e}", log_cb)
        return audio_path, ""
    if out == audio_path:
        return audio_path, ""
    return out, (out if transient else "")


def _wait_for_preparation(task: TranscriptionTask) -> None:
    """The speed clock has not started while preparing the sound."""
    while _task_paused(task):
        time.sleep(0.2)


def _stopped_early(task: TranscriptionTask, log_cb: Callable[[str], None] | None,
                   prepared: str, *temp_files: str | None) -> bool:
    """Whether Cancel came while the audio was prepared. An optional step that a cancel stops
    gives back the original audio, so its result does not tell."""
    if task.paused:
        # A cache path can be replaced while the original recording stays unchanged.
        check_prepared = audio_input_guard(prepared, require_stamp=True)
        _wait_for_preparation(task)
        if not task.cancelled:
            check_prepared()
    if not task.cancelled:
        return False
    for path in filter(None, temp_files):
        _remove_quietly(path)
    log("Task cancelled", log_cb)
    return True


def _remove_quietly(path: str) -> None:
    """Best-effort unlink; never raises (temp-file hygiene only)."""
    try:
        os.unlink(path)
    except OSError:
        pass


def _close_iterator_quietly(iterator: Any) -> None:
    """Close a lazy decoder before its temporary input is unlinked."""
    close = getattr(iterator, "close", None)
    if not callable(close):
        return
    try:
        close()
    except Exception:  # noqa: BLE001
        pass


def _range_after_end(slice_path: str, start: float, length: float) -> float:
    """Seconds in the slice of a range that starts after the announced media length."""
    measured = _pcm_duration(slice_path, include_empty=True)
    if not measured:
        _remove_quietly(slice_path)
        raise RuntimeError(
            f"Time range start ({start:.0f}s) is at or beyond the media length ({length:.0f}s) — nothing to "
            "transcribe. Pick an earlier start."
        )
    return measured


def _cut_time_range(source: str, start: float, folder: Path, end: float | None) -> str:
    """The slice of a chosen range; an empty one is cut again from the decoded audio.

    FFmpeg finds nothing behind the first part of a file whose clock starts again.
    """
    cut = _slice_audio_from(source, start, folder, end_seconds=end)
    if _pcm_duration(cut, include_empty=True) == 0 and not _speech_collect.has_own_clock(source):
        _speech_collect.remember_own_clock(source)
        empty, cut = cut, ""
        try:
            cut = _slice_audio_from(source, start, folder, end_seconds=end)
        finally:
            if cut != empty:
                _remove_quietly(empty)
    return cut


_SLICE_SEQUENCE = count()


def _slice_audio_from(
    source_path: str,
    start_seconds: float,
    out_dir: Path,
    end_seconds: float | None = None,
) -> str:
    """Cut ``source_path[start_seconds:end]`` to a temp file via ffmpeg.

    ``-ss`` is placed BEFORE ``-i`` for fast seeking (ffmpeg jumps to
    the nearest keyframe without decoding everything before). We
    re-encode to WAV PCM 16 kHz mono so Whisper receives a format it
    handles consistently regardless of the source container; this
    matches the resampling pattern ``_prepare_audio_16k_mono`` in
    ``core/diarization`` already uses with the bundled ffmpeg.

    When ``end_seconds`` is given (and greater than ``start_seconds``)
    the slice is bounded to ``[start_seconds, end_seconds]`` via ``-t``
    (output-duration limit, unambiguous with the pre-input ``-ss``).
    ``None`` (the resume path) slices from ``start_seconds`` to EOF.

    Returns the path to the slice on disk. Raises ``RuntimeError`` on
    ffmpeg failure (the caller treats that as "fall back to full
    re-run"). ffmpeg opens the output with ``-y`` before it knows the
    input is decodable, so every failure path removes the partial
    ``.slice.wav`` it may have created — the callers only clean up the
    path on success, and a leaked partial accumulates in ``partials/``.
    """
    from .storage import ensure_directory
    ensure_directory(out_dir)
    sha = _checkpoint.source_key(source_path)
    # A retry can run while its previous decoder still owns the old slice.
    slice_path = out_dir / f"{sha}.{os.getpid()}-{next(_SLICE_SEQUENCE)}.slice.wav"

    bounded = end_seconds is not None and float(end_seconds) > float(start_seconds)
    span = (start_seconds, end_seconds) if bounded or start_seconds > 0 else None
    original = _speech_collect._channel_key(source_path, span=span)
    try:
        source, first = media_audio.slice_source(source_path, span is not None, original)
    except OSError as e:
        raise RuntimeError(f"Could not prepare the audio for slicing: {e}") from e
    ffmpeg = bundled_binary("ffmpeg")
    cmd = [
        ffmpeg,
        "-loglevel", "error",
        "-ss", f"{float(start_seconds):.3f}",
        "-i", source,
        "-map", "0:a:0",
    ]
    if bounded and end_seconds is not None:
        # -t after -i bounds the OUTPUT duration; combined with the
        # pre-input -ss this yields exactly [start_seconds, end_seconds].
        cmd += ["-t", f"{float(end_seconds) - float(start_seconds):.3f}"]
    cmd += [
        # Keep silence where the audio starts late or has a gap: the times of the
        # slice are added to its start on the media's timeline.
        "-af", ("pan=mono|c0=c0," if first else "") + "aresample=16000:async=1:first_pts=0",
        "-ac", "2" if first is None else "1",
        "-ar", "16000",
        "-f", "wav",
        "-y",
        str(slice_path),
    ]
    # stdin=DEVNULL: inside the worker, stdin is the command pipe from the
    # app and a reader thread blocks on it. An ffmpeg that inherits it hangs
    # at the end of the slice on Windows (it polls stdin for key presses)
    # until the 600 s timeout, so every resume and time range stalled for
    # ten minutes and then fell back to a full run.
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    # CREATE_NO_WINDOW on Windows; start_new_session=True on POSIX so
    # kill_process_tree can killpg this ffmpeg's OWN group if needed.
    kwargs.update(new_session_kwargs())
    try:
        result = subprocess.run(cmd, timeout=600, **kwargs)
    except subprocess.TimeoutExpired as e:
        # subprocess.run kills the process, but ffmpeg's already-open
        # output file survives the kill on disk.
        _remove_quietly(str(slice_path))
        raise RuntimeError(
            f"ffmpeg timed out slicing {source_path} from {start_seconds}s"
        ) from e
    except (FileNotFoundError, OSError) as e:
        _remove_quietly(str(slice_path))
        if is_memory_os_error(e):
            raise
        raise RuntimeError(f"ffmpeg binary not available: {e}") from e
    if result.returncode != 0:
        _remove_quietly(str(slice_path))
        err = (result.stderr or b"").decode("utf-8", "replace").strip()[:400]
        raise RuntimeError(
            f"ffmpeg slice failed (exit={result.returncode}): {err or 'no output'}"
        ) from subprocess.CalledProcessError(
            result.returncode, cmd, output=result.stdout, stderr=result.stderr,
        )
    if first is None:
        mono = out_dir / f"{sha}.{os.getpid()}-{next(_SLICE_SEQUENCE)}.slice.wav"
        try:
            _speech_collect.write_decoded(str(slice_path), str(mono), check=media_audio.check_job,
                                          original=original)
        except BaseException:
            _remove_quietly(str(mono))
            raise
        finally:
            _remove_quietly(str(slice_path))
        return str(mono)
    return str(slice_path)


def _write_resumed_outputs(
    task: "TranscriptionTask",
    segments: list[dict[str, Any]],
    detected_lang: str,
    speaker_count: int,
    log_cb: Callable[[str], None] | None,
    progress_cb: Callable[[int], None] | None,
) -> None:
    """Final step of a resume: write the outputs, then drop the checkpoint."""
    _clue_phase(task, "worker.output")
    base = _task_output_base(task)
    task.no_speech = False
    _enforce_audio_end(task, segments, log_cb=log_cb)
    written = _write_task_outputs(
        task, base,
        segments,
        task.file_path,
        getattr(task, "output_formats", None),
        lang=_task_output_lang(task, detected_lang),
        speaker_count=speaker_count,
        chapters=getattr(task, "_chapters_for_writer", None) or [],
        audio_end=getattr(task, "_audio_end", None),
        log_cb=log_cb,
    )
    task.output_paths = written
    _note_no_speech(task, segments, log_cb)
    _record_transcript_stats(task, segments)
    log(
        f"Resume: wrote {len(written)} output file(s): "
        f"{', '.join(os.path.basename(p) for p in written)}",
        log_cb,
    )
    _clear_finished_checkpoint(task, resumed=True)
    if progress_cb:
        progress_cb(100)


def _cursor_or_none(v: Any) -> float | None:
    """``v`` as a float, or None when it is not a number."""
    if v is None or v == "":
        return 0.0
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _recover_resume_cursor(data: dict[str, Any]) -> float | None:
    """Cursor (seconds) to resume from, or None when none can be trusted.

    A valid explicit cursor is the saved decode position. Word alignment can
    place an earlier cue past it. Use cue ends only to recover legacy records
    without a usable cursor. None tells the caller to keep the file aside.
    """
    def _num(v: Any) -> float | None:
        if isinstance(v, bool):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) and f >= 0.0 else None

    raw = data.get("last_end_time")
    if (raw is None or raw == "") and not data.get("segments"):
        return 0.0
    # A missing/empty cursor with segments saved falls through to the
    # segment recovery below: resuming from 0 would decode the captured
    # stretch again and concatenate every saved line a second time.
    cursor = _num(raw)
    if cursor is not None:
        return cursor
    segs = data.get("segments")
    if not isinstance(segs, list) or not segs:
        return None
    ends = []
    for seg in segs:
        end = _num(seg.get("end")) if isinstance(seg, dict) else None
        if end is None:
            return None
        ends.append(end)
    return max(ends)


def _keep_checkpoint_aside(
    task: TranscriptionTask, reason: str, log_cb: Callable[[str], None] | None
) -> Path | None:
    """Quarantine the task's checkpoint before a fresh run may start.

    The saved text can be the only copy of hours of work, and a fresh run
    overwrites that file and deletes it on success. If it cannot be kept
    (neither renamed nor copied) the task FAILS instead: nothing is written,
    the checkpoint stays exactly as it is, and the error says why.
    """
    try:
        if selected := getattr(task, "resume_from_checkpoint", ""):
            return _checkpoint.quarantine_checkpoint(task.file_path, reason, expected_resume_id=selected)
        offer = getattr(task, "resume_offer_token", "")
        kept = _checkpoint.quarantine_checkpoint(
            task.file_path, reason, observed=getattr(task, "checkpoint_guard", None),
            expected_offer=offer or None,
        )
        if offer and kept is None:
            raise _checkpoint.CheckpointNotKeptError("Saved progress changed before it could be kept aside.")
        # The first save after a move may claim only an empty slot.
        task.checkpoint_guard = ("", b"")
        return kept
    except _checkpoint.CheckpointNotKeptError as e:
        log(f"ERROR: Resume: {e}. The task is stopped so the saved text is not overwritten.", log_cb)
        raise


def resume_transcription(
    task: TranscriptionTask,
    progress_cb: Callable[[int], None] | None = None,
    log_cb: Callable[[str], None] | None = None,
    language_cb: Callable[[str, float], None] | None = None,
) -> bool:
    """Resume a previously-cancelled / paused / crashed transcription.

    Returns True if the resume completed (final outputs written),
    False if the checkpoint was invalid / stale and a full re-run is
    required instead. Caller (the worker) handles the False case by
    falling back to a fresh ``transcribe(task)``.

    Partial decoding requires a backend that can continue a saved prefix.
    A completed transcript can resume
    post-processing and output writing without another decoder call.
    """
    if getattr(task, "separate_channels", False):
        return False  # Never load a mono prefix into a stereo job.
    task.empty_hint = ""
    task.resume_checkpoint_id = ""
    task.published_checkpoint_id = ""
    selected = getattr(task, "resume_from_checkpoint", "")
    _remember_task_device(task)
    _clue_phase(task, "worker.prepare")
    log_cb = _with_task_prefix(log_cb, task)
    if getattr(task, "cancelled", False):
        # Cancelled before it started: the checkpoint on disk stays as it is
        # and the caller must not fall back to a fresh run.
        log("Task cancelled during resume.", log_cb)
        return True
    with _runtime_overrides_scope(task) as runtime_cfg, ExitStack() as media:
        progress = JobProgress(progress_cb, diarization=bool(config.get("diarization_enabled", False)))
        resume_callback = progress_cb
        progress_cb = progress.transcription
        # A checkpoint is keyed to the whole file with no clip marker, and
        # clipped runs never write one. Resuming a clipped task from a
        # whole-file partial would transcribe past clip_end (prior segments
        # + tail to EOF), silently ignoring the requested range. Refuse the
        # resume path so the caller falls through to a normal clipped
        # transcribe() run. Do NOT delete the checkpoint: it still belongs
        # to a different, still-relevant whole-file job.
        if _clip_timestamps_arg(task) is not None:
            log(
                "WARN: Resume: clipped time-range request cannot resume a "
                "whole-file checkpoint; falling back to full clipped run.",
                log_cb,
            )
            return False

        task.checkpoint_guard = ("", b"")
        media.enter_context(_checkpoint.resume_reads(lambda: getattr(task, "cancelled", False)))
        data = _checkpoint.load_offered_checkpoint(task.file_path, getattr(task, "resume_offer_token", ""))
        offered = getattr(task, "resume_offer_token", "")
        if offered and data is None:
            return False
        if selected and (
            data is None or data.get("resume_id") != selected
            or _checkpoint.matching_resume_source(data, task.file_path) is None
        ):
            return bool(getattr(task, "cancelled", False))
        if data is None:
            # None also means unreadable. Preserve that first failed read
            # before a fresh route can reread valid bytes and supersede them.
            kept = _keep_checkpoint_aside(task, "the saved checkpoint file is unreadable", log_cb)
            if kept is not None:
                log(f"WARN: Resume: unreadable checkpoint kept aside ({kept}); falling back to full re-run.", log_cb)
            else:
                log("WARN: Resume: no checkpoint on disk; falling back to full re-run.", log_cb)
            return False

        task.checkpoint_guard = _checkpoint.checkpoint_guard(data)
        backend, model_name = _current_backend_and_model()
        # An unsupported decoder needs a fresh run. Do NOT delete the checkpoint:
        # it may be a valid faster_whisper partial (a cancelled
        # whole-file run) that this refusal never consumed — the same
        # F1/F3 rule as the clip refusal above. The fallback fresh run
        # supersedes it naturally (its success path deletes, its own
        # checkpoint writes overwrite the same key), and a future
        # faster_whisper run of this file can still resume it if the
        # fallback crashes before writing anything.
        backend_for_check = backend
        # The checkpoint's own task wins over whatever the task was queued
        # with: the captured half is already in that task, so the tail must
        # use it too or one transcript would mix two tasks.
        cp_task = _translate.normalise_task(data.get("whisper_task"))
        resume_config = _checkpoint.config_for_resume(data, config, cp_task)
        cfg_fp = _checkpoint.accepted_fingerprints(resume_config, cp_task)
        reason = _checkpoint.validate_checkpoint(
            data,
            backend=backend_for_check,
            model_name=model_name,
            cfg_fingerprint=cfg_fp,
        )
        if getattr(task, "cancelled", False):
            return True
        # The validator checks decoder settings for partial work. A selected
        # receipt still has to match the task even when decoding is complete.
        if (selected or offered) and (
            reason
            or ((selected or "requested_language" in data)
                and data.get("requested_language") != (getattr(task, "language", None) or ""))
            or data.get("languages") != (list(mixed_language_pair(task) or ()) or None)
            or cp_task != _translate.normalise_task(getattr(task, "whisper_task", None))
            or _checkpoint_track_problem(task, data)
        ):
            return False
        if _checkpoint.keeps_text(reason):
            # The media is gone, changed or cannot be verified: never resume
            # onto whatever sits at the path now, but never destroy the saved
            # text either (it may be the only copy of hours of work).
            kept = _keep_checkpoint_aside(task, reason, log_cb)
            log(
                f"WARN: Resume: {reason}; the checkpoint is kept aside ({kept}) "
                "and a fresh run starts.",
                log_cb,
            )
            return False
        saved_track = media_audio.audio_ordinal(data.get("audio_track"))
        if getattr(task, "audio_track", None) is None and saved_track is not None:
            task.audio_track = saved_track
        track_problem = _checkpoint_track_problem(task, data)
        if track_problem:
            _keep_checkpoint_aside(task, track_problem, log_cb)
            return False
        # Decided only AFTER the media check above: a checkpoint of other
        # media must be kept aside before any fresh run can replace it.
        # A COMPLETED checkpoint needs no slicer: only the post steps are
        # redone, so every backend may use it (a cloud engine would
        # otherwise bill the whole file a second time).
        if backend not in _checkpoint.PARTIAL_BACKENDS and data.get("transcription_completed") is not True:
            log(
                f"WARN: Resume: backend={backend!r} does not support resume; "
                "falling back to full re-run.",
                log_cb,
            )
            return False
        if reason:
            log(f"WARN: Resume: checkpoint invalid ({reason}); deleting partial.", log_cb)
            _clear_finished_checkpoint(task, resumed=True)
            return False
        saved_delay = _positive_duration(data.get("audio_delay")) or 0.0
        task._audio_delay = saved_delay
        try:
            if not _prepare_task_input(task, media):
                return True
        except _RepairChanged as error:
            # Like a change during slicing, refuse this resume without
            # consuming or replacing the checkpoint.
            log(f"Resume: {error}", log_cb)
            return False
        if data.get("timeline") == "decoder":
            _speech_collect.remember_own_clock(_audio_input(task))
        elif (data.get("timeline") is None and saved_track is None and not data.get("repair_name")
                and str(data.get("backend") or "") in ("", "faster_whisper")
                and _speech_collect.has_gaps(task.file_path)):
            # An earlier version left the gaps out of its times.
            _keep_checkpoint_aside(task, "the saved times leave out gaps in the audio", log_cb)
            log("WARN: Resume: the saved times leave out gaps in the audio; the saved text is kept aside "
                "and the job cannot go on from there.", log_cb)
            return False
        # New saved runs already used the decoder clock even if probing failed.
        if task._audio_delay and not saved_delay and not data.get("vocal_render"):
            _move_to_media_timeline(data, task._audio_delay)

        saved_input = data
        stamped = "source_file_stamp" in saved_input
        observed_source = None

        def input_changed() -> bool:
            nonlocal observed_source
            problem = _checkpoint_track_problem(task, saved_input)
            if stamped:
                observed_source = _checkpoint.matching_resume_source(saved_input, task.file_path)
                if observed_source is None:
                    problem = "the source file changed during preparation or processing"
            if problem:
                log(f"Resume: {problem}.", log_cb)
            return bool(problem)

        if input_changed():
            return False
        source_end = _pcm_duration(_audio_input(task))
        saved_end = data.get("audio_end")
        if (isinstance(saved_end, float) and source_end is not None
                and source_end < saved_end <= source_end + _AUDIO_END_SLACK_S):
            # Counted from the first sound, or measured on another copy of the same track.
            saved_end = data["audio_end"] = source_end
        if saved_end is not None and (
            isinstance(saved_end, bool) or not isinstance(saved_end, (int, float))
            or _positive_duration(saved_end) is None
            or (source_end is not None and saved_end > source_end + 1e-9)
        ):
            _keep_checkpoint_aside(task, "the saved audio extent is invalid", log_cb)
            return False
        saved_audio_end = _positive_duration(saved_end)
        task._audio_end = saved_audio_end or source_end
        data, timing_recovered = _recover_checkpoint_timing(task, data, log_cb)
        if timing_recovered:
            # Dropping an unplaced suffix makes this a partial transcript.
            # Recheck compatibility: the completed-transcript exemption no
            # longer permits decoding with a different model/settings/backend.
            reason = _checkpoint.validate_checkpoint(
                data, backend=backend_for_check, model_name=model_name, cfg_fingerprint=cfg_fp,
            )
            cursor = float(data["last_end_time"])
            known_end = task._audio_end
            if (reason or not data["segments"] or known_end is None or cursor >= known_end
                    or (backend and backend != "faster_whisper")):
                _keep_checkpoint_aside(task, reason or "the saved timing has no supported tail to resume", log_cb)
                return False
        # Reconstruct the full input before cutting it. A new window origin or a
        # newly available model would otherwise change the sound at the join.
        full_audio = _audio_input(task)
        task.vocal_render = ""
        if data.get("transcription_completed") is not True and config.get("demucs_enabled", False):
            from . import separator

            saved = data.get("vocal_render")
            if saved == "raw":
                task.vocal_render = "raw"
            elif isinstance(saved, str) and saved.startswith(separator.RENDER_REVISION + ":"):
                _clue_phase(task, "worker.prepare")
                full_audio = _vocal_input(task, log_cb)
                if _stopped_early(task, log_cb, full_audio):
                    return True
            if not task.vocal_render or saved != task.vocal_render:
                reason = "the app could not separate voices the same way as before"
                if not (selected or offered):
                    _keep_checkpoint_aside(task, reason, log_cb)
                log(f"WARN: Could not resume because {reason}. Your saved text was kept.", log_cb)
                return False
        _note_run_identity(task, observed=observed_source, completed=data.get("transcription_completed") is True)
        media.callback(setattr, task, "checkpoint_reader", None)
        if data["segments"]:
            task.resume_checkpoint_id = _checkpoint.resume_checkpoint_id(data.get("resume_id"))
        # A legacy missing key meant False even if this profile was created
        # under a newer default. Hash its original spelling, decode its value.
        saved_words = data.get("word_timestamps")
        config["word_timestamps"] = (saved_words if isinstance(saved_words, bool)
                                     else bool(resume_config.get("word_timestamps", False)))
        task.whisper_task = cp_task
        # A completed translation already contains English text; the current
        # decoder's translation capability matters only if more ASR is needed.
        if data.get("transcription_completed") is not True:
            _checked_whisper_task(task, backend_for_check or "faster_whisper")

        cp_language = str(data.get("language") or "")
        try:
            cp_lang_prob = float(data.get("language_probability") or 0.0)
        except (TypeError, ValueError):
            # A semantically corrupt field must fall back to a fresh run,
            # never raise out of the worker (validate_checkpoint only
            # checks the fields it resumes on).
            cp_lang_prob = 0.0
        # Re-announce the detected language so the UI label stays accurate
        # after the resume. Before either branch: a task rebuilt from history
        # after a crash knows no language yet, and the completed branch below
        # returns early, so its row stayed blank and history recorded "".
        if cp_language and language_cb:
            try:
                language_cb(cp_language, cp_lang_prob)
            except Exception:
                logger.exception("language_cb raised on resume")
        if cp_language and hasattr(task, "detected_language"):
            task.detected_language = cp_language
            task.language_probability = cp_lang_prob

        if data.get("transcription_completed") is True:
            # The whole file was transcribed and saved before the post steps;
            # an earlier run died in them (e.g. a native diarisation crash).
            # Redo only the post steps and write the outputs.
            done_segments = list(data.get("segments") or [])
            _enforce_audio_end(task, done_segments, log_cb=log_cb)
            CueStream(task).replay(done_segments)
            done_language = cp_language
            log(
                f"Resume: transcription already complete ({len(done_segments)} "
                "segment(s)); running the post steps and writing the outputs.",
                log_cb,
            )
            if progress_cb:
                progress_cb(100)
            _clue_phase(task, "worker.postprocess")
            _review_script(task, done_segments, log_cb, backend, data)
            speaker_count = _run_post_pipeline(
                task, done_segments, done_language, log_cb, progress.diarization,
                **({"native_speakers": True} if data.get("backend") == "scribe" else {}),
            )
            if task.cancelled:
                # The completed checkpoint stays as it is.
                log("Task cancelled during resume.", log_cb)
                return True
            _write_resumed_outputs(task, done_segments, done_language, speaker_count, log_cb, progress.finish)
            return True

        recovered = _recover_resume_cursor(data)
        if recovered is None:
            kept = _keep_checkpoint_aside(
                task, "last_end_time is malformed and cannot be recovered", log_cb
            )
            log(
                "WARN: Resume: checkpoint last_end_time is malformed and cannot be "
                "recovered from the saved segments; the checkpoint is kept "
                f"aside ({kept}) and a fresh run starts.",
                log_cb,
            )
            return False
        if recovered != _cursor_or_none(data.get("last_end_time")):
            log(
                "Resume: checkpoint last_end_time is malformed; using the "
                f"latest saved segment end ({recovered:.2f}s) instead.",
                log_cb,
            )
        last_end_time = recovered
        decode_cursor = last_end_time
        prior_segments = list(data.get("segments") or [])
        if backend in ("tinyasr", "kirinki"):
            log(f"Resume: continuing from {last_end_time:.2f}s", log_cb)
            _transcribe_via_alt_backend(backend, task, resume_callback, log_cb, language_cb,
                                        prior=prior_segments, prepared_audio=full_audio, checkpoint=data)
            return True
        # A mixed-language run continues as one, also when the task was rebuilt
        # from history after a crash (the history row has no field for it).
        cp_pair = data.get("languages")
        if (not getattr(task, "languages", None) and isinstance(cp_pair, list) and len(cp_pair) == 2
                and all(isinstance(c, str) for c in cp_pair)):
            task.languages = (cp_pair[0], cp_pair[1])
        log(
            f"Resume: continuing from {last_end_time:.2f}s "
            f"({len(prior_segments)} segment(s) already captured).",
            log_cb,
        )
        log(
            "Resumed with the settings it started with; "
            "use Re-run to apply new settings",
            log_cb,
        )

        # Make sure the model is loaded — same wait as transcribe().
        global MODEL
        _cancel_point(task, lambda: True)
        _clue_phase(task, "worker.model")
        while not MODEL_READY:
            if MODEL_ERROR:
                raise RuntimeError(MODEL_ERROR)
            if task.cancelled:
                log("Task cancelled during resume.", log_cb)
                return True
            time.sleep(0.5)

        # Same per-file lazy-load as transcribe(): the worker may have
        # started on an alt backend (MODEL None, MODEL_READY True) while
        # this file resolves to the default backend.
        _ensure_default_backend_loaded(log_cb)
        _cancel_point(task, None)
        _remember_task_device(task, whisper=True)

        # Hear the last saved lines again: a cut at the saved position can leave a stray
        # syllable, from which the model invents a sentence. resume_seam drops the repeated text.
        tail_start, repeated = _resume_seam.overlap(prior_segments, last_end_time)

        # Use the same recording and filter history as an uninterrupted run.
        # Even with identical settings, measuring only the tail can pick a
        # different strength. The cache owns the full render.
        _clue_phase(task, "worker.prepare")
        try:
            full_duration = get_duration(full_audio)
        except Exception:  # noqa: BLE001
            full_duration = 0.0
        _report_audio_length(task, max(0.0, full_duration - tail_start))
        prepared, _ = _maybe_denoise(full_audio, duration=full_duration, log_cb=log_cb)
        if _stopped_early(task, log_cb, prepared):
            return True
        check_render = audio_input_guard(prepared, require_stamp=True)

        slice_dir = _checkpoint.scratch_dir()
        try:
            transcribe_slice = _slice_audio_from(prepared, tail_start, slice_dir)
        except RuntimeError as e:
            if str(e) == "can't start new thread":
                raise
            log(
                f"WARN: Resume: could not slice source audio ({e}); "
                "falling back to full re-run.",
                log_cb,
            )
            # Don't delete the checkpoint — the slicer is the failure
            # mode, not the checkpoint, and the fresh transcribe will
            # overwrite the partial as it progresses anyway.
            return False
        if input_changed():
            _remove_quietly(transcribe_slice)
            return False

        task._telemetry_input_origin = "slice" if full_audio == _audio_input(task) else "vocals"
        if _stopped_early(task, log_cb, transcribe_slice, transcribe_slice):
            return True
        _note_input_origin(task, full_audio, prepared, "denoised")

        start = time.time()
        log(f"Resume: transcribing tail slice {task.file_path}", log_cb)
        # The resumed run measures only the tail it decodes: the checkpoint
        # holds no timing from the first run.
        try:
            _resume_total = get_duration(_audio_input(task))
            if _resume_total > 0:
                task._input_duration = _resume_total
        except Exception:  # noqa: BLE001
            _resume_total = 0.0
        meter = _speed_meter.SpeedMeter(_resume_total, last_end_time)
        meter.start()

        new_segments_iter: Any = None
        guard_stats = _loop_guard.LoopGuardStats()
        guard_tmp: list[str] = []
        new_segments_data: list[dict[str, Any]] = []
        draft = CueStream(task)
        last_checkpoint_time = time.monotonic()
        segments_since_checkpoint = 0
        try:
            assert MODEL is not None
            want_words = effective_word_timestamps(config)

            # Reuse the standard kwarg builder so VAD / hotwords /
            # word_timestamps all match the original run. Force the
            # language so the slice doesn't re-run language detection
            # (which on a short tail can produce a low-confidence
            # wrong answer).
            transcribe_kwargs = _build_transcribe_kwargs(task)
            pair = mixed_language_pair(task)
            pinned = cp_language if 0 < cp_lang_prob <= 1 else ""
            if pinned and not pair:
                transcribe_kwargs["language"] = pinned

            use_batched = PIPELINE is not None and _whisper_has_segmentation(transcribe_kwargs)
            runner = _whisper_runner(task, batched=use_batched, log_cb=log_cb)
            runner.language_offset = tail_start
            if use_batched:
                transcribe_kwargs["batch_size"] = int(config.get("batch_size", 16))

            def _save_before_retry() -> None:
                _cancel_point(task, None)  # retry owns the checkpoint and may start ffmpeg
                draft.restart()
                merged = prior_segments + new_segments_data
                if merged:
                    _write_periodic_checkpoint(
                        task, merged, decode_cursor, cp_language, cp_lang_prob, log_cb,
                    )

            may_decode = functools.partial(_may_decode, task, meter, draft)
            runner.before_pull = may_decode
            runner.before_retry = _save_before_retry

            _clue_phase(task, "worker.language")
            _cancel_point(task, lambda: True)
            check_decode_input = audio_input_guard(transcribe_slice, require_stamp=True)
            _wait_while_paused(task, meter)
            if task.cancelled:
                return True  # the saved checkpoint is still the entire prefix
            _check_processed_source(task, observed_source)
            check_render()
            check_decode_input()
            with _vad_window.windowed_vad(_vad_window_seconds()):
                new_segments_iter, info = runner.transcribe(
                    transcribe_slice, **transcribe_kwargs
                )
            _remember_empty_reason(task, info)
            _remember_audio_end(task, transcribe_slice, info, offset=tail_start)
            audio_end = task._audio_end
            if saved_audio_end is not None:
                # A short seek can limit newly decoded cues, but it cannot
                # shorten the verified source timeline of the saved prefix.
                task._audio_end = saved_audio_end
                audio_end = min(audio_end, saved_audio_end) if audio_end is not None else saved_audio_end
            if audio_end is not None:
                meter.end_pos = audio_end
            _enforce_audio_end(task, prior_segments, log_cb=log_cb)
            draft.replay(prior_segments)
            # Same repetition-loop guard as transcribe(), on the tail's own
            # timeline (shifted below). The last checkpointed line seeds its
            # text; its times are on the other timeline, so the first tail
            # copy never counts as back to back with it.
            _cancel_point(task, None)
            _clue_phase(task, "worker.segments")
            decode_again = functools.partial(
                _loop_guard_restart, runner, transcribe_slice, transcribe_kwargs, 0.0,
                pinned,
                guard_tmp, check_decode_input,
                on_restart=draft.restart,
            )
            saved_position = last_end_time - tail_start

            def _without_overlap() -> Iterable[Any]:
                if not may_decode():
                    return ()
                log("Resume: the saved lines were not recognised in the repeated seconds; "
                    "decoding from the saved position.", log_cb)
                return decode_again(keep_prompt=True)(saved_position)

            new_segments_iter = _loop_guard.guard_repeats(
                _resume_seam.new_lines(new_segments_iter, repeated, saved_position, _without_overlap),
                limit=_loop_guard.repeat_limit(config),
                restart=None if use_batched else decode_again(),
                on_event=lambda m: log(m, log_cb),
                stats=guard_stats,
                ticks=True,
                cancelled=lambda: not may_decode(),
                passthrough=lambda: not runner.retry_enabled or getattr(runner, "_timing_tail_seen", False),
                previous_text=(
                    str(prior_segments[-1].get("text", "") or "")
                    if prior_segments and isinstance(prior_segments[-1], dict)
                    else ""
                ),
            )

            # Offset each new segment back into the original timeline
            # before merging with the prior segments. The slice starts
            # at 0 s; we shift to ``tail_start``.
            # Original duration for an honest progress %: each segment's
            # d["end"] below is already shifted onto the original timeline,
            # so dividing by the whole-file duration makes the bar climb
            # tail_start→100 instead of pinning at a constant 99 (P2-25).
            # The saved whole-file end wins over a shortened tail seek.
            # Otherwise the decoded end already includes tail_start.
            total_dur = task._audio_end or _resume_total
            # Set once the merged transcript is saved as complete (see below).
            resume_complete = False

            def _handle_resume_cancelled() -> bool:
                if not task.cancelled:
                    return False
                # Keep the existing checkpoint when cancellation arrives
                # before the tail yields anything; replace it with the merged
                # progress when some new tail segments were captured.
                merged_so_far = prior_segments + new_segments_data
                if new_segments_data:
                    _write_periodic_checkpoint(
                        task,
                        merged_so_far,
                        decode_cursor,
                        cp_language,
                        cp_lang_prob,
                        log_cb,
                        transcription_completed=resume_complete,
                    )
                    _keep_interrupted_text(task, merged_so_far, cp_language, log_cb)
                log("Task cancelled during resume.", log_cb)
                return True

            def _resume_segment(raw: Any) -> dict[str, Any]:
                d = _guarded_segment_to_dict(raw, want_words, guard_stats, batched=use_batched)
                # The seam may have removed words from the first window.
                # Never expand it back over the saved transcript.
                if "_subtitle_words" in d and d["start"] < saved_position:
                    d["start"] = max(saved_position, float(raw.start))
                    d["end"] = max(d["start"], d["end"])
                d["start"] = float(d.get("start", 0.0)) + tail_start
                d["end"] = float(d.get("end", 0.0)) + tail_start
                words = d.get("words" if want_words else "_subtitle_words")
                if isinstance(words, list):
                    for w in words:
                        try:
                            w["start"] = float(w.get("start", 0.0)) + tail_start
                            w["end"] = float(w.get("end", 0.0)) + tail_start
                        except (TypeError, ValueError):
                            continue
                return d

            for seg in _pull_segments(task, new_segments_iter, _handle_resume_cancelled):
                if _handle_resume_cancelled():
                    return True  # We "handled" the cancel cleanly.
                _wait_while_paused(task, meter, draft)
                if _handle_resume_cancelled():
                    return True

                pos = float(seg.end) + tail_start
                meter.update(min(pos, audio_end) if audio_end is not None else pos)
                _publish_speed(task, meter)
                if isinstance(seg, _loop_guard.LoopGuardTick):
                    # A dropped loop copy: cancel, pause and progress only.
                    if progress_cb:
                        if total_dur > 0.0:
                            progress_cb(_decode_percent(pos, total_dur, ceiling=99))
                        else:
                            progress_cb(99)
                    continue

                d = _resume_segment(seg)
                bounded = [d]
                _enforce_decoded_audio_end(
                    task, bounded, recovery=lambda: prior_segments + new_segments_data + [d],
                    remaining=new_segments_iter, convert=_resume_segment,
                    runner=runner, log_cb=log_cb, audio_end=audio_end,
                )
                if not bounded:
                    continue
                cue = bounded[0]
                # d["end"] is on the original timeline; scale against the
                # whole-file duration so the bar advances through the
                # resumed tail. Fall back to a flat 99 only if duration
                # is unknown (ffprobe failed).
                percent = _decode_percent(float(cue["end"]), total_dur, ceiling=99) if total_dur > 0.0 else 99
                log(f"[{percent}%] {fmt(cue['start'])} --> {fmt(cue['end'])} | {cue['text']}", log_cb)
                new_segments_data.append(cue)
                draft.append(len(prior_segments) + len(new_segments_data) - 1, cue)
                decode_cursor = max(decode_cursor, segment_decode_end(seg, float(cue["end"]), tail_start))

                if progress_cb:
                    progress_cb(percent)

                # Same periodic checkpoint as transcribe(), so a crash late
                # in a long tail does not repeat the whole tail. The slice
                # origin stays fixed while the accepted decode cursor advances.
                segments_since_checkpoint += 1
                now = time.monotonic()
                if (
                    segments_since_checkpoint >= _CHECKPOINT_EVERY_N_SEGMENTS
                    or (now - last_checkpoint_time) >= _CHECKPOINT_EVERY_N_SECONDS
                ):
                    merged = prior_segments + new_segments_data
                    _write_periodic_checkpoint(
                        task,
                        merged,
                        decode_cursor,
                        cp_language,
                        cp_lang_prob,
                        log_cb,
                        periodic=True,
                    )
                    last_checkpoint_time = time.monotonic()
                    segments_since_checkpoint = 0
            draft.flush()
            merged = prior_segments + new_segments_data
            if merged and not task.cancelled:
                rescued = _rescue_resumed(
                    task, merged, transcribe_kwargs, want_words, pinned, total_dur, log_cb, audio_path=full_audio,
                    prepared=(prepared, check_render),
                    before_piece=lambda: _wait_while_paused(task, meter),
                )
                if rescued != merged:
                    decode_cursor = _position_after_rescue(merged, rescued, decode_cursor)
                    draft.restart(whole=True)
                    draft.replay(rescued)
                    prior_segments, new_segments_data = [], rescued
        except BaseException:
            # A decoder error mid-tail: keep the accepted tail even when
            # cancellation arrived after its last yield.
            if new_segments_data:
                merged = prior_segments + new_segments_data
                _write_periodic_checkpoint(
                    task,
                    merged,
                    decode_cursor,
                    cp_language,
                    cp_lang_prob,
                    log_cb,
                )
                _keep_interrupted_text(task, merged, cp_language, log_cb)
            raise
        finally:
            draft.close()
            # Only the slices belong to this run.
            _close_iterator_quietly(new_segments_iter)
            for _tmp in (transcribe_slice, *guard_tmp):
                if not _tmp:
                    continue
                try:
                    os.unlink(_tmp)
                except OSError:
                    pass
            _log_loop_guard_summary(guard_stats, log_cb)

        # A cancel that arrived with the last tail segment: keep the merged
        # work and skip the post-pipeline (diarisation can take minutes).
        if _handle_resume_cancelled():
            return True
        _finish_speed(task, meter, resumed=True)

        deferred: list[BaseException] = []
        final_segments = _tidy_for_corrections(prior_segments + new_segments_data, deferred)
        # A cancel in the post steps saves these: a copy, because the steps correct the text of the other.
        prior_segments, new_segments_data = [], list(final_segments)

        # Save first (see transcribe()): the merged transcript is complete.
        if final_segments:
            resume_complete = True
            _write_periodic_checkpoint(
                task, final_segments, decode_cursor,
                cp_language, cp_lang_prob, log_cb, transcription_completed=True,
            )
            _keep_finished_text(task, final_segments, cp_language, log_cb)
        if deferred:
            _check_mac_import(deferred[0])

        detected_lang = cp_language or str(getattr(info, "language", "") or "")
        del runner, new_segments_iter, info
        gc.collect()

        # Post-pipeline must see the full ORIGINAL audio (diarisation,
        # alignment, chapters all need the whole file). Reuse the
        # existing helper unchanged.
        _clue_phase(task, "worker.postprocess")
        _review_script(task, final_segments, log_cb, backend, data)
        speaker_count = _run_post_pipeline(
            task, final_segments, detected_lang, log_cb, progress.diarization
        )

        if _handle_resume_cancelled():
            return True

        _write_resumed_outputs(task, final_segments, detected_lang, speaker_count, log_cb, progress.finish)
        _drop_finished_text(task)
        elapsed = time.time() - start
        log(f"Resume: done in {elapsed:.2f}s", log_cb)
        # runtime_cfg is used implicitly via the scope; reference it
        # to satisfy the linter without changing behaviour.
        _ = runtime_cfg
        return True

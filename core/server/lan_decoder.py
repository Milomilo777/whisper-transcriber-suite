"""Private queue route. Only the server's installed, local Whisper
model may see this audio. No ordinary job, download, URL or file writer.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import threading
import time
import wave
import weakref
from contextlib import contextmanager
from typing import Any, BinaryIO, Callable, Iterator

from core import __version__
from core.server.jobs import JobManager

_RATE = 16000
_CHUNK_SECONDS = 300
_MAX_SECONDS = 7200
_MAX_SEGMENTS = 30000
_MAX_WORDS = 150000
_IDLE_CHECK = 1.0
# faster-whisper's own default limit (compression_ratio_threshold).
_LOOP_RATIO = 2.4


def _watch_weights(manager: JobManager, model: weakref.ReferenceType[Any]) -> None:
    """Only release our own weights. The web listener may now depend on them."""
    from core import transcriber
    from core.server import _ENGINE_LOCK

    access = manager.lan_access

    def in_use() -> bool:
        return manager.lan_active() or (
            time.monotonic() - manager.lan_last_use < 300 and not access.busy())

    while model() is not None:
        stopped = manager._stop.wait(_IDLE_CHECK)
        if not stopped and in_use():
            continue
        with _ENGINE_LOCK:
            if model() is None or transcriber.MODEL is not model():
                return
            if access.web_running():
                if stopped:
                    return
                continue
            if not stopped and in_use():
                continue
            transcriber.release_default_model()
            return


@contextmanager
def _engine(manager: JobManager, options: dict[str, Any],
            *, decoding: bool = False) -> Iterator[tuple[Any, str]]:
    from core import server
    from core.server import _ENGINE_LOCK, _real_transcribe

    manager.check_lan(require_owner=decoding)
    with server._LAN_ADMISSION:
        if not _ENGINE_LOCK.acquire(blocking=False):
            raise RuntimeError("Speech server busy")
        if decoding:
            server._LAN_OWNER = manager
    try:
        if server._WEB_PRIORITY.locked():
            raise RuntimeError("Speech server busy")
        if manager._transcribe is not _real_transcribe:
            raise ValueError("Local speech engine required")
        from core import transcriber
        from core.lan_pair import matches_model
        from core.model_manager import MODEL_REGISTRY, resolve_model_entry

        cfg = transcriber.config
        model = transcriber.MODEL
        if (not transcriber.MODEL_READY or model is None or transcriber._ALT_BACKEND is not None
                or cfg.get("transcribe_backend") != "faster_whisper"):
            raise ValueError("Local speech engine required")
        if (not isinstance(options, dict) or set(options) != {"model", "language", "translate", "words"}
                or not isinstance(options["model"], str) or not isinstance(options["language"], str)
                or type(options["translate"]) is not bool or type(options["words"]) is not bool):
            raise ValueError("Invalid speech settings")
        slug, language = options["model"], options["language"]
        entry = resolve_model_entry(slug)
        selected = cfg.get("model")
        path = str(cfg.get("model_path") or "")
        if (not entry or cfg.get("whisper_model") != slug
                or not matches_model(selected, path, entry)
                or MODEL_REGISTRY[slug].get("language")):
            raise ValueError("Model unavailable")
        english = MODEL_REGISTRY[slug].get("english_only")
        if (language and (language not in model.supported_languages
                          or not english and model.hf_tokenizer.token_to_id(f"<|{language}|>") is None)
                or english and language != "en"
                or options["translate"] and (english or "turbo" in slug)):
            raise ValueError("Unsupported language or translation")
        # A server restart, model reload, device change or any changed request
        # setting invalidates consent, even when the model name is unchanged.
        state = (__version__, manager.lan_model_revision(model), id(model.model), path,
                 model.model.device, model.model.compute_type, cfg.get("device"), cfg.get("compute_type"), options)
        yield model, hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    finally:
        manager.lan_last_use = time.monotonic()
        if decoding:
            server._LAN_OWNER = None
        _ENGINE_LOCK.release()


def prepare(manager: JobManager, options: dict[str, Any], polling: bool = True) -> bool:
    """Load only on an authenticated preflight, never at desktop startup."""
    from core import transcriber
    from core.lan_pair import selected_model
    from core.keep_awake import keep_awake
    from core.server import _ENGINE_LOCK, _WEB_PRIORITY, _ensure_model_loaded

    manager.check_lan()
    if options["model"] != selected_model():
        raise ValueError
    if manager.lan_loading.is_set():
        if not polling:
            raise RuntimeError
        return False
    if not _ENGINE_LOCK.acquire(blocking=False):
        raise RuntimeError
    # Transfer this plain lock to the loader. Polls never queue another
    # load, and a failed load is reported on the next authenticated check.
    slug = options["model"]

    def ready() -> bool:
        return bool(transcriber.MODEL_READY and transcriber.MODEL is not None
                    and transcriber.config.get("whisper_model") == slug)

    def load_weights() -> None:
        with keep_awake():
            _ensure_model_loaded(allow_download=False, speech_only=True)
        if not ready():
            raise ValueError
        if manager.lan_access is not None:
            manager.lan_last_use = time.monotonic()
            threading.Thread(target=_watch_weights, args=(manager, weakref.ref(transcriber.MODEL)),
                             daemon=True).start()

    def load() -> None:
        try:
            load_weights()
        except Exception:
            manager.lan_load_failed = slug
        finally:
            manager.lan_loading.clear()
            _ENGINE_LOCK.release()

    handed_off = False
    try:
        if _WEB_PRIORITY.locked():
            raise RuntimeError
        failed, manager.lan_load_failed = manager.lan_load_failed, ""
        if ready():
            manager.lan_last_use = time.monotonic()
            return True
        if failed == slug:
            raise ValueError
        if not polling:  # Older clients only understand a final revision.
            load_weights()
            return True
        manager.lan_loading.set()
        threading.Thread(target=load, daemon=True).start()
        handed_off = True
        return False
    finally:
        if not handed_off:
            manager.lan_loading.clear()
            _ENGINE_LOCK.release()


def capabilities(manager: JobManager, options: dict[str, Any]) -> str:
    with _engine(manager, options) as (_, revision):
        return revision


class _Stoppable:
    """The loaded weights, asking before every try. One window may need several."""

    def __init__(self, weights: Any, check: Callable[[], None]) -> None:
        self._weights, self._check = weights, check

    def __getattr__(self, name: str) -> Any:
        return getattr(self._weights, name)

    def generate(self, *args: Any, **kwargs: Any) -> Any:
        self._check()
        return self._weights.generate(*args, **kwargs)


def _span(item: Any, offset: float) -> tuple[float, float]:
    start, end = float(item.start), float(item.end)
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end):
        raise ValueError("Invalid speech timestamps")
    return offset + start, offset + end


def decode(manager: JobManager, file: BinaryIO, options: dict[str, Any], revision: str,
           cancelled: Callable[[], bool]) -> dict[str, Any]:
    """Decode bounded PCM blocks. Never pass an uploaded container to FFmpeg."""
    import numpy as np
    from core.backends.lan_speech import _alignment
    from core.transcriber import _cap_segment

    deadline = time.monotonic() + 12 * 3600

    def check() -> None:
        if manager.lan_stopped() or cancelled() or time.monotonic() >= deadline:
            raise RuntimeError("Speech job stopped")

    check()
    options = options.copy()
    with _engine(manager, options, decoding=True) as (loaded, current):
        if revision != current:
            raise ValueError("Speech settings changed")
        # Silence the library on our private view only.
        model = copy.copy(loaded)
        model.logger = logging.Logger("private", level=logging.CRITICAL + 1)
        model.model = _Stoppable(loaded.model, check)
        file.seek(0)
        try:
            wav = wave.open(file, "rb")
        except (EOFError, wave.Error, RuntimeError) as exc:
            raise ValueError("Invalid speech audio") from exc
        with wav:
            total = wav.getnframes()
            if (wav.getframerate() != _RATE or wav.getsampwidth() != 2 or wav.getnchannels() != 1
                    or not 0 < total <= _RATE * _MAX_SECONDS):
                raise ValueError("Invalid speech audio")
            segments: list[dict[str, Any]] = []
            words = size = 0
            language = options["language"]
            block = _CHUNK_SECONDS * _RATE
            following = 0
            while following < total:
                first = following
                check()
                wav.setpos(first)
                count = min(total - first, block)
                raw = wav.readframes(count)
                if len(raw) != count * 2:
                    raise ValueError("Incomplete speech audio")
                samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                if first + count < total and count >= 60 * _RATE:
                    # Cut in the quietest 0.2 s of the last 30 s, not inside a word. Of equals, take the last.
                    step = _RATE // 5
                    power = (samples[-30 * _RATE:].reshape(-1, step) ** 2).mean(axis=1)
                    count -= int(power[::-1].argmin()) * step + step // 2
                    samples = samples[:count]
                following = first + count
                check()
                # Long runs of digital silence can make Whisper repeat a line
                # for minutes. Keep every nonzero sample, even at one PCM bit.
                signal = samples != 0
                silent = not signal.any()
                if silent and (language or first + count < total):
                    continue
                # With no speech at all, Auto still needs a language for the
                # wire result. Detect it on one second and ignore any text.
                left = int(signal.argmax()) // _RATE * _RATE
                right = min(count, _RATE) if silent else count - int(signal[::-1].argmax()) // _RATE * _RATE
                task = "translate" if options["translate"] else "transcribe"
                items, info = model.transcribe(
                    samples[left:right], language=language or None, task=task,
                    # Sampling fallback produces a different transcript on a repeat run.
                    temperature=0.0, word_timestamps=options["words"],
                )
                check()
                if language and info.language != language:
                    raise ValueError("Unexpected speech language")
                language = info.language
                if silent:
                    continue
                heard: Any = []
                for item in items:
                    check()
                    if getattr(item, "compression_ratio", 0) > _LOOP_RATIO:
                        # Small models can repeat one word to the end of the block.
                        # Read only such a block again, with the library's own
                        # fallback, as a local run does.
                        heard = model.transcribe(samples[left:right], language=language, task=task,
                                                 word_timestamps=options["words"])[0]
                        break
                    heard.append(item)
                offset = (first + left) / _RATE
                for item in heard:
                    check()
                    if len(segments) >= _MAX_SEGMENTS:
                        raise ValueError("Speech result too large")
                    start, end = _span(item, offset)
                    segment: dict[str, Any] = dict(start=start, end=end, text=item.text)
                    if options["words"]:
                        # Explicit null distinguishes unavailable alignment from a
                        # truncated list of clocks. Preserve the full line and span.
                        aligned: list[dict[str, Any]] = []
                        for word in item.words or ():
                            words += 1
                            if words > _MAX_WORDS:
                                raise ValueError("Speech result too large")
                            try:
                                a, b = _span(word, offset)
                                probability = float(word.probability)
                            except (ValueError, TypeError, OverflowError, AttributeError):
                                # A broken alignment never invalidates the line.
                                aligned.clear()
                                break
                            aligned.append(dict(start=a, end=b, word=word.word, probability=probability))
                        # Capping may rebuild text from word labels. Check their
                        # order and spelling before letting them replace a line.
                        segment["words"] = aligned
                        segment["words"] = _alignment(segment) or None
                    # Discard only the model's padding, just as a local run does.
                    capped = _cap_segment(segment, (first + right) / _RATE)
                    if capped is None:
                        continue
                    segment = capped
                    size += len(json.dumps(segment, allow_nan=False, ensure_ascii=False).encode()) + 2
                    if size > 16 * 1024 * 1024 - 1024:
                        raise ValueError("Speech result too large")
                    segments.append(segment)
            check()
            return dict(model=options["model"], language=language, duration=total / _RATE,
                        segments=segments)

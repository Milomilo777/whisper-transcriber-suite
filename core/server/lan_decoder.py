"""Private queue route. Only the server's already loaded, local Whisper
model may see this audio. No ordinary job, model loader, URL or file writer.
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
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator

from core import __version__
from core.server.jobs import JobManager

_RATE = 16000
_CHUNK_SECONDS = 300
_MAX_SECONDS = 7200
_MAX_SEGMENTS = 30000
_MAX_WORDS = 150000


@contextmanager
def _engine(manager: JobManager, options: dict[str, Any],
            *, decoding: bool = False) -> Iterator[tuple[Any, str]]:
    from core.server import _ENGINE_LOCK, _real_transcribe

    manager.check_lan(require_owner=decoding)
    if not _ENGINE_LOCK.acquire(blocking=False):
        raise RuntimeError("Speech server busy")
    try:
        if manager._transcribe is not _real_transcribe:
            raise ValueError("Local speech engine required")
        from core import transcriber
        from core.hub import model_folder_for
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
        if (not entry or cfg.get("whisper_model") != slug or not isinstance(selected, dict)
                or any(selected.get(k) != v for k, v in entry.items())
                or Path(path).name not in (entry["name"], model_folder_for(".", entry["name"]).name)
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
        _ENGINE_LOCK.release()


def prepare(manager: JobManager, options: dict[str, Any], polling: bool = True) -> bool:
    """Load only on an authenticated preflight, never at desktop startup."""
    from core import transcriber
    from core.lan_pair import selected_model
    from core.server import _ENGINE_LOCK, _ensure_model_loaded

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

    def load() -> None:
        try:
            _ensure_model_loaded(allow_download=False, speech_only=True)
            if not transcriber.MODEL_READY:
                manager.lan_load_failed = slug
        except Exception:
            manager.lan_load_failed = slug
        finally:
            manager.lan_loading.clear()
            _ENGINE_LOCK.release()

    handed_off = False
    try:
        failed, manager.lan_load_failed = manager.lan_load_failed, ""
        if transcriber.MODEL_READY and transcriber.config.get("whisper_model") == slug:
            return True
        if failed == slug:
            raise ValueError
        if not polling:  # Older clients only understand a final revision.
            _ensure_model_loaded(allow_download=False, speech_only=True)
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


def _span(item: Any, offset: float) -> tuple[float, float]:
    start, end = float(item.start), float(item.end)
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end):
        raise ValueError("Invalid speech timestamps")
    return offset + start, offset + end


def decode(manager: JobManager, file: BinaryIO, options: dict[str, Any], revision: str,
           cancelled: Callable[[], bool]) -> dict[str, Any]:
    """Decode bounded PCM blocks. Never pass an uploaded container to FFmpeg."""
    import numpy as np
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
            for first in range(0, total, block):
                check()
                count = min(total - first, block)
                raw = wav.readframes(count)
                if len(raw) != count * 2:
                    raise ValueError("Incomplete speech audio")
                samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
                check()
                items, info = model.transcribe(
                    samples, language=language or None,
                    task="translate" if options["translate"] else "transcribe",
                    # Sampling fallback produces a different transcript on a repeat run.
                    temperature=0.0, word_timestamps=options["words"],
                )
                check()
                if language and info.language != language:
                    raise ValueError("Unexpected speech language")
                language = info.language
                offset, length = first / _RATE, count / _RATE
                for item in items:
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
                            a, b = _span(word, offset)
                            aligned.append(dict(start=a, end=b, word=word.word,
                                                probability=float(word.probability)))
                        # Whisper can align a word beyond its own line. Keep
                        # the line instead of stretching it or inventing a clock.
                        segment["words"] = aligned or None
                        if any(w["start"] < start - 1e-9 or w["end"] > end + 1e-9
                               for w in aligned):
                            segment["words"] = None
                    # Discard only the model's padding, just as a local run does.
                    capped = _cap_segment(segment, offset + length)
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

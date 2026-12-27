"""Word-level alignment refinement via stable-ts (opt-in).

``stable_whisper`` (PyPI: ``stable-ts``) does dynamic-time-warping
on the cross-attention weights to lock down word start/end times to
± 50 ms accuracy, much better than Whisper's native word timestamps
which can wobble by 100–300 ms on short words.

We invoke it as a post-processor: after our segments are written we
build a ``stable_whisper.WhisperResult`` from them, call
``model.align(audio, result)``, and splice the refined word lists
back into the caller's segments. The model is a Whisper checkpoint
loaded via ``stable_whisper.load_model("tiny")`` — small enough
(~75 MB) to keep the alignment overhead minimal.

Previous versions of this module passed the segment dict list
directly to ``stable_whisper.align()`` which expected text + audio
+ ``original_split=True``; that signature mismatch silently aborted
every alignment run (the caller swallowed the resulting TypeError
in a broad ``except Exception``). The current implementation calls
the model's own ``.align()`` method which accepts a WhisperResult
shaped exactly like what the caller already has.
"""
from __future__ import annotations

import logging
import math
import os
import unicodedata
from typing import Any, Callable

from ._gc_import_guard import gc_disabled_import
from ._liveness_tick import liveness_tick

logger = logging.getLogger(__name__)


def is_available() -> bool:
    """True iff stable-ts imports cleanly.

    stable-ts pulls in torch, a heavy C-extension package -- see
    core/_gc_import_guard.py for why the import runs under a shared,
    process-wide GC-disable guard.
    """
    with gc_disabled_import():
        try:
            import stable_whisper  # type: ignore[import-not-found] # noqa: F401
        except ImportError:
            return False
        else:
            return True


def availability_reason() -> str:
    if is_available():
        return ""
    return "stable-ts Python package not installed"


def _build_whisper_result(stable_whisper_mod: Any, segments_data: list[dict[str, Any]],
                          language: str | None) -> Any:
    """Construct a ``WhisperResult`` from our segment dicts.

    stable-ts internally wants ``WhisperResult(dict)`` where the
    dict carries ``segments`` + ``language``. We build the minimal
    shape and let stable-ts fill word data on align.

    One payload entry per input segment, never fewer: the caller
    splices refined words back by index, so dropping a segment (the
    old ``if isinstance(text, str)`` filter) shifted every later
    segment's words onto the wrong segment. Non-string text is
    coerced to ``""`` instead of dropping the entry.
    """
    payload_segments = []
    for s in segments_data:
        text = s.get("text", "")
        payload_segments.append({
            "start": float(s.get("start", 0.0)),
            "end": float(s.get("end", 0.0)),
            "text": text if isinstance(text, str) else "",
        })
    payload = {
        "segments": payload_segments,
        "language": (language or "en"),
    }
    return stable_whisper_mod.WhisperResult(payload)


def refine_word_timestamps_in_place(
    audio_path: str,
    segments_data: list[dict[str, Any]],
    *,
    language: str | None = None,
    model_name: str = "tiny",
    log_cb: Callable[[str], None] | None = None,
) -> bool:
    """Refine word timestamps in ``segments_data`` (in place).

    Each segment gets / replaces its ``words`` list with the DTW-
    refined timings. The segment ``start`` / ``end`` are not modified
    (we trust faster-whisper's segment-level timestamps); only the
    word grain inside each segment is updated.

    Returns True iff refinement actually happened (model loaded,
    align call produced non-empty refined segments, words spliced
    in). Returns False on graceful skip (empty input, alignment
    returned None — common when the language guess is wrong).

    Raises:
        RuntimeError if stable-ts is not installed.
        FileNotFoundError if audio_path doesn't exist.
    """
    if not is_available():
        raise RuntimeError(availability_reason())

    if not segments_data:
        return False

    if not audio_path or not os.path.isfile(audio_path):
        # Surface as FileNotFoundError so the caller can distinguish
        # "stable-ts is fine but the audio file vanished" from
        # "stable-ts itself crashed".
        raise FileNotFoundError(f"audio file not found: {audio_path!r}")

    import stable_whisper  # type: ignore[import-not-found]

    # ``model`` is typed by pyright as torch.Tensor (from
    # stable_whisper's loose annotations) but at runtime is a
    # WhisperModel-like instance with an .align method. The
    # type: ignore line silences the false-positive callable check.
    model: Any = stable_whisper.load_model(model_name)

    # Build a WhisperResult from the segments we already have, then
    # ask the loaded model to align it. The model's ``.align`` accepts
    # (audio, WhisperResult) and returns a refined WhisperResult.
    coarse_result = _build_whisper_result(stable_whisper, segments_data, language)

    try:
        # ``model.align`` is a single long-running C call (DTW on the
        # cross-attention weights) that emits nothing while it runs.
        # Wrap it in a liveness tick so the worker's parent watchdog
        # sees a heartbeat at least every 10 s on slow CPUs.
        with liveness_tick(log_cb, "stable-ts alignment"):
            refined = model.align(
                audio_path,
                coarse_result,
                language=language or coarse_result.language or "en",
            )
    except FileNotFoundError as exc:
        # Windows CreateProcess omits the executable name. The post-pipeline
        # reports the exception and keeps the original word timestamps.
        if not exc.filename and getattr(exc, "winerror", None) == 2:
            raise FileNotFoundError(f"ffmpeg: {exc}") from exc
        raise

    # stable-ts returns None when alignment fails internally (e.g.
    # tokenizer mismatch). Without this guard, the next attribute
    # access raised AttributeError on NoneType.
    if refined is None:
        logger.warning("stable-ts align returned None — refinement skipped")
        return False

    refined_segments = getattr(refined, "segments", None) or []
    if not refined_segments:
        return False

    # Refinement is optional: retain the complete original alignment if the
    # result drops/reorders segments or omits words. Validate the whole result
    # before mutating any caller-owned list.
    return (_strict_alignment(segments_data, refined_segments)
            or _punctuation_alignment(segments_data, refined_segments))


def _strict_alignment(segments_data: list[dict], refined_segments: list[Any]) -> bool:
    from .writers.base import words_match_text

    # stable-ts may split or join sentences. Consume whole words up to
    # each source text boundary, then verify spelling and clocks as before.
    stream = (w for row in refined_segments for w in getattr(row, "words", None) or [])
    last_start = last_end = 0.0
    replacements: list[list[dict[str, Any]]] = []
    for i in range(len(segments_data)):
        try:
            low = float(segments_data[i]["start"])
            high = float(segments_data[i]["end"])
            known_cue = math.isfinite(low) and math.isfinite(high) and 0 <= low < high
        except (KeyError, TypeError, ValueError, OverflowError):
            low = high = 0.0
            known_cue = False
        remaining = len("".join(str(segments_data[i].get("text") or "").split()))
        seg_words: list[dict[str, Any]] = []
        while remaining > 0:
            w = next(stream, None)
            if w is None:
                return False
            remaining -= len("".join(str(getattr(w, "word", "") or "").split()))
            try:
                start = float(getattr(w, "start", math.nan))
                end = float(getattr(w, "end", math.nan))
            except (TypeError, ValueError, OverflowError):
                return False
            if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start:
                return False
            # Neighbouring words can overlap, but their clocks must advance in text order.
            if start < last_start or end < last_end:
                return False
            last_start, last_end = start, end
            # Repeated text alone cannot associate a result with its cue. Keep
            # crossover words, but decline the entire optional result if a word
            # is wholly outside its known source interval. Unknown bounds do
            # not justify inventing a limit or changing otherwise usable times.
            if known_cue and (end < low or start > high):
                return False
            seg_words.append({
                "start": start,
                "end": end,
                "word": str(getattr(w, "word", "") or "").strip(),
                "probability": float(getattr(w, "probability", 1.0)),
            })
        candidate = dict(segments_data[i], words=seg_words)
        if candidate.get("text") and not words_match_text(candidate):
            return False
        replacements.append(seg_words)
    if next(stream, None) is not None:
        return False
    return _apply_words(segments_data, replacements)


def _lexeme(token: str) -> str:
    token = unicodedata.normalize("NFC", token.strip())
    start, end = 0, len(token)
    while start < end and unicodedata.category(token[start]).startswith("P"):
        start += 1
    while start < end and unicodedata.category(token[end - 1]).startswith("P"):
        end -= 1
    return token[start:end]


def _internal_quotes(text: str) -> list[tuple[int, str]]:
    # A tokenizer can split a contraction immediately before the apostrophe.
    text = unicodedata.normalize("NFC", text)
    count = 0
    result = []
    for i, char in enumerate(text):
        if char.isalnum():
            count += 1
        elif (char in "'’＇" and 0 < i < len(text) - 1
              and not text[i-1].isspace() and not text[i+1].isspace()):
            result.append((count, char))
    return result


def _punctuation_alignment(rows: list[dict], refined: list[Any]) -> bool:
    """Retry spelling mismatches only when every original token has one partner."""
    from .writers.base import words_match_text

    if len(rows) != len(refined):
        return False
    seen = set()
    replacements = []
    previous_start = previous_end = -1.0
    changed = False
    for row, segment in zip(rows, refined):
        old = row.get("words")
        new = getattr(segment, "words", None)
        if not isinstance(old, list) or not new or len(old) != len(new) or not words_match_text(row):
            return False
        tokens = [getattr(w, "word", None) for w in new]
        text = getattr(segment, "text", None)
        if not isinstance(text, str) or not isinstance(row.get("text"), str):
            return False
        if _internal_quotes(text) != _internal_quotes(row["text"]):
            return False
        if not words_match_text(dict(text=text,
                                     words=[dict(word=t) for t in tokens])):
            return False
        low, high = row.get("start", math.nan), row.get("end", math.nan)
        if not all(isinstance(t, (int, float)) and not isinstance(t, bool)
                   and math.isfinite(t) for t in (low, high)):
            return False
        keys = []
        updated = []
        for word, aligned, token in zip(old, new, tokens):
            if not isinstance(token, str) or not isinstance(word, dict) or not isinstance(word.get("word"), str):
                return False
            key = _lexeme(token)
            if not key or key != _lexeme(word["word"]):
                return False
            keys.append(key)
            changed |= token.strip() != word["word"].strip()
            start, end = getattr(aligned, "start", math.nan), getattr(aligned, "end", math.nan)
            if not all(isinstance(t, (int, float)) and not isinstance(t, bool)
                       and math.isfinite(t) for t in (start, end)):
                return False
            if not (0 <= low <= start < end <= high and start > previous_start and end > previous_end):
                return False
            previous_start, previous_end = start, end
            copy = dict(word, start=start, end=end)
            if (start, end) != (word.get("start"), word.get("end")) or token.strip() != word["word"].strip():
                copy.pop("probability", None)
                copy.pop("confidence", None)
            updated.append(copy)
        signature = tuple(keys)
        if signature in seen or len(set(zip([""] + keys, keys, keys[1:] + [""]))) != len(keys):
            return False
        seen.add(signature)
        replacements.append(updated)
    return changed and _apply_words(rows, replacements)


def _apply_words(segments_data: list[dict], replacements: list[list[dict]]) -> bool:
    spliced_any = False
    for segment, seg_words in zip(segments_data, replacements):
        if seg_words:
            segment["words"] = seg_words
            spliced_any = True
    return spliced_any

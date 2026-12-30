"""Optional local word times for a script. No queue job or completion hooks."""
from __future__ import annotations

import math
import os
from pathlib import Path
from threading import Event

from . import hub, reread, voice_note
from .paths import audio_input_guard

_RATE = 16000
_WINDOW = 300 * _RATE
_MAX_WORDS = 200_000
_MAX_SECONDS = 12 * 3600


def _check(path: str, model: str, track: int) -> None:
    if type(track) is not int or track < 0:
        raise ValueError
    for item in (Path(path), Path(model)):
        if not item.is_absolute() or (os.name == "nt" and any(":" in part for part in item.parts[1:])):
            raise ValueError
    voice_note._media_format(path)
    voice_note.selection(Path(path))
    folder = Path(model)
    voice_note.selection(folder, directory=True)
    # Without tokenizer.json even local_files_only can fall back to a Hub tokenizer.
    for name in ("model.bin", *hub.SMALL_MODEL_FILES):
        try:
            voice_note.selection(folder / name)
        except FileNotFoundError:
            if name in ("model.bin", "tokenizer.json", "config.json"):
                raise
    if not hub.model_weights_present(folder) or not reread.fits(folder.name.split("--")[-1]):
        raise ValueError


def transcribe(path: str, model: str, track: int | None, cancel: Event) -> list[dict]:
    """Run in a background thread. An empty reading leaves manual timing available."""
    if cancel.is_set():
        return []
    ordinal = 0 if track is None else track
    try:
        _check(path, model, ordinal)
        verify = audio_input_guard(path, require_stamp=True)
        rows = reread._run(dict(script_timing=True, parent_pid=os.getpid(), path=path,
                                model=model, track=ordinal), cancel)
        if cancel.is_set() or len(rows) > _MAX_WORDS:
            return []
        result = []
        last = 0.
        for row in rows:
            if len(row) != 3:
                return []
            start, end, word = row
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not (last <= start < end <= _MAX_SECONDS and isinstance(word, str) and word.strip())):
                return []
            result.append(dict(word=word, start=start, end=end))
            last = start
        verify()
        return [] if cancel.is_set() else result
    except (OSError, ValueError, TypeError):
        return []


def recognize(path: str, model: str, track: int) -> list[reread.Word]:
    """Private reread child only. Decode the selected track on the player's clock."""
    from . import offline, speech_collect

    offline.set_offline(True)
    offline.install_network_guard()
    _check(path, model, track)
    import av
    import numpy as np
    from faster_whisper import WhisperModel

    decoder = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=2,
                           local_files_only=True)
    pcm = np.empty(_WINDOW, dtype=np.int16)
    offset = filled = characters = 0
    words: list[reread.Word] = []

    def flush() -> None:
        nonlocal offset, filled, characters
        samples = pcm[:filled].astype("float32") / 32768.
        if samples.any():
            segments, _ = decoder.transcribe(samples, word_timestamps=True,
                                              condition_on_previous_text=False)
            for segment in segments:
                for word in segment.words or ():
                    characters += len(word.word)
                    if len(words) >= _MAX_WORDS or characters > 4_000_000:
                        raise ValueError
                    if not (math.isfinite(word.start) and math.isfinite(word.end)):
                        raise ValueError
                    if word.word.strip() and 0 <= word.start < word.end <= filled / _RATE:
                        words.append((offset / _RATE + word.start, offset / _RATE + word.end, word.word))
        offset += filled
        filled = 0

    state = speech_collect.Decoding()
    with voice_note._open_audio(path) as stream:
        for block in speech_collect._sound(av, stream, _RATE, state, track):
            size = block if isinstance(block, int) else block.samples
            if state.damaged or state.own_clock or offset + filled + size > _MAX_SECONDS * _RATE:
                raise ValueError
            at = 0
            while at < size:
                count = min(_WINDOW - filled, size - at)
                pcm[filled:filled + count] = (0 if isinstance(block, int)
                                               else block.to_ndarray().reshape(-1)[at:at + count])
                filled += count
                at += count
                if filled == _WINDOW:
                    flush()
    if state.damaged or state.own_clock:
        raise ValueError
    if filled:
        flush()
    return words

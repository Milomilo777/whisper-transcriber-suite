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


def _installed(path: str, model: str, ordinal: int, *, read: bool = False) -> str:
    folder = hub.derive_hub_from_model_path(model) or hub.default_hub_folder()
    local = [str(hub.model_folder_for(folder, "faster-whisper-"+size))
             for size in ("base", "small", "medium", "large-v3-turbo", "large-v3", "tiny")]
    # Keep the configured recognizer for transcription. Prefer multilingual
    # Base for the second pass, including when only the hub is configured.
    candidates = [model, *local] if read else [*local[:-1], model, local[-1]]
    for candidate in dict.fromkeys(candidates):
        try:
            _check(path, candidate, ordinal)
            return candidate
        except (OSError, ValueError):
            continue
    raise ValueError


def transcribe(path: str, model: str, track: int | None, cancel: Event) -> list[dict]:
    """Run in a background thread. An empty reading leaves manual timing available."""
    if cancel.is_set():
        return []
    ordinal = 0 if track is None else track
    try:
        model = _installed(path, model, ordinal, read=True)
        verify = audio_input_guard(path, require_stamp=True)
        rows = reread._run(dict(script_timing=True, parent_pid=os.getpid(), path=path,
                                model=model, track=ordinal), cancel)
        if cancel.is_set() or len(rows) > _MAX_WORDS:
            return []
        result = []
        last = 0.
        for row in rows:
            if len(row) not in (3, 4):
                return []
            start, end, word = row[:3]
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not (last <= start < end <= _MAX_SECONDS and isinstance(word, str) and word.strip())):
                return []
            result.append(dict(word=word, start=start, end=end))
            if len(row) == 4:
                result[-1]["probability"] = row[3]
            last = start
        verify()
        return [] if cancel.is_set() else result
    except (OSError, ValueError, TypeError):
        return []


def recognize(path: str, model: str, track: int, windows: list[Window] | None = None) -> list[reread.Word]:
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

    pending = iter(_groups(windows or []))
    group = next(pending, None)
    language = ""

    def force(batch: list[Window], samples) -> None:
        nonlocal language
        start = max(0, round(batch[0][0]*_RATE)-offset)
        stop = round(batch[-1][1]*_RATE)-offset
        piece = samples[start:stop]
        if not language:
            language = decoder.detect_language(audio=samples[:30*_RATE])[0] if decoder.model.is_multilingual else "en"
        rows = _force(decoder, piece, language, [text for _, _, text in batch])
        if not rows and len(batch) > 1:
            mid = len(batch)//2
            force(batch[:mid], samples)
            force(batch[mid:], samples)
            return
        for row in rows:
            shift = (offset+start)/_RATE
            words.append((shift+row[0], shift+row[1], row[2], row[3]))
        if not rows:
            words.append((0., 0., batch[0][2], 0.))

    def flush(final: bool = False) -> None:
        nonlocal offset, filled, characters, group
        samples = pcm[:filled].astype("float32") / 32768.
        if windows is not None:
            while group and (final or round(group[-1][1]*_RATE) <= offset+filled):
                force(group, samples)
                group = next(pending, None)
            if group and not final:
                keep = min(30*_RATE, filled//2)
                pcm[:keep] = pcm[filled-keep:filled]
                offset += filled-keep
                filled = keep
                return
        elif samples.any():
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
                        item = (offset / _RATE + word.start, offset / _RATE + word.end, word.word)
                        prob = getattr(word, "probability", None)
                        words.append(item if prob is None else (*item, float(prob)))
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
        flush(final=True)
    return words


def _force(decoder, pcm, language: str, texts: list[str]) -> list[tuple[float, float, str, float]]:
    """One encoder window. Map word boundaries back to literal line token counts."""
    from faster_whisper.audio import pad_or_trim
    from faster_whisper.tokenizer import Tokenizer
    import numpy as np

    tokenizer = Tokenizer(decoder.hf_tokenizer, decoder.model.is_multilingual,
                          task="transcribe", language=language)
    lines = [tokenizer.encode(" " + text.strip()) for text in texts]
    ids = [token for line in lines for token in line]
    if not all(lines) or not ids or max(ids) >= tokenizer.eot or not pcm.any():
        return []
    if len(ids) > 440:
        return []
    features = decoder.feature_extractor(pcm)
    frames = min(len(pcm)//160, features.shape[-1])
    if not 2 <= frames <= 3000:
        return []
    results = decoder.find_alignment(tokenizer, [ids], decoder.encode(pad_or_trim(features)), frames)
    if not results or not results[0]:
        return []
    words = iter(results[0])
    rows = []
    for line, text in zip(lines, texts):
        group = []
        remaining = len(line)
        while remaining > 0:
            w = next(words, None)
            if not w or not w["tokens"]:
                return []
            group.append(w)
            remaining -= len(w["tokens"])
        if remaining:
            return []
        a, b = float(group[0]["start"]), float(group[-1]["end"])
        prob = sum(float(w["probability"]) for w in group)/len(group)
        # DTW can attach leading silence to the first word and trailing
        # silence to the last. Trim only inside those boundary words.
        if 0 <= a < b <= len(pcm)/_RATE and b-a >= .1:
            samples = pcm[round(a*_RATE):round(b*_RATE)]
            energy = np.abs(samples[:len(samples)//320*320].reshape(-1, 320)).mean(axis=1)
            active = np.flatnonzero(energy > np.percentile(energy, 90)*.09)
            if active.size:
                b = max(float(group[-1]["start"]), min(b, a+(int(active[-1])+4)*.02))
                a = min(float(group[0]["end"]), a+max(0, int(active[0])-3)*.02)
        rows.append((a, b, text, prob))
    return rows


Window = tuple[float, float, str]


def _groups(windows: list[Window]):
    group: list[Window] = []
    for item in windows:
        a, b, _ = item
        if group and (b-group[0][0] > 27 or a-group[-1][1] > 1.5 or len(group) >= 12):
            yield group
            group = []
        group.append(item)
    if group:
        yield group


def refine(path: str, model: str, track: int | None, cancel: Event,
           windows: list[Window]) -> list[reread.Word]:
    if cancel.is_set() or not windows:
        return []
    ordinal = 0 if track is None else track
    try:
        candidate = _installed(path, model, ordinal)
        verify = audio_input_guard(path, require_stamp=True)
        rows = reread._run(dict(script_timing=True, parent_pid=os.getpid(), path=path,
                                model=candidate, track=ordinal, windows=windows), cancel)
        verify()
        return [] if cancel.is_set() or len(rows) != len(windows) else rows
    except (OSError, ValueError, TypeError):
        return []

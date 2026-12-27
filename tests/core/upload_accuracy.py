"""Local speech fixtures for the opt-in upload test. Never fetch missing assets."""
from functools import partial
import math
from pathlib import Path
from types import SimpleNamespace

from tools import benchmark_multilingual as bm

OPTIONS = dict(beam_size=1, temperature=0.0, vad_filter=False)


def inputs(source):
    raw = source.read_text(encoding="utf-8-sig")
    rows = bm.read_tsv(raw)
    if not rows or len(rows) != sum(bool(line.strip()) for line in raw.splitlines()):
        raise ValueError("Expected distinct WAV files and references")
    if any(Path(name).name != name or "\\" in name for name in rows):
        raise ValueError("Keep WAV files beside the manifest")
    return [(source.parent / name, ref) for name, (_, ref) in rows.items()]


def checked_text(segments, seconds, lang):
    parts = []
    for s in segments:
        if not (0 <= s.start < s.end <= seconds + .02 and math.isfinite(s.end)):
            raise ValueError("Invalid speech time")
        parts.append(s.text.strip())
    text = " ".join(parts)
    if not bm.normalize(text, lang):
        raise ValueError("Missing speech")
    return text


def decoder(folder):
    import faster_whisper
    for name in ("model.bin", "tokenizer.json", "config.json"):
        if not (folder / name).is_file():
            raise ValueError("Incomplete local model")
    from core.backends.faster_whisper_be import FasterWhisperBackend
    from core.config import DEFAULT_CONFIG

    backend = FasterWhisperBackend()
    backend._read_safeguards(DEFAULT_CONFIG)
    backend._device = backend._requested_device = "cpu"
    backend._compute_type = "int8"
    engine = faster_whisper.WhisperModel(str(folder.resolve()), device="cpu", compute_type="int8",
                                       cpu_threads=2, local_files_only=True)
    engine.transcribe = partial(engine.transcribe, **OPTIONS)
    backend._model = engine
    backend._ready = True
    return backend


def decode(model, wav, lang):
    bm._seed_decoder()
    rows, info = model.transcribe_to_segments(str(wav), language=lang)
    if info.language != lang:
        raise ValueError("Unexpected decoder language")
    return [SimpleNamespace(**row) for row in rows]

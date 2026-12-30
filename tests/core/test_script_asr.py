"""A real local decode and a synthetic recognizer. No model or network required."""
from io import StringIO
import json
import sys
from threading import Event
from types import SimpleNamespace
import wave

import pytest

from core import offline, reread, script_asr


@pytest.fixture
def _isolate_transcriber_globals():
    # No general transcription pipeline or its optional integrations here.
    pass


@pytest.fixture
def job(tmp_path, monkeypatch):
    path = tmp_path / "کتاب 中文.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(b"\x00\x10" * 32000)
    folder = tmp_path / "models--Systran--faster-whisper-tiny"
    folder.mkdir()
    for name in ("model.bin", "config.json", "tokenizer.json"):
        (folder / name).write_bytes(b"{}")
    monkeypatch.setattr(reread, "fits", lambda slug: slug == "faster-whisper-tiny")
    monkeypatch.setattr(reread, "_run", lambda *args: pytest.fail("unexpected worker"))
    return str(path), str(folder), None, Event()


def test_reader_clock_and_isolation(job, monkeypatch):
    guarded = []
    monkeypatch.setattr(offline, "install_network_guard", lambda: guarded.append(True))
    monkeypatch.setattr(script_asr, "_WINDOW", 16000)
    calls = []

    class Decoder:
        def __init__(self, model, **kwargs):
            assert guarded and offline.is_offline()
            assert kwargs["local_files_only"] and model == job[1]

        def transcribe(self, samples, **kwargs):
            assert kwargs["word_timestamps"] and not kwargs["condition_on_previous_text"]
            assert samples.shape == (16000,) and samples[0] == 0.125
            calls.append(len(samples))
            word = SimpleNamespace(word=" می‌روم", start=0.25, end=0.75)
            return [SimpleNamespace(words=[word], text=word.word)], None

    def worker(request, cancel):
        assert cancel is job[-1] and request.pop("parent_pid")
        assert set(request) == {"script_timing", "path", "model", "track"}
        with monkeypatch.context() as mp:
            mp.setattr(sys, "stdin", StringIO(json.dumps(request)))
            mp.setattr(sys, "stdout", StringIO())
            mp.setenv("HF_HUB_OFFLINE", "1")
            assert reread.main() == 0
            return json.loads(sys.stdout.getvalue())

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Decoder))
    monkeypatch.setattr(reread, "_run", worker)
    assert script_asr.transcribe(*job) == [
        dict(word=" می‌روم", start=.25, end=.75), dict(word=" می‌روم", start=1.25, end=1.75)]
    assert calls == [16000, 16000]


def test_second_track_preserves_leading_gap(job, tmp_path, monkeypatch):
    from fractions import Fraction
    import av
    import numpy as np

    path = str(tmp_path / "delayed.mkv")
    with av.open(path, "w") as container:
        streams = [container.add_stream("pcm_s16le", rate=16000) for _ in range(2)]
        for stream in streams:
            stream.layout = "mono"
        for i, stream in enumerate(streams):
            pcm = np.full((1, 16000), 4096 * (i + 1), dtype=np.int16)
            frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
            frame.sample_rate, frame.time_base, frame.pts = 16000, Fraction(1, 16000), i * 32000
            container.mux(stream.encode(frame))
            container.mux(stream.encode(None))

    def decode(samples, **kwargs):
        assert len(samples) == 16000 and np.all(samples == .25)
        word = SimpleNamespace(word="字", start=0., end=1.)
        return [SimpleNamespace(words=[word], text=word.word)], None

    monkeypatch.setattr(script_asr, "_WINDOW", 16000)
    monkeypatch.setattr(offline, "install_network_guard", lambda: None)
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(
        WhisperModel=lambda *a, **kw: SimpleNamespace(transcribe=decode)))
    assert script_asr.recognize(path, job[1], 1) == [(2., 3., "字")]


@pytest.mark.parametrize("reason", ["cancel", "model", "tokenizer", "remote", "track", "memory"])
def test_manual_without_launch(job, monkeypatch, reason):
    from pathlib import Path
    path, model, track, cancel = job
    if reason == "cancel":
        cancel.set()
    if reason == "model":
        model = ""
    if reason == "tokenizer":
        (Path(model) / "tokenizer.json").unlink()
    if reason == "remote":
        path = "https://example.invalid/lecture.mp4"
    if reason == "track":
        track = -1
    if reason == "memory":
        monkeypatch.setattr(reread, "fits", lambda slug: False)
    assert script_asr.transcribe(path, model, track, cancel) == []


@pytest.mark.parametrize("reason", ["cancel", "changed", "crash", "nan", "backwards"])
def test_discard_entire_result(job, monkeypatch, reason):
    def worker(request, cancel):
        assert request["track"] == 2
        if reason == "cancel":
            cancel.set()
        if reason == "changed":
            with open(job[0], "ab") as out:
                out.write(b"changed")
        if reason == "crash":
            raise ValueError
        end = float("nan") if reason == "nan" else 2
        start = .1 if reason == "backwards" else 1
        return [(.5, 1, "a"), (start, end, "b")]
    monkeypatch.setattr(reread, "_run", worker)
    assert script_asr.transcribe(job[0], job[1], 2, job[-1]) == []


def test_forced_script_tokens_and_bounds(job, monkeypatch):
    from core.script_asr import _force
    import numpy as np
    import faster_whisper.tokenizer as tok
    calls = []
    tokenizer = SimpleNamespace(encode=lambda s: [ord(c) for c in s.strip()], eot=50000)
    monkeypatch.setattr(tok, "Tokenizer", lambda *args, **kwargs: tokenizer)

    def find(t, ids, encoded, frames):
        calls.append((ids, encoded, frames))
        return [[dict(tokens=row, probability=.8, start=.2, end=.75)] for row in ids]

    decoder = SimpleNamespace(hf_tokenizer=None, model=SimpleNamespace(is_multilingual=True),
                              feature_extractor=lambda x: np.ones((80, len(x)//160)),
                              encode=lambda x: x.shape, find_alignment=find)
    pcm = np.full(16000, .2, dtype=np.float32)
    result = _force(decoder, pcm, "fa", ["می‌روم"])
    assert calls == [([[ord(c) for c in "می‌روم"]], (80, 3000), 100)]
    assert result == [(.2, .75, "می‌روم", .8)]
    assert not _force(decoder, pcm, "fa", ["آ"*450])
    assert not _force(decoder, pcm, "fa", ["😀"])
    assert len(calls) == 1


def test_alignment_model_prefers_installed_base(job, monkeypatch):
    from pathlib import Path
    path, tiny, track, cancel = job
    base = Path(tiny).with_name("models--Systran--faster-whisper-base")
    seen = []
    def check(p, m, t):
        if m != str(base):
            raise ValueError
        seen.append(m)
    monkeypatch.setattr(script_asr, "_check", check)
    monkeypatch.setattr(reread, "_run", lambda data, event: [(0, 1, "line", .9)])
    assert script_asr.refine(path, tiny, track, cancel, [(0., 1., "line")])
    assert seen == [str(base)]
    cancel.set()
    assert not script_asr.refine(path, tiny, track, cancel, [(0., 1., "line")])
    assert len(seen) == 1


def test_hub_only_finds_local_asr(job, monkeypatch):
    from pathlib import Path
    path, tiny, track, cancel = job
    folder = Path(tiny).parent
    monkeypatch.setattr(reread, "fits", lambda slug: slug == "faster-whisper-tiny")
    monkeypatch.setattr(reread, "_run", lambda data, event: [(0, 1, "word")] if data["model"] == tiny else [])
    assert script_asr.transcribe(path, str(folder), track, cancel)

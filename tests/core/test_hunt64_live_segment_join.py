"""A Japanese word split across model segments must survive one Live chunk."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import live


@pytest.mark.parametrize("engine", ["whisper_cpp", "mlx_whisper"])
def test_live_adapters_keep_thai_phrase_space_without_assuming_confidence(monkeypatch, engine):
    from core import transcriber
    from core.backends import mlx_whisper_be, whisper_cpp

    raw = [dict(start=0, end=1, text="ไทย"), dict(start=1, end=2, text=" ดี")]
    if engine == "whisper_cpp":
        backend = whisper_cpp.WhisperCppBackend()
        backend._ready = True
        backend._model = SimpleNamespace(detected_language="th", transcribe=lambda audio, **_kw: [
            SimpleNamespace(**item) for item in raw])
        # The backend decodes the chunk in-process before inference; the chunk file is not real here.
        monkeypatch.setattr(whisper_cpp, "_decode_audio", lambda _path: [0.0] * 1600)
    else:
        segments, language = mlx_whisper_be.map_result({"language": "th", "segments": raw}, want_words=False)
        backend = SimpleNamespace(transcribe_to_segments=lambda *a, **kw: (
            segments, SimpleNamespace(language=language)))
    monkeypatch.setattr(transcriber, "_ALT_BACKEND", backend)
    monkeypatch.setattr(transcriber, "_ALT_BACKEND_NAME", engine)
    monkeypatch.setattr(transcriber, "MODEL_READY", True)
    monkeypatch.setitem(transcriber.config, "transcribe_backend", engine)
    result = transcriber.transcribe_chunk_to_text("chunk.wav")
    assert result["text"] == "ไทย ดี"
    assert result["language"] == "th" and result["language_probability"] == 0


def test_japanese_word_survives_live_chunk_and_journal(tmp_path, monkeypatch):
    from core import transcriber

    # Tokyo, split between the two characters of the place name.
    left, right = "\u6771", "\u4eac"
    segments = [
        SimpleNamespace(text=left, start=0.0, end=0.5),
        SimpleNamespace(text=right, start=0.5, end=1.0),
    ]
    info = SimpleNamespace(language="ja", language_probability=1.0)
    runner = SimpleNamespace(transcribe=lambda *a, **kw: (iter(segments), info))
    monkeypatch.setitem(transcriber.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setattr(transcriber, "MODEL_READY", True)
    monkeypatch.setattr(transcriber, "MODEL", runner)
    monkeypatch.setattr(transcriber, "_whisper_runner", lambda *a, **kw: runner)
    session = live.LiveSession(
        lambda path: transcriber.transcribe_chunk_to_text(path, language="ja"),
        str(tmp_path / "session"),
    )
    session._consume_one((1, b"\x00\x30" * 16000, 0.0, 16000))
    captions = [ev.text for ev in session.drain_events() if ev.kind == "text"]
    journal = Path(session.journal_path).read_text(encoding="utf-8")
    assert (captions, journal) == ([left + right], left + right + "\n")


@pytest.mark.parametrize(("language", "left", "right", "expected"), [
    ("en", "one", "two", "one two"),
    ("ja", "\u6771", " \u4eac", "\u6771 \u4eac"),
    ("ko", "\ud55c", "\uad6d", "\ud55c \uad6d"),
    ("th", "\u0e01", "\u0e02", "\u0e01\u0e02"),
])
def test_live_segment_boundaries_respect_script_and_spaces(monkeypatch, language, left, right, expected):
    from core import transcriber

    backend = SimpleNamespace(transcribe_to_segments=lambda *a, **kw: (
        [{"text": left}, {"text": " "}, {"text": right}], SimpleNamespace(language=language),
    ))
    monkeypatch.setattr(transcriber, "_ALT_BACKEND", backend)
    monkeypatch.setattr(transcriber, "_ALT_BACKEND_NAME", "whisper_cpp")
    monkeypatch.setattr(transcriber, "MODEL_READY", True)
    monkeypatch.setitem(transcriber.config, "transcribe_backend", "whisper_cpp")
    assert transcriber.transcribe_chunk_to_text("chunk.wav")["text"] == expected


@pytest.mark.parametrize("slug", ["small", "tiny.en", "large-v3-turbo"])
def test_live_translate_never_runs_incompatible_model(monkeypatch, slug):
    from core import transcriber

    received = []
    def decode(path, **kwargs):
        received.append(kwargs)
        return [], SimpleNamespace(language="es")

    monkeypatch.setattr(transcriber, "MODEL_READY", True)
    monkeypatch.setattr(transcriber, "MODEL", object())
    monkeypatch.setattr(transcriber, "_whisper_runner", lambda *a, **k: SimpleNamespace(transcribe=decode))
    monkeypatch.setattr(transcriber, "config", dict(transcribe_backend="faster_whisper", whisper_model=slug))
    if slug == "small":
        transcriber.transcribe_chunk_to_text("chunk.wav", language="es", english_output=True)
        assert received[0]["task"] == "translate" and received[0]["language"] == "es"
        transcriber.transcribe_chunk_to_text("chunk.wav", language="es")
        assert "task" not in received[1]
    else:
        with pytest.raises(RuntimeError):
            transcriber.transcribe_chunk_to_text("chunk.wav", english_output=True)
        assert not received

"""A Japanese word split across model segments must survive one Live chunk."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import live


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

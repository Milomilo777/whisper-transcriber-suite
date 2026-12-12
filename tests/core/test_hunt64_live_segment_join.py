"""A Japanese word split across model segments must survive one Live chunk."""
from pathlib import Path
from types import SimpleNamespace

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

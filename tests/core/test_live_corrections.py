"""A live line gets the user's corrections before it reaches the journal and the screen."""
from __future__ import annotations

from pathlib import Path

from core import corrections, live


def _session(folder: Path, **extra: object) -> live.LiveSession:
    return live.LiveSession(
        transcribe_chunk=lambda _path: {"text": "I met Jon today"}, work_dir=str(folder), **extra)


def _lines(session: live.LiveSession) -> list[str]:
    session._consume_one((1, b"\x01\x00" * 16000, 0.0, 16000))
    return [event.text for event in session.drain_events() if event.kind == "text"]


def test_a_live_line_is_corrected_in_the_journal_and_on_screen(tmp_path: Path) -> None:
    rules = corrections.parse("Jon = John").rules
    session = _session(tmp_path, correct_line=lambda text: corrections.correct_text(text, rules)[0])
    assert _lines(session) == ["I met John today"]
    assert "I met John today" in Path(session.journal_path).read_text(encoding="utf-8")


def test_a_failing_correction_keeps_the_recognised_line(tmp_path: Path) -> None:
    def fail(_text: str) -> str:
        raise ValueError("broken rule")

    assert _lines(_session(tmp_path, correct_line=fail)) == ["I met Jon today"]

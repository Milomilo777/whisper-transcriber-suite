"""Tests for applying and undoing subtitle line breaks in TranscriptViewer."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.dialogs import transcript_viewer as tv
from core import subtitle_qc


def _make_viewer(
    segments: list[dict[str, Any]],
    *,
    language: str | None = None,
) -> tv.TranscriptViewer:
    """Build a lightweight TranscriptViewer double without a Tk window."""
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.segments = segments
    viewer.language = language
    viewer._dirty = False
    viewer._closing = False
    viewer._active_segment_idx = None
    viewer._find_dialog = None
    limits = subtitle_qc.limits_for_language(language)
    viewer._qc_issues = subtitle_qc.check_segments(segments, limits=limits)
    viewer._populate_listbox = lambda: None  # type: ignore[method-assign]
    return viewer


def test_apply_line_break_and_undo_redo_preserves_words_and_times():
    words = [
        {"start": 0.0, "end": 0.5, "word": "The", "probability": 0.9},
        {"start": 0.5, "end": 1.0, "word": "quick", "probability": 0.9},
    ]
    segments = [
        {
            "start": 0.0,
            "end": 5.0,
            "text": "The quick brown fox jumps over the lazy dog and runs away",
            "words": deepcopy(words),
        },
        {"start": 5.5, "end": 7.0, "text": "Short line"},
    ]
    original = deepcopy(segments)
    viewer = _make_viewer(segments, language="en")

    suggestion = viewer._qc_suggestion_for_cue(0)
    assert suggestion is not None
    assert viewer._qc_suggestion_for_cue(1) is None

    assert viewer._apply_cue_line_break(0, suggestion) is True
    assert viewer._dirty is True
    assert viewer.segments[0]["text"].count("\n") == 1
    assert " ".join(viewer.segments[0]["text"].split()) == original[0]["text"]
    assert viewer.segments[0]["start"] == 0.0
    assert viewer.segments[0]["end"] == 5.0
    assert viewer.segments[0]["words"] == words
    # Input list was not mutated.
    assert segments == original

    # Undo restores the exact original segment and clears dirty.
    viewer._undo_edit()
    assert viewer.segments == original
    assert viewer._dirty is False

    # Redo re-applies the break.
    viewer._redo_edit()
    assert viewer.segments[0]["text"].count("\n") == 1
    assert viewer.segments[0]["words"] == words
    assert viewer._dirty is True


def test_apply_line_break_cjk_keeps_words_intact():
    # A CJK word token spanning the break must NOT be discarded when applying a line break.
    words = [{"start": 0.0, "end": 4.0, "word": "今天天气非常好我们一起去公园散步吧", "probability": 0.95}]
    segments = [{
        "start": 0.0,
        "end": 4.0,
        "text": "今天天气非常好我们一起去公园散步吧",
        "words": deepcopy(words),
    }]
    viewer = _make_viewer(segments, language="zh")
    suggestion = viewer._qc_suggestion_for_cue(0)
    assert suggestion is not None

    assert viewer._apply_cue_line_break(0, suggestion) is True
    assert viewer.segments[0]["text"].count("\n") == 1
    assert viewer.segments[0]["text"].replace("\n", "") == "今天天气非常好我们一起去公园散步吧"
    assert viewer.segments[0]["words"] == words


def test_apply_all_line_breaks_is_single_undo_step(monkeypatch):
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(tv, "notify", lambda _parent, msg, kind="info": notices.append((msg, kind)))

    segments = [
        {"start": 0.0, "end": 5.0, "text": "The quick brown fox jumps over the lazy dog and runs away"},
        {"start": 5.5, "end": 7.0, "text": "Short line"},
        {"start": 7.5, "end": 12.0, "text": "Another long subtitle cue that breaks nicely into two lines"},
    ]
    original = deepcopy(segments)
    viewer = _make_viewer(segments, language="en")

    viewer._apply_all_line_breaks()
    assert viewer._dirty is True
    assert viewer.segments[0]["text"].count("\n") == 1
    assert viewer.segments[1]["text"] == "Short line"
    assert viewer.segments[2]["text"].count("\n") == 1
    assert len(notices) == 1
    assert notices[0][1] == "success"

    # One undo restores every cue to the exact original.
    viewer._undo_edit()
    assert viewer.segments == original
    assert viewer._dirty is False


def test_apply_line_break_guards_when_closing_or_out_of_range():
    segments = [{"start": 0.0, "end": 5.0, "text": "The quick brown fox jumps over the lazy dog and runs away"}]
    viewer = _make_viewer(segments, language="en")
    suggestion = viewer._qc_suggestion_for_cue(0)
    assert suggestion is not None

    assert viewer._apply_cue_line_break(5, suggestion) is False
    viewer._closing = True
    assert viewer._apply_cue_line_break(0, suggestion) is False
    assert viewer.segments[0]["text"].count("\n") == 0

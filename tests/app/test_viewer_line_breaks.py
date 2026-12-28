"""Tests for applying and undoing subtitle line breaks in TranscriptViewer."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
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
    viewer._row_menu = None  # __init__ sets it; the row menu is created on first use
    limits = subtitle_qc.limits_for_language(language)
    viewer._qc_issues = subtitle_qc.check_segments(segments, limits=limits)
    viewer._populate_listbox = lambda: None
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
    parts = ["今天天气非常好", "我们一起去", "公园散步吧"]
    words = [{"start": i, "end": i + 1, "word": word, "probability": 0.95}
             for i, word in enumerate(parts)]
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
    assert viewer.segments[0]["text"] == parts[0] + "\n" + "".join(parts[1:])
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


def test_break_confirmation_asks_before_changing_the_cue(monkeypatch):
    cue = {"start": 0.0, "end": 5.0, "text": "The quick brown fox jumps over the lazy dog and runs away"}
    viewer = _make_viewer([cue])
    suggestion = viewer._qc_suggestion_for_cue(0)
    assert suggestion is not None
    prompts = []
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda title, body, **kw: prompts.append(body) or False)
    viewer._confirm_apply_line_break(0, cue, suggestion)
    assert prompts == ["Apply this line break?\n\n" + "\n".join(suggestion)]
    assert viewer.segments[0] is cue


def test_context_menu_callback_cannot_wrap_a_replacement_cue(monkeypatch):
    text = "The quick brown fox jumps over the lazy dog and runs away"
    viewer = _make_viewer([{"start": 0.0, "end": 5.0, "text": text}])
    viewer.tree = SimpleNamespace(
        identify_row=lambda _y: "0", selection=lambda: ("0",),
        selection_set=lambda _row: None, exists=lambda _row: False,
    )
    viewer._reading_enabled = SimpleNamespace(get=lambda: False)
    commands = {}
    menu = SimpleNamespace(
        add_command=lambda label, command, **_kw: commands.update({label: command}),
        tk_popup=lambda *_a: None, grab_release=lambda: None,
        after=lambda *_a: None, destroy=lambda: None,
    )
    monkeypatch.setattr(tv.tk, "Menu", lambda *_a, **_kw: menu)
    prompts = []
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **_kw: prompts.append(a) or True)

    viewer._on_segment_right_click(SimpleNamespace(y=0, x_root=0, y_root=0))
    replacement = [{"start": 8.0, "end": 13.0, "text": text}]
    viewer.segments = replacement
    next(command for label, command in commands.items() if label.startswith("Apply line break"))()

    assert prompts == []
    assert viewer.segments == replacement


def test_karaoke_caption_keeps_break_when_highlighting_a_word():
    viewer = _make_viewer([{
        "start": 0.0, "end": 2.0, "text": "Hello\nworld",
        "words": [{"word": "Hello", "start": 0.0, "end": 1.0},
                  {"word": "world", "start": 1.0, "end": 2.0}],
    }])
    viewer._active_segment_idx = 0
    viewer._active_word_idx = None
    captions = []
    viewer._words_lbl = SimpleNamespace(configure=lambda *, text: captions.append(text))

    viewer._update_karaoke(1.5)

    assert captions == ["Hello\n[world]"]

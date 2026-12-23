"""Transcript flags follow source cues even when the visible list changes."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv


def _viewer(monkeypatch):
    monkeypatch.setattr(tv.script_fonts, "tree_row_tags", lambda *a, **kw: ())
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.segments = [
        {"start": 0, "end": 3, "text": "hidden", "suspect": True},
        {"start": 2, "end": 2.5, "text": "keep one", "suspect": True,
         "words": [{"probability": 0.9}, {"probability": 0.4}]},
        {"start": 3, "end": 4, "text": "keep two", "words": [{"probability": 0.85}]},
        {"start": 5, "end": 7, "text": "keep three", "words": [{"probability": 0.6}]},
    ]
    viewer._active_segment_idx = viewer._find_dialog = viewer.language = None
    viewer._closing = viewer._dirty = False
    viewer.search_var = SimpleNamespace(get=lambda: "keep")
    viewer.tree = Mock()
    viewer.tree.cget.return_value = ("#all",)
    viewer.tree.get_children.return_value = ()
    viewer.tree.selection.return_value = ()
    viewer.tree.focus.return_value = ""
    viewer.tree.yview.return_value = (0.0, 1.0)
    viewer._flag_reason = Mock()
    viewer._next_flag_btn = Mock()
    viewer._reading_scroll = Mock()
    viewer._reading_enabled = SimpleNamespace(get=lambda: False)
    viewer._seek_to = viewer._set_active_segment = Mock()
    viewer._refresh_caption = viewer._refresh_quality = viewer._refresh_reading = Mock()
    viewer._populate_listbox()
    return viewer


def test_rebuilding_rows_before_the_reason_label_exists(monkeypatch):
    viewer = _viewer(monkeypatch)
    del viewer._flag_reason
    viewer._show_edit_revision(list(viewer.segments))
    assert viewer._flagged_indices == [1, 3]


def test_all_reasons_survive_hidden_predecessor_and_hover_never_seeks(monkeypatch):
    viewer = _viewer(monkeypatch)
    assert viewer.filtered_indices == [1, 2, 3]
    assert viewer._tags_for(1) == ("suspect", "ts_warn", "conf_low")
    viewer.tree.focus.return_value = "3"
    viewer.tree.identify_row.return_value = "1"
    viewer._on_flag_hover(SimpleNamespace(y=40))
    text = viewer._flag_reason.configure.call_args.kwargs["text"]
    for reason in ("Suspect text", "Overlaps previous line", "under 1 s", "Word confidence below 60%"):
        assert reason in text
    viewer.tree.identify_row.return_value = "2"
    viewer._on_tree_scroll("0.2", "0.5")
    viewer._flag_reason.configure.assert_called_with(text="")
    viewer._on_flag_leave(None)
    assert "Word confidence below 85%" in viewer._flag_reason.configure.call_args.kwargs["text"]
    viewer._seek_to.assert_not_called()
    viewer.tree.selection_set.assert_not_called()


@pytest.mark.parametrize(("reason", "label"), [
    ("repetition", "Repeated words"),
    ("repeated-line", "Repeated line"),
    ("bag-of-hallucinations", "Often misheard phrase"),
    ("vad-disagreement", "No speech detected here"),
    ("read again: Whisper had skipped this stretch", "Whisper skipped this part on the first pass"),
    ("manual", "Suspect text"),
    ({"unknown": True}, "Suspect text"),
])
def test_saved_reason_is_explained_without_showing_internal_codes(monkeypatch, reason, label):
    viewer = _viewer(monkeypatch)
    viewer.segments[1]["suspect_reason"] = reason
    viewer._next_flag()
    text = viewer._flag_reason.configure.call_args.kwargs["text"]
    assert label in text and "Overlaps previous line" in text and "60%" in text
    assert str(reason) not in text


@pytest.mark.parametrize(("start", "end"), [(3.1, 4.1), (0.14, 1.14)])
def test_one_second_decimal_cue_is_not_short_or_flagged_by_a_stale_reason(start, end):
    cue = {"start": start, "end": end, "suspect": False, "suspect_reason": "repetition"}
    flags = tv._cue_flags([cue], 0)
    assert flags.explanation(1) == "" and not flags.tags()
    cue["end"] = end - 0.001
    assert tv._cue_flags([cue], 0).tags() == ("ts_warn",)


def test_overflowing_hand_edited_time_cannot_hide_a_saved_reason():
    cue = {"start": 10**400, "end": 2, "suspect": True, "suspect_reason": "repetition"}
    assert "Repeated words" in tv._cue_flags([cue], 0).explanation(1)


def test_hidden_tree_does_not_override_reading_view_scroll_or_selection(monkeypatch):
    viewer = _viewer(monkeypatch)
    viewer._reading_enabled = SimpleNamespace(get=lambda: True)
    viewer._on_tree_scroll("0.2", "0.5")
    viewer._next_flag()
    viewer._reading_scroll.set.assert_not_called()
    viewer.tree.selection_set.assert_not_called()


@pytest.mark.parametrize("probability", [None, "nan", "inf", -1, 2, "bad", 10**400])
def test_invalid_scores_are_unknown_and_do_not_mask_valid_words(probability):
    words = [{"probability": probability}, {"word": "missing"}]
    assert tv._segment_min_probability({"words": words}) is None
    assert tv._segment_min_probability({"words": words + [{"probability": 0.2}]}) == 0.2


@pytest.mark.parametrize("score", [{}, {"probability": None}, {"probability": False},
                                   {"probability": "bad"}, {"probability": 0.0}])
def test_save_preserves_unknown_confidence_and_real_zero(score):
    import json
    from core.writers import json_writer

    word = {"word": "hello", "start": 0, "end": 2, **score}
    cue = {"text": "hello", "start": 0, "end": 2, "words": [word]}
    saved = json.loads(json_writer.write([cue], preserve_metadata=True))
    assert tv._cue_flags(saved, 0) == tv._cue_flags([cue], 0)
    if not score:
        assert "probability" not in saved[0]["words"][0]


def test_next_flag_wraps_skips_green_and_respects_filter(monkeypatch):
    viewer = _viewer(monkeypatch)
    for current, destination in (("", "1"), ("1", "3"), ("2", "3"), ("3", "1")):
        viewer.tree.focus.return_value = current
        viewer._next_flag()
        viewer.tree.selection_set.assert_called_with(destination)
        viewer.tree.focus.assert_called_with(destination)
        viewer.tree.see.assert_called_with(destination)
    viewer.search_var = SimpleNamespace(get=lambda: "keep two")
    viewer._refilter()
    viewer._flag_reason.configure.assert_called_with(text="")
    viewer._next_flag_btn.state.assert_called_with(["disabled"])
    viewer.tree.selection_set.reset_mock()
    viewer._next_flag()
    viewer.tree.selection_set.assert_not_called()


def test_keyboard_selection_and_edit_history_refresh_reasons(monkeypatch):
    viewer = _viewer(monkeypatch)
    viewer.tree.focus.return_value = "3"
    viewer._on_segment_select(None)
    assert "85%" in viewer._flag_reason.configure.call_args.kwargs["text"]
    viewer._apply_cue_text(3, "keep replacement", "Edit")
    viewer._flag_reason.configure.assert_called_with(text="")
    assert viewer._flagged_indices == [1]
    viewer._undo_edit()
    assert "85%" in viewer._flag_reason.configure.call_args.kwargs["text"]
    assert viewer._flagged_indices == [1, 3]

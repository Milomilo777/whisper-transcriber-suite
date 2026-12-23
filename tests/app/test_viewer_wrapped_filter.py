"""Search should still find a displayed phrase after Apply line break."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs.transcript_viewer import TranscriptViewer
from core import subtitle_qc


def _viewer(text):
    viewer = TranscriptViewer.__new__(TranscriptViewer)
    viewer.segments = [{"start": 0.0, "end": 5.0, "text": text}]
    viewer._closing = viewer._dirty = False
    viewer._active_segment_idx = viewer._find_dialog = None
    viewer._qc_issues = subtitle_qc.check_segments(viewer.segments)
    viewer.tree = Mock()
    viewer.tree.cget.return_value = ("#all",)
    viewer.tree.get_children.return_value = ()
    viewer._tags_for = lambda index: ()
    viewer._cut_visible_rows = Mock()  # the stand-in list has no column to measure
    viewer._refresh_caption = viewer._refresh_quality = viewer._refresh_reading = Mock()
    return viewer


def test_applying_a_line_break_keeps_the_displayed_phrase_in_the_filter():
    text = "The quick brown fox jumps over the lazy dog and runs away"
    viewer = _viewer(text)
    suggestion = viewer._qc_suggestion_for_cue(0)
    assert suggestion is not None
    left, right = suggestion
    phrase = left.split()[-1] + " " + right.split()[0]
    viewer.search_var = SimpleNamespace(get=lambda: phrase)
    viewer._populate_listbox()
    assert viewer.filtered_indices == [0]
    assert viewer._apply_cue_line_break(0, suggestion)
    assert "\n" in viewer.segments[0]["text"]
    assert viewer.filtered_indices == [0], phrase
    assert viewer.tree.insert.call_args.kwargs["values"][2] == text


@pytest.mark.parametrize("separator", ["\r\n", "\r", "\n"])
def test_filter_matches_the_display_without_editing_the_cue(separator):
    text = f"First{separator}line  ends"
    viewer = _viewer(text)
    viewer.search_var = SimpleNamespace(get=lambda: "FIRST line")
    viewer._refilter()
    assert viewer.filtered_indices == [0]
    assert viewer.tree.insert.call_args.kwargs["values"][2] == "First line  ends"
    assert viewer.segments[0]["text"] == text
    viewer.search_var = SimpleNamespace(get=lambda: "another line")
    viewer._refilter()
    assert viewer.filtered_indices == []


def test_pasted_line_breaks_preserve_script_folding_and_speaker_search():
    viewer = _viewer("\u06a9\u062a\u0627\u0628\n\u06f2")
    viewer.segments[0]["speaker"] = "Teacher"
    viewer.search_var = SimpleNamespace(get=lambda: "\u0643\u062a\u0627\u0628\r\n2")
    viewer._refilter()
    assert viewer.filtered_indices == [0]
    viewer.search_var = SimpleNamespace(get=lambda: "teacher")
    viewer._refilter()
    assert viewer.filtered_indices == [0]

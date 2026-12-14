"""Regression: live VLC karaoke highlighting must not crash when a
loaded segment carries a NON-NUMERIC ``start`` / ``end`` value.

``_update_karaoke`` runs on every ~250-ms playhead tick. It read each
segment's ``start`` (to build the bisect list) and the candidate
segment's ``start`` / ``end`` with a bare ``float(seg.get(...))``. A
single hand-edited / locale-formatted transcript whose ``start`` is a
European decimal string (``"1,5"``) or a stray ``"abc"`` made that
``float()`` raise ``ValueError`` mid-tick — and because the exception
propagated out of the tick callback, it broke ALL subsequent karaoke
highlighting for the whole playback session. The defensive
``_seg_float`` helper (added for exactly this malformed input) was used
elsewhere in the viewer but NOT on these three reads.

This test exercises the pure highlight seam without a Tk root, a media
file, VLC, or a network: ``_update_karaoke`` driven against an instance
built with ``TranscriptViewer.__new__`` plus stubbed attributes (the
words label + the active-segment setter). On the pre-fix code it raises
``ValueError`` and fails.
"""
from __future__ import annotations

import pytest


class _StubLabel:
    """Minimal stand-in for the ttk.Label the karaoke path configures."""

    def __init__(self) -> None:
        self.text = ""

    def configure(self, *, text: str = "") -> None:
        self.text = text


def _make_viewer(segments):
    """Build a TranscriptViewer instance WITHOUT running __init__ (no Tk
    root / no VLC), wired with just the attributes ``_update_karaoke``
    reads. This is the pure highlight seam for an app/dialogs Tk class."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    v = TranscriptViewer.__new__(TranscriptViewer)
    v.segments = segments  # type: ignore[attr-defined]
    v._active_segment_idx = None  # type: ignore[attr-defined]
    v._active_word_idx = None  # type: ignore[attr-defined]
    v._words_lbl = _StubLabel()  # type: ignore[attr-defined]

    # Stub the active-segment setter so we don't drag in the Treeview /
    # tag machinery; just record the index the tick would activate.
    def _set_active_segment(idx):
        v._active_segment_idx = idx  # type: ignore[attr-defined]
        v._active_word_idx = None  # type: ignore[attr-defined]

    v._set_active_segment = _set_active_segment  # type: ignore[attr-defined]
    return v


def test_edited_starts_drive_chapter_selection_and_playback_in_time_order():
    from unittest.mock import Mock

    viewer = _make_viewer([
        {"start": 0, "end": 2, "text": "First"},
        {"start": 3, "end": 4, "text": "Moved"},
        {"start": 5, "end": 7, "text": "Third"},
    ])
    viewer.tree = Mock()
    viewer._update_karaoke(3.5)
    assert viewer._active_segment_idx == 1
    viewer.segments = [viewer.segments[0], {**viewer.segments[1], "start": 10, "end": 12},
                       viewer.segments[2]]
    viewer._update_karaoke(6)
    assert viewer._active_segment_idx == 2 and viewer._words_lbl.text == "Third"
    viewer._select_segment_near(6)
    viewer.tree.selection_set.assert_called_once_with("2")
    viewer._update_karaoke(11)
    assert viewer._active_segment_idx == 1


def test_playback_returns_to_longer_speech_after_an_interjection():
    viewer = _make_viewer([
        {"start": 0, "end": 10, "text": "Speech"},
        {"start": 2, "end": 3, "text": "Yes"},
    ])
    for seconds, expected in ((2.5, 1), (4, 0), (11, None)):
        viewer._update_karaoke(seconds)
        assert viewer._active_segment_idx == expected


def test_karaoke_respects_a_spacing_correction_between_timed_words():
    from app.dialogs.transcript_viewer import _set_segment_text

    cue = {"start": 0, "end": 2, "text": "to day",
           "words": [{"word": "to", "start": 0, "end": 1},
                     {"word": " day", "start": 1, "end": 2}]}
    _set_segment_text(cue, "today")
    viewer = _make_viewer([cue])
    viewer._update_karaoke(0.5)
    assert viewer._words_lbl.text == "[to]day"
    viewer._update_karaoke(1.5)
    assert viewer._words_lbl.text == "to[day]"


def test_retimed_rows_are_located_by_time_without_reordering():
    from unittest.mock import Mock

    viewer = _make_viewer([
        {"start": 0, "end": 3, "text": "opening"},
        {"start": 10, "end": 12, "text": "moved"},
        {"start": 5, "end": 7, "text": "middle"},
    ])
    viewer.tree = Mock()
    viewer._select_segment_near(11)
    viewer.tree.selection_set.assert_called_once_with("1")
    viewer._update_karaoke(6)
    assert viewer._words_lbl.text == "middle"
    viewer._update_karaoke(11)
    assert viewer._words_lbl.text == "moved"
    viewer._update_karaoke(9)
    assert viewer._active_segment_idx is None


def test_long_cue_resumes_after_short_overlap():
    viewer = _make_viewer([
        {"start": 0, "end": 12, "text": "long"},
        {"start": 5, "end": 7, "text": "short"},
    ])
    viewer._update_karaoke(6)
    assert viewer._words_lbl.text == "short"
    viewer._update_karaoke(8)
    assert viewer._words_lbl.text == "long"


def test_update_karaoke_survives_non_numeric_start_end():
    """A segment whose start/end are non-numeric must not raise during a
    playhead tick; the offending timestamps coerce to 0.0 rather than
    breaking all live highlighting."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    segments = [
        {"start": "1,5", "end": "3,0", "text": "european decimal"},
        {"start": "abc", "end": "xyz", "text": "pure garbage"},
        {"start": None, "end": None, "text": "null timestamps"},
        {"start": 4.0, "end": 5.0, "text": "legit numeric"},
    ]
    viewer = _make_viewer(segments)

    # On the pre-fix code this raises ValueError: could not convert
    # string to float: '1,5'.
    TranscriptViewer._update_karaoke(viewer, 0.0)
    TranscriptViewer._update_karaoke(viewer, 2.0)


def test_update_karaoke_highlights_legit_segment_after_bad_one():
    """A malformed segment earlier in the list must not stop a later,
    well-formed segment from being highlighted at its playhead time."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    segments = [
        {"start": "abc", "end": "xyz", "text": "garbage"},
        {"start": 4.0, "end": 5.0, "text": "legit numeric"},
    ]
    viewer = _make_viewer(segments)

    TranscriptViewer._update_karaoke(viewer, 4.5)

    # The well-formed segment at index 1 must be the active one.
    assert viewer._active_segment_idx == 1  # type: ignore[attr-defined]
    assert viewer._words_lbl.text == "legit numeric"  # type: ignore[attr-defined]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))

"""Choosing a line must never turn on the speakers."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs.transcript_viewer import TranscriptViewer


@pytest.mark.parametrize("playing", [False, True])
@pytest.mark.parametrize("reading", [False, True])
def test_click_only_seeks(playing, reading):
    v = TranscriptViewer.__new__(TranscriptViewer)
    v.segments = [{"text": "گفت‌وگو", "start": 3.25, "end": 4}]
    v._sound = v.vlc_player = Mock()
    v._sound.is_playing.return_value = playing
    v._vlc_bind_pending = False
    v._seek_to = Mock()
    v._toggle_play = Mock()
    click = SimpleNamespace(x=2, y=3, state=0)
    if reading:
        v._line_under = lambda *args: 0
        v._seek_reading_point(click, 0)
    else:
        v.tree = Mock()
        v.tree.identify_region.return_value = "cell"
        v.tree.identify_row.return_value = "0"
        v.tree.selection.return_value = ("0",)
        v._listen_to_row(click)
    v._seek_to.assert_called_once_with(3.25)
    v._toggle_play.assert_not_called()
    if reading:
        v._play_reading_point(click, 0)
        assert v._toggle_play.call_count == int(not playing)

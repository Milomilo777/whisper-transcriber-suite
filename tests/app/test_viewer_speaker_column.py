"""The Speaker column is there only when a line has a speaker, in both directions."""
from __future__ import annotations

import pytest

from app.dialogs import transcript_viewer as tv


class Tree:
    def __init__(self, shown):
        self.options = {"columns": ("time", "speaker", "text"), "displaycolumns": shown}
        self.changes = 0

    def cget(self, name):
        return self.options[name]

    def configure(self, **options):
        self.changes += 1
        self.options.update(options)


@pytest.mark.parametrize("shown, without", [
    (("#all",), ["time", "text"]),
    (("text", "speaker", "time"), ["text", "time"]),  # mirrored: right-to-left interface
])
def test_the_column_follows_the_speakers(shown, without):
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.tree = tree = Tree(shown)  # type: ignore[assignment]
    viewer.segments = [{"text": "a", "speaker": " "}, {"text": "b"}]
    viewer._show_speaker_column()
    viewer._show_speaker_column()
    assert tree.options["displaycolumns"] == without and tree.changes == 1
    viewer.segments = [{"text": "a"}, {"text": "b", "speaker": "Ana"}]
    viewer._show_speaker_column()
    assert tree.options["displaycolumns"] == [without[0], "speaker", without[1]]

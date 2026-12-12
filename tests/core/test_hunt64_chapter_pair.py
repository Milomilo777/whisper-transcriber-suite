"""Chapter lookup must stay within a single run even with disjoint formats."""

from types import SimpleNamespace

import pytest

from app.dialogs.transcript_viewer import TranscriptViewer
from core import transcriber as tr


@pytest.mark.parametrize("chapters_first", [True, False])
def test_chapters_do_not_attach_to_another_recording(tmp_path, chapters_first):
    def export(with_chapters):
        source = tmp_path / ("talk.wav" if with_chapters else "talk.mp3")
        source.touch()
        text = "Project budget" if with_chapters else "Weather bulletin"
        cue = {"start": 0.0, "end": 8.0, "text": text}
        return tr._write_outputs(
            str(source.with_suffix("")), [cue], str(source),
            ["srt"] if with_chapters else ["json"],
            chapters=[{"title": text, "start": 0.0, "end": 8.0}] if with_chapters else [],
            template="{base}.{ext}",
        )

    first = export(chapters_first)
    second = export(not chapters_first)
    transcript, = second if chapters_first else first
    viewer = SimpleNamespace(json_path=transcript, _populate_chapters_list=lambda: None)
    viewer._chapters_path = lambda: TranscriptViewer._chapters_path(viewer)
    TranscriptViewer._load_chapters(viewer)
    assert viewer.chapters == []

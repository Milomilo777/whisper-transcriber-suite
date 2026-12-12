"""The viewer needs the chapter sidecar in the final JSON directory."""

from pathlib import Path
from types import SimpleNamespace

from app.dialogs.transcript_viewer import TranscriptViewer
from core import transcriber as tr


def test_format_folders_keep_chapters_with_the_json_export(tmp_path):
    source = tmp_path / "talk.wav"
    source.touch()
    written = tr._write_outputs(
        str(source.with_suffix("")), [{"start": 0.0, "end": 2.0, "text": "First remarks"}],
        str(source), ["json"], template="{base}/{ext}/transcript.{ext}",
        chapters=[{"start": 0.0, "end": 2.0, "title": "Opening"}],
    )

    transcript = tmp_path / "talk" / "json" / "transcript.json"
    assert transcript.is_file()
    viewer = SimpleNamespace(json_path=str(transcript))
    sidecar = Path(TranscriptViewer._chapters_path(viewer))
    assert {Path(path) for path in written} == {transcript, sidecar}
    assert sidecar.is_file()
    assert not (tmp_path / "talk" / "chapters.json").exists()

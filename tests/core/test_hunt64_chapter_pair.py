"""Chapter lookup must stay within a single run even with disjoint formats."""

import json
from pathlib import Path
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
    assert not list(tmp_path.glob("*.claim"))


@pytest.mark.parametrize("formats", [["srt"], ["srt", "json"], ["json", "srt"]])
def test_restored_json_does_not_acquire_new_chapters(tmp_path, monkeypatch, formats):
    restored = tmp_path / "talk.json"
    writer = tr.get_writer

    def render(*args):
        restored.write_text("older transcript", encoding="utf-8")
        return "new subtitles"

    monkeypatch.setattr(tr, "get_writer", lambda fmt: render if fmt == "srt" else writer(fmt))
    written = tr._write_outputs(
        str(tmp_path / "talk"), [], "talk.wav", formats,
        chapters=[{"title": "New", "start": 0.0}], template="{base}.{ext}",
    )
    assert restored.read_text(encoding="utf-8") == "older transcript"
    assert written == [str(tmp_path / "talk.srt")]
    assert "json" not in written.by_format
    assert not (tmp_path / "talk.chapters.json").exists()


@pytest.mark.parametrize("formats", [["json"], ["json", "srt"]])
def test_json_restored_while_chapters_are_staged(tmp_path, monkeypatch, formats):
    from core import convert
    from core.task import TranscriptionTask

    stage = convert._stage_output_chunks
    transcript = tmp_path / "talk.json"
    profile = tmp_path / "profile"
    monkeypatch.setattr(tr._checkpoint, "user_data_dir", lambda: profile)

    def restore(path, chunks):
        part = stage(path, chunks)
        if Path(path) == tmp_path / "talk.chapters.json":
            other = tmp_path / "old.json"
            other.write_text("restored transcript", encoding="utf-8")
            other.replace(transcript)
        return part

    monkeypatch.setattr(convert, "_stage_output_chunks", restore)
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    segments = [{"start": 0.0, "end": 1.0, "text": "New speech"}]
    written = tr._write_task_outputs(
        task, str(tmp_path / "talk"), segments, task.file_path, formats,
        chapters=[{"title": "New", "start": 0.0}], template="{base}.{ext}",
    )
    assert transcript.read_text(encoding="utf-8") == "restored transcript"
    assert not (tmp_path / "talk.chapters.json").exists()
    assert str(transcript) not in task.output_paths
    recovered = Path(written.by_format["json"])
    assert recovered.parent.parent == profile / "transcript-recovery"
    assert json.loads(recovered.read_text(encoding="utf-8"))[0]["text"] == "New speech"
    assert recovered.with_suffix(".chapters.json").is_file()
    expected = {transcript, profile}
    if "srt" in formats:
        assert written.by_format["srt"] == str(tmp_path / "talk.srt")
        expected.add(tmp_path / "talk.srt")
    assert set(tmp_path.iterdir()) == expected

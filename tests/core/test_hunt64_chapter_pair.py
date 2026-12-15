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


@pytest.mark.parametrize("fmt", ["json", "srt"])
@pytest.mark.parametrize("during_install", [True, False])
def test_replaced_indexed_result_is_recovered_without_chapters(
    tmp_path, monkeypatch, fmt, during_install,
):
    from core import convert
    from core.task import TranscriptionTask

    target = tmp_path / f"talk.{fmt}"
    monkeypatch.setattr(tr._checkpoint, "user_data_dir", lambda: tmp_path / "profile")
    install = convert._install_new_output
    writer = tr.get_writer

    def restore():
        old = tmp_path / "old"
        old.write_text("Older speech", encoding="utf-8")
        old.replace(target)

    def publish(src, dst, **kwargs):
        moved = install(src, dst, **kwargs)
        if during_install and Path(dst) == target:
            restore()
        return moved

    def render_text(*args):
        if not during_install:
            restore()
        return writer("txt")(*args)

    monkeypatch.setattr(convert, "_install_new_output", publish)
    monkeypatch.setattr(tr, "get_writer", lambda name: render_text if name == "txt" else writer(name))
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    written = tr._write_task_outputs(
        task, str(tmp_path / "talk"), [{"start": 0., "end": 1., "text": "New speech"}],
        task.file_path, [fmt, "txt"], chapters=[], template="{base}.{ext}",
    )
    assert target.read_text(encoding="utf-8") == "Older speech"
    assert str(target) not in task.output_paths
    assert "New speech" in Path(written.by_format[fmt]).read_text(encoding="utf-8")
    assert written.by_format["txt"] == str(tmp_path / "talk.txt")


@pytest.mark.parametrize("when", ["before-json", "after-json", "without-chapters", "after-chapters"])
def test_restored_chapters_cannot_follow_a_new_transcript_into_history(tmp_path, monkeypatch, when):
    from app.dialogs import share_page
    from core import convert
    from core.task import TranscriptionTask

    profile = tmp_path / "profile"
    monkeypatch.setattr(tr._checkpoint, "user_data_dir", lambda: profile)
    transcript = tmp_path / "talk.json"
    sidecar = tmp_path / "talk.chapters.json"
    foreign = b'[{"title":"Other recording","start":0}]'
    install = convert._install_new_output
    get_writer = tr.get_writer

    def render_json(*args):
        if when == "before-json" and not sidecar.exists():
            sidecar.write_bytes(foreign)
        return get_writer("json")(*args)

    def publish(src, dst, **kwargs):
        moved = install(src, dst, **kwargs)
        if Path(dst) == transcript and when in ("after-json", "without-chapters"):
            sidecar.write_bytes(foreign)
        if Path(dst) == sidecar and when == "after-chapters":
            sidecar.write_bytes(foreign)  # Same file ID, new contents.
        return moved

    monkeypatch.setattr(tr, "get_writer", lambda name: render_json if name == "json" else get_writer(name))
    monkeypatch.setattr(convert, "_install_new_output", publish)
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    chapters = [] if when == "without-chapters" else [{"title": "This recording", "start": 0.0}]
    written = tr._write_task_outputs(
        task, str(tmp_path / "talk"), [{"start": 0., "end": 1., "text": "New speech"}],
        task.file_path, ["json", "srt"], chapters=chapters, template="{base}.{ext}",
    )
    assert sidecar.read_bytes() == foreign
    assert str(transcript) not in task.output_paths and str(sidecar) not in task.output_paths
    assert written.by_format["srt"] == str(tmp_path / "talk.srt")
    recovered = written.by_format["json"]
    assert Path(recovered).parent.parent == profile / "transcript-recovery"
    assert share_page.load_transcript(recovered)[0]["text"] == "New speech"
    assert share_page.load_chapters(recovered) == chapters
    assert not list(tmp_path.rglob("*.claim"))


def test_recheck_chapter_name_after_reading_the_old_file(tmp_path, monkeypatch):
    import hashlib
    from contextlib import contextmanager
    from core import convert

    target = tmp_path / "talk.chapters.json"
    expected = b"original"
    target.write_bytes(expected)
    owned = target.stat()
    restored = tmp_path / "restored.json"
    restored.write_bytes(b"restored")
    open_fd = convert.os.fdopen

    @contextmanager
    def replace_on_close(*args, **kwargs):
        with open_fd(*args, **kwargs) as stream:
            yield stream
        restored.replace(target)

    monkeypatch.setattr(convert.os, "fdopen", replace_on_close)
    assert not convert._copied_output_matches(str(target), owned, hashlib.sha256(expected).digest())
    assert target.read_bytes() == b"restored"


def test_late_json_restore_keeps_a_chapter_only_export_out_of_history(tmp_path, monkeypatch):
    from core import convert

    sidecar = tmp_path / "talk.chapters.json"
    transcript = tmp_path / "talk.json"
    install = convert._install_new_output

    def publish(src, dst, **kwargs):
        moved = install(src, dst, **kwargs)
        if Path(dst) == sidecar:
            transcript.write_bytes(b"other recording")
        return moved

    monkeypatch.setattr(convert, "_install_new_output", publish)
    written = tr._write_outputs(
        str(tmp_path / "talk"), [{"text": "New speech", "start": 0., "end": 1.}],
        "talk.wav", ["srt"], chapters=[{"title": "New"}], template="{base}.{ext}",
    )
    assert written == [str(tmp_path / "talk.srt")]
    assert transcript.read_bytes() == b"other recording"

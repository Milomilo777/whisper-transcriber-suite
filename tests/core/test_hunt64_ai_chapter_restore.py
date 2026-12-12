"""Restore a different chapter file while the preceding format renders."""
import errno
from pathlib import Path

import pytest

from core import convert
from tests.core.test_chapters_sidecar_template import transcriber  # noqa: F401


@pytest.mark.parametrize("disk_full", [False, True])
def test_restored_chapter_file_survives_publication_and_cleanup(
    transcriber, monkeypatch, tmp_path, disk_full,
):
    sidecar = tmp_path / "talk.chapters.json"
    restored = tmp_path / "sync.json"
    edited = b'[{"title":"Manually corrected title","start":0}]'
    restored.write_bytes(edited)
    render = transcriber.get_writer("srt")
    stage = convert._stage_output_chunks

    def restore_then_render(*args, **kwargs):
        if restored.exists():
            restored.replace(sidecar)
        return render(*args, **kwargs)

    def stage_output(target, payload):
        if disk_full and str(target).endswith(".chapters.json"):
            raise OSError(errno.ENOSPC, "No room for chapter file")
        return stage(target, payload)

    monkeypatch.setattr(transcriber, "get_writer", lambda fmt: restore_then_render)
    monkeypatch.setattr(convert, "_stage_output_chunks", stage_output)
    written = transcriber._write_outputs(
        str(tmp_path / "talk"), [{"text": "Next run.", "start": 0.0, "end": 2.0}],
        str(tmp_path / "talk.wav"), ["srt"], template="{base}.{ext}",
        chapters=[{"title": "Generated title", "start": 0.0, "end": 2.0}],
    )
    assert not restored.exists() and any(Path(path).is_file() for path in written)
    assert sidecar.is_file() and sidecar.read_bytes() == edited


@pytest.mark.parametrize("replace", [True, False])
def test_changed_transcript_reservation_survives(transcriber, monkeypatch, tmp_path, replace):
    target = tmp_path / "talk.json"
    original_writer = transcriber.get_writer

    def render_json(*args):
        if replace:
            restored = tmp_path / "empty.json"
            restored.touch()
            restored.replace(target)
        else:
            target.write_bytes(b"restored")
        return "new"

    monkeypatch.setattr(transcriber, "get_writer",
                        lambda fmt: render_json if fmt == "json" else original_writer(fmt))
    written = transcriber._write_outputs(
        str(tmp_path / "talk"), [{"text": "Hi", "start": 0., "end": 1.}],
        "talk.wav", ["json", "srt"], template="{base}.{ext}", chapters=[{"title": "New"}],
    )
    assert target.read_bytes() == (b"" if replace else b"restored")
    assert written == [str(tmp_path / "talk.srt")]
    assert not (tmp_path / "talk.chapters.json").exists()
    assert transcriber._is_output_destination_error(written.failure)


def test_sidecar_uses_the_claimed_date_after_midnight(transcriber, monkeypatch, tmp_path):
    day = "2026-12-12"
    render = transcriber._render_filename_template

    def write(*args):
        nonlocal day
        day = "2026-12-13"
        return "[]"

    monkeypatch.setattr(transcriber, "_render_filename_template",
                        lambda *a, **kw: render(*a, **{**kw, "date": day}))
    monkeypatch.setattr(transcriber, "get_writer", lambda fmt: write)
    written = transcriber._write_outputs(
        str(tmp_path / "talk"), [], "talk.wav", ["json"], template="{base}.{date}.{ext}",
        chapters=[{"title": "Intro"}],
    )
    assert [Path(p).name for p in written] == ["talk.2026-12-12.json", "talk.2026-12-12.chapters.json"]

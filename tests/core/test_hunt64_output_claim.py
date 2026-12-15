"""A sync client restores a corrected subtitle while the export is rendering."""

import pytest

from core import transcriber as tr


@pytest.mark.parametrize("writer_fails", [False, True])
def test_restore_during_export_keeps_corrected_subtitles(tmp_path, monkeypatch, writer_fails):
    target = tmp_path / "talk.srt"
    restored = tmp_path / "restored.srt"
    corrected = b"1\n00:00:00,000 --> 00:00:01,000\nHand correction\n"
    restored.write_bytes(corrected)
    get_writer = tr.get_writer

    def render(segments, audio):
        if restored.exists():
            restored.replace(target)
        if writer_fails:
            raise ValueError("subtitle rendering failed")
        return get_writer("srt")(segments, audio)

    monkeypatch.setattr(tr, "get_writer", lambda fmt: render if fmt == "srt" else get_writer(fmt))
    written = tr._write_outputs(
        str(tmp_path / "talk"), [{"start": 0.0, "end": 1.0, "text": "Fresh decode"}],
        str(tmp_path / "talk.wav"), ["srt", "txt"], template="{base}.{ext}",
    )

    assert not restored.exists()
    assert target.is_file() and target.read_bytes() == corrected
    assert str(target) not in written
    assert (tmp_path / "talk.txt").read_text(encoding="utf-8").strip() == "Fresh decode"
    assert not list(tmp_path.glob("*.claim"))


def test_chapter_publication_preserves_a_late_restore(tmp_path, monkeypatch):
    target = tmp_path / "talk.chapters.json"
    original = tr._write_chapter_sidecar

    def restore(path, chapters, **kwargs):
        target.write_bytes(b"corrected chapters")
        return original(path, chapters, **kwargs)

    monkeypatch.setattr(tr, "_write_chapter_sidecar", restore)
    written = tr._write_outputs(
        str(tmp_path / "talk"), [], "talk.wav", ["srt"],
        chapters=[{"start": 0., "title": "One"}], template="{base}.{ext}",
    )
    assert target.read_bytes() == b"corrected chapters"
    assert str(target) not in written
    assert not list(tmp_path.glob("*.claim"))

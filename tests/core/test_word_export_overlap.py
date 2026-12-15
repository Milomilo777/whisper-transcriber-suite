"""Overlapping renders must not replace another window's completed work."""
from pathlib import Path

import pytest

from core import transcriber


@pytest.fixture
def word_export(tmp_path):
    source = tmp_path / "audio.wav"
    source.write_bytes(b"audio")

    def export(text):
        return Path(transcriber._write_outputs(
            str(source.with_suffix("")), [{"start": 0, "end": 1, "text": text}],
            str(source), ["smtv_docx"], lang="en",
        )[0])

    return source, export


@pytest.mark.parametrize("existing", [False, True])
def test_parallel_word_exports_keep_both_transcripts(tmp_path, monkeypatch, existing, word_export):
    from docx import Document
    from core.writers import smtv_docx_writer as writer

    source, export = word_export
    prior = export("Earlier run") if existing else None
    original = writer.write_bytes
    other = []

    def interleave(*args, **kwargs):
        monkeypatch.setattr(writer, "write_bytes", original)
        other.append(export("Second window"))
        return original(*args, **kwargs)

    monkeypatch.setattr(writer, "write_bytes", interleave)
    first = export("First window")
    if prior:
        assert first == prior
    assert first != other[0]
    for path, expected in [(first, "First window"), (other[0], "Second window")]:
        assert expected in Document(str(path)).tables[0].rows[2].cells[2].text
    assert set(tmp_path.iterdir()) == {source, first, other[0]}


def test_word_edit_during_verification_survives(monkeypatch, word_export):
    from core.writers import smtv_docx_writer as writer

    _, export = word_export
    first = export("Original")
    verify = writer.same_source
    edit = b"translator revision".ljust(first.stat().st_size, b" ")

    def change(*args):
        ok = verify(*args)
        assert ok
        first.write_bytes(edit)
        return ok

    monkeypatch.setattr(writer, "same_source", change)
    second = export("Revised")
    assert first.read_bytes() == edit
    assert second != first and second.is_file()


def test_failed_word_render_releases_claim(tmp_path, monkeypatch):
    from core.writers import smtv_docx_writer as writer

    def fail(*args, **kwargs):
        assert list(tmp_path.glob("*.claim"))
        raise RuntimeError("render failed")

    monkeypatch.setattr(writer, "write_bytes", fail)
    with pytest.raises(RuntimeError, match="render failed"):
        transcriber._write_outputs(
            str(tmp_path / "audio"), [], "audio.wav", ["smtv_docx"], lang="en",
        )
    assert not list(tmp_path.iterdir())

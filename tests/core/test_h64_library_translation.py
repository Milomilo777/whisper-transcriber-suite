"""The canonical team filename may already belong to a different source."""
from pathlib import Path

from docx import Document

from core.task import TranscriptionTask


def test_distinct_recording_keeps_completed_translation(tmp_path, monkeypatch):
    from core import transcriber

    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.{ext}"})

    def export(name, text):
        media = tmp_path / name
        media.write_bytes(name.encode("ascii"))
        task = TranscriptionTask(str(media))
        outputs = transcriber._write_task_outputs(
            task, transcriber._task_output_base(task),
            [{"start": 0, "end": 2, "text": text}], str(media),
            ["smtv_docx"], lang="fr",
        )
        return Path(next(path for path in outputs if path.endswith(".docx")))

    first = export("interview.wav", "First recording")
    assert export("interview.wav", "First recording revised") == first
    assert "revised" in Document(str(first)).tables[0].rows[2].cells[2].text
    edited = Document(str(first))
    translation = "We approved the budget yesterday."
    edited.tables[0].rows[2].cells[3].text = translation
    edited.save(str(first))
    assert Document(str(first)).tables[0].rows[2].cells[3].text == translation

    # The source identifier alone cannot distinguish translator edits.
    edited_retry = export("interview.wav", "New decode")
    assert edited_retry != first
    assert Document(str(first)).tables[0].rows[2].cells[3].text == translation

    second = export("interview.mp4", "Second recording")
    assert second != first
    assert "Second recording" in Document(str(second)).tables[0].rows[2].cells[2].text
    assert Document(str(first)).tables[0].rows[2].cells[3].text == translation

    # An older template carries no proof of which recording produced it.
    legacy = Document(str(first))
    legacy.core_properties.identifier = ""
    legacy.save(str(first))
    assert export("interview.wav", "Another attempt") != first
    assert Document(str(first)).tables[0].rows[2].cells[3].text == translation


def test_changed_recording_at_the_same_name_keeps_the_previous_document(tmp_path):
    from core import transcriber

    source = tmp_path / "talk.wav"

    def export(text):
        source.write_bytes(text.encode())
        outputs = transcriber._write_outputs(
            str(source.with_suffix("")), [{"start": 0, "end": 1, "text": text}],
            str(source), ["smtv_docx"], lang="en",
        )
        return Path(outputs[0])

    first = export("Monday")
    before = first.read_bytes()
    second = export("Friday")
    assert second != first and first.read_bytes() == before


def test_displaced_word_file_is_not_a_successful_output(tmp_path, monkeypatch):
    from core import transcriber

    source = tmp_path / "talk.wav"
    source.write_bytes(b"audio")
    doc = tmp_path / "team.docx"
    monkeypatch.setattr(transcriber, "_smtv_output_path", lambda *a: str(doc))

    def replace(*args):
        doc.write_bytes(b"another document")
        return "saved text"

    monkeypatch.setattr(transcriber, "get_writer", lambda fmt: replace)
    result = transcriber._write_outputs(
        str(source.with_suffix("")), [{"start": 0, "end": 1, "text": "one"}],
        str(source), ["smtv_docx", "txt"], lang="en",
    )
    assert doc.read_bytes() == b"another document"
    assert str(doc) not in result and result.errors[0][0] == "smtv_docx"

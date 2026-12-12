"""Exercise the real team template and the finish webhook's local reader."""
from pathlib import Path

from docx import Document

from core import finish_hooks
from core.task import TranscriptionTask


def test_webhook_text_includes_transcription_from_team_table(tmp_path, monkeypatch):
    from core import transcriber

    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.{ext}"})
    source = tmp_path / "meeting.wav"
    source.write_bytes(b"local recording")
    task = TranscriptionTask(str(source))
    speech = "We voted to reopen the library."
    outputs = transcriber._write_task_outputs(
        task, transcriber._task_output_base(task),
        [{"start": 1, "end": 2, "text": speech}, {"start": 3, "end": 4, "text": "Agreed."}], str(source),
        ["smtv_docx"], lang="en", chapters=[],
    )
    path = Path(next(p for p in outputs if p.endswith(".docx")))
    assert speech in Document(str(path)).tables[0].rows[2].cells[2].text
    edited = Document(str(path))
    edited.tables[0].rows[2].cells[3].text = "Translator notes"
    edited.save(str(path))
    job = finish_hooks.FinishedJob(
        job_id="h2", title="meeting", source=str(source), status="finished",
        output_paths=outputs,
    )
    sent = []

    def capture(url, job, *, include_text, segments, **kwargs):
        sent.append(finish_hooks.webhook_payload(job, include_text=include_text, segments=segments))

    monkeypatch.setattr(finish_hooks, "send_webhook", capture)
    finish_hooks.deliver({
        "finish_webhook_url": "https://example.invalid/",
        "finish_webhook_include_text": True,
    }, job)
    assert speech in sent[0]["transcript"]
    assert sent[0]["transcript"] == speech + "\nAgreed."
    assert finish_hooks.load_segments(outputs) == [
        {"start": 1.0, "text": speech}, {"start": 3.0, "text": "Agreed."},
    ]

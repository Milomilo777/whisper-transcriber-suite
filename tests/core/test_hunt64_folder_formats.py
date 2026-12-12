"""Check the documented project formats through dispatch and file publication."""

from pathlib import Path

from app.services.transcription_service import output_formats_for, transcribe_command
from core import config, transcriber as tr
from core.task import TranscriptionTask


def test_folder_formats_override_desktop_defaults(tmp_path, monkeypatch):
    source = tmp_path / "lecture.wav"
    source.touch()
    (tmp_path / config.PROJECT_FILE_NAME).write_text(
        '{"output_formats": ["srt", "txt"]}', encoding="utf-8",
    )
    monkeypatch.setattr(tr, "config", {"output_formats": ["json"]})
    monkeypatch.setattr(tr, "load_config", lambda: {})
    queued = TranscriptionTask(str(source))
    queued.output_formats = output_formats_for(queued, tr.config["output_formats"])
    command = transcribe_command(queued)
    worker = TranscriptionTask(command["file_path"])
    worker.output_formats = command["output_formats"]

    with tr._runtime_overrides_scope(worker):
        assert tr.config["output_formats"] == ["srt", "txt"]
        written = tr._write_task_outputs(
            worker, tr._task_output_base(worker),
            [{"start": 0.0, "end": 2.0, "text": "First lecture"}],
            worker.file_path, worker.output_formats,
        )

    assert {Path(path).suffix for path in written} == {".srt", ".txt"}

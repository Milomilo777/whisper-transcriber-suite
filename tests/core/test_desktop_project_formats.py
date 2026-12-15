"""A project can choose its own output formats for an ordinary desktop job."""

from pathlib import Path

from app.services.transcription_service import output_formats_for
from core import config
from core.task import TranscriptionTask
from tests.core.test_pending_input_options import picker as picker


def test_project_formats_win_over_desktop_selection(tmp_path, monkeypatch):
    from core import transcriber

    audio = tmp_path / "talk.wav"
    audio.touch()
    (tmp_path / config.PROJECT_FILE_NAME).write_text(
        '{"output_formats": ["txt"]}', encoding="utf-8",
    )
    settings = dict(config.DEFAULT_CONFIG, output_formats=["srt"])
    monkeypatch.setattr(transcriber, "config", settings.copy())
    monkeypatch.setattr(transcriber, "load_config", settings.copy)
    task = TranscriptionTask(str(audio))
    task.output_formats = output_formats_for(task, settings["output_formats"])

    with transcriber._runtime_overrides_scope(task):
        assert transcriber.config["output_formats"] == ["txt"]
        written = transcriber._write_task_outputs(
            task, str(audio.with_suffix("")),
            [{"start": 0.0, "end": 1.0, "text": "Welcome."}],
            str(audio), task.output_formats, lang="en",
        )

    assert [Path(p).suffix for p in written] == [".txt"]
    assert transcriber.config["output_formats"] == ["srt"]


def test_batch_checks_formats_per_project(picker, tmp_path):
    app, _, drain = picker
    paths = []
    for fmt in ("txt", "vtt"):
        folder = tmp_path / fmt
        folder.mkdir()
        audio = folder / "talk.wav"
        audio.touch()
        (folder / config.PROJECT_FILE_NAME).write_text(
            '{"output_formats": ["' + fmt + '"]}', encoding="utf-8",
        )
        paths.append(str(audio))
    app._bulk_enqueue(paths)
    drain()
    assert [t.output_formats for t in app.queue] == [["txt"], ["vtt"]]

"""Check the documented project formats through dispatch and file publication."""

from pathlib import Path
from types import SimpleNamespace

from app.app import App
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


def test_batch_checks_the_formats_of_each_folder(tmp_path, monkeypatch):
    tasks = []
    for name, formats in (("first", '["txt"]'), ("second", '["srt", "json"]')):
        folder = tmp_path / name
        folder.mkdir()
        (folder / config.PROJECT_FILE_NAME).write_text(
            '{"output_formats":' + formats + '}', encoding="utf-8",
        )
        source = folder / "lecture.wav"
        source.touch()
        task = TranscriptionTask(str(source))
        task.output_formats = ["vtt"]
        tasks.append(task)
    app = SimpleNamespace(
        app_config={"auto_chapters_enabled": False},
        queue=[],
        _run_input_check=lambda work, done: done(work()),
    )
    monkeypatch.setattr("app.app.task_settings.output_template_for_preflight",
                        lambda cfg: "{base}/{ext}/text.{ext}")
    checked = []
    monkeypatch.setattr("app.app.check_output_folders_writable",
                        lambda folders: checked.extend(folders) or (True, "", ""))
    App._check_task_destinations(app, tasks, lambda: None)
    assert [transcribe_command(t)["output_formats"] for t in tasks] == [["txt"], ["srt", "json"]]
    assert set(map(Path, checked)) == {
        tmp_path / "first/lecture/txt", tmp_path / "second/lecture/srt", tmp_path / "second/lecture/json",
    }


def test_folder_choices_preserve_burn_and_explicit_comparison_formats(tmp_path):
    source = tmp_path / "talk.wav"
    source.touch()
    (tmp_path / config.PROJECT_FILE_NAME).write_text(
        '{"output_formats":["txt","txt",null,["bad"]]}', encoding="utf-8",
    )
    burn = TranscriptionTask(str(source))
    burn.source_download = SimpleNamespace(make_subbed_video=True)
    assert output_formats_for(burn, ["json"]) == ["txt", "srt"]
    comparison = TranscriptionTask(str(source))
    comparison.comparison_source = "prior.json"
    comparison.output_formats = ["vtt", "json"]
    assert output_formats_for(comparison, ["txt"]) == ["vtt", "json"]


def test_resume_dispatch_checks_folder_before_output_snapshot(tmp_path, monkeypatch):
    from tests.app.test_control_send_order import _lines, _service_with_fake_stdin

    service, worker, stream, task = _service_with_fake_stdin()
    source = tmp_path / "talk.wav"
    source.touch()
    (tmp_path / config.PROJECT_FILE_NAME).write_text('{"output_formats":["txt"]}', encoding="utf-8")
    task.file_path = str(source)
    task.resume = True
    task.output_formats = ["json"]
    snapshots = []
    monkeypatch.setattr(service, "_snapshot_previous_outputs", lambda t: snapshots.append(t.output_formats))
    service._dispatch_command_async(worker, task, transcribe_command(task))
    assert _lines(stream, 1)[0]["output_formats"] == ["txt"]
    assert snapshots == [["txt"]] and task.output_formats == ["txt"]

"""Queue actions must use only the selected attempt's reported outputs."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app import app as ui
from app.services.integrations_service import IntegrationsService
from core import transcriber as tr
from core.task import TranscriptionTask


def _rerun(tmp_path, monkeypatch, fmt):
    source = tmp_path / "talk.mp4"
    source.touch()
    monkeypatch.setitem(tr.config, "output_filename_template", "{base}.{ext}")
    for text, formats in [("earlier take", ["srt", "json"]), ("current take", [fmt])]:
        task = TranscriptionTask(str(source))
        task.output_formats = formats
        tr._write_task_outputs(
            task, tr._task_output_base(task), [{"start": 0., "end": 1., "text": text}],
            task.file_path, formats,
        )
        task.status = "finished"
    assert task.output_paths == [str(tmp_path / f"talk (1).{fmt}")]
    return task


def test_queue_export_cannot_convert_an_earlier_runs_subtitles(tmp_path, monkeypatch):
    task = _rerun(tmp_path, monkeypatch, "json")
    warning = Mock()
    monkeypatch.setattr(ui.messagebox, "showwarning", warning)
    app = SimpleNamespace(log=Mock(), status_var=Mock())
    IntegrationsService(app).export_task_to_otr(task)

    exported = [p.read_text(encoding="utf-8") for p in tmp_path.glob("*.otr")]
    assert not any("earlier take" in text for text in exported), exported
    warning.assert_called_once()


def test_queue_view_cannot_open_an_earlier_runs_json(tmp_path, monkeypatch):
    task = _rerun(tmp_path, monkeypatch, "srt")
    menu, viewer = Mock(), Mock()
    monkeypatch.setattr(ui.tk, "Menu", lambda *a, **kw: menu)
    monkeypatch.setattr(ui, "_open_transcript_viewer", viewer)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: False)
    app = SimpleNamespace(_task_has_checkpoint=lambda _: False, _task_json_output=ui.App._task_json_output)
    app.open_transcript_viewer_for = ui.App.open_transcript_viewer_for.__get__(app)
    ui.App._post_task_menu(app, task, 0, 0, False)
    view, = [call.kwargs["command"] for call in menu.add_command.call_args_list
             if call.kwargs["label"] == ui._("View transcript")]
    view()

    viewer.assert_not_called()


def test_missing_reported_json_still_offers_the_picker_but_legacy_lookup_works(tmp_path, monkeypatch):
    task = _rerun(tmp_path, monkeypatch, "json")
    Path(task.output_paths[0]).rename(tmp_path / "moved.json")
    viewer = Mock()
    monkeypatch.setattr(ui, "_open_transcript_viewer", viewer)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    app = SimpleNamespace()
    ui.App.open_transcript_viewer_for(app, task.file_path, task.output_paths[0])
    viewer.assert_called_once_with(app, None)
    viewer.reset_mock()
    ui.App.open_transcript_viewer_for(app, task.file_path)
    assert viewer.call_args.args[1] == str(tmp_path / "talk.json")

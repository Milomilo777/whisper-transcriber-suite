"""A drop's choices belong to that drop, even while its scan is pending."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as desktop
from app.dialogs import add_folder as dialog


@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize("direct", [False, True])
def test_folder_retains_submission_choices_through_delays(tmp_path, monkeypatch, review, direct):
    path = tmp_path / ("錄音" if review else "") / "می‌خوانم.wav"
    path.parent.mkdir(exist_ok=True)
    path.touch()
    (path.parent / "other.wav").touch()
    calls, tasks = [], []
    app = SimpleNamespace(
        app_config={"output_formats": ["txt"]}, _closing=False, log=Mock(),
        _selected_transcribe_language=lambda: "en",
        _translate_unsupported_reason=lambda: "",
        _run_input_check=lambda work, done: calls.append((work, done)),
        _prepare_batch=lambda prepared, *args: tasks.extend(prepared),
    )
    app._apply_task_options = desktop.App._apply_task_options.__get__(app)
    app._bulk_enqueue = desktop.App._bulk_enqueue.__get__(app)
    window = Mock(app=app)
    window.include.get.return_value = window.skip.get.return_value = True
    window.show_result.side_effect = lambda result: setattr(window, "result", result)
    submit = dialog.FolderDialog.submit
    monkeypatch.setattr(dialog, "FolderDialog", Mock(return_value=window))
    monkeypatch.setattr(dialog, "output_template_for_preflight", lambda config: "{base}.{ext}")

    def finish_one():
        work, done = calls.pop(0)
        done(work())

    if direct:
        dialog.add_folder(app, [str(tmp_path)], dropped=True)
    else:
        desktop.App.open_paths(app, [str(tmp_path)])
    app._selected_transcribe_language = lambda: "fa"
    app.transcribe_start_time_var = SimpleNamespace(get=lambda: "00:00:01")
    app.transcribe_end_time_var = SimpleNamespace(get=lambda: "00:00:02")
    app.app_config["output_formats"][:] = ["pdf"]
    app.app_config["translate_to_english"] = True
    if not direct:
        finish_one()
    finish_one()
    if review:
        submit(window)
    finish_one()
    assert len(tasks) == 2
    task, = [t for t in tasks if t.file_path == str(path)]
    assert (task.language, task.clip_start, task.clip_end) == ("en", None, None)
    assert task.output_formats == ["txt"]
    assert task.whisper_task == "transcribe"


@pytest.mark.parametrize("switch_model", [False, True])
def test_requested_clip_survives_new_controls_but_a_model_change_stops_it(tmp_path, monkeypatch, switch_model):
    path = tmp_path / "ภาษาไทย.wav"
    path.touch()
    (path.parent / "other.wav").touch()
    calls, tasks = [], []
    app = SimpleNamespace(
        app_config={"whisper_model": "base", "translate_to_english": True}, _closing=False, log=Mock(),
        _selected_transcribe_language=lambda: "th", _translate_unsupported_reason=lambda: "",
        transcribe_start_time_var=SimpleNamespace(get=lambda: "0:01"),
        transcribe_end_time_var=SimpleNamespace(get=lambda: "0:02"),
        _run_input_check=lambda work, done: calls.append((work, done)),
        _prepare_batch=lambda prepared, *args: tasks.extend(prepared),
    )
    app._bulk_enqueue = desktop.App._bulk_enqueue.__get__(app)
    monkeypatch.setattr(dialog, "output_template_for_preflight", lambda config: "{lang}.{ext}")
    scan = Mock(wraps=dialog.scan)
    monkeypatch.setattr(dialog, "scan", scan)
    desktop.App.open_paths(app, [str(tmp_path)])
    app._selected_transcribe_language = lambda: "vi"
    del app.transcribe_start_time_var, app.transcribe_end_time_var
    app.app_config["translate_to_english"] = False
    if switch_model:
        app.app_config["whisper_model"] = "tiny"
    while calls:
        work, done = calls.pop(0)
        done(work())
    checked = scan.call_args.kwargs["config"]
    assert checked["language"] == "th" and checked["translate_to_english"]
    if switch_model:
        assert not tasks
        app.log.assert_called()
    else:
        assert len(tasks) == 2
        task, = [t for t in tasks if t.file_path == str(path)]
        assert (task.language, task.clip_start, task.clip_end) == ("th", 1., 2.)
        assert task.whisper_task == "translate"
        assert task.checked_output_template == "{lang}.{ext}"

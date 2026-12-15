"""A partial caption conversion should report the missing format."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from core import convert
from tests.core.test_caption_only_shortcut import ROLLING_VTT, _app, _drain, _popen_factory, _svc, _task


@pytest.mark.parametrize("failed, exception", [
    ("txt", OSError("disk full")),
    ("smtv_docx", RuntimeError("template unavailable")),
])
def test_caption_job_reports_disk_failure_after_writing_srt(tmp_path, monkeypatch, failed, exception):
    raw = tmp_path / "video.en.vtt"
    raw.write_text(ROLLING_VTT, encoding="utf-8")
    calls = _popen_factory(monkeypatch, [f"Writing video subtitles to: {raw}"])
    app = _app(output_formats=["srt", failed])
    convert_file = convert.convert_file

    def failing_export(path, fmt, *args, **kwargs):
        if fmt == failed:
            raise exception
        return convert_file(path, fmt, *args, **kwargs)

    monkeypatch.setattr(convert, "convert_file", failing_export)
    _svc(app)._run_caption_only_task(_task(tmp_path))

    command, = calls
    assert Path(command[command.index("-o") + 1]).parent.parent == tmp_path
    assert raw.with_suffix(".srt").is_file()
    assert not raw.with_suffix("." + convert.output_extension_for(failed)).exists()
    terminal, = [event for event in _drain(app) if event[0] in {"error", "done_full"}]
    assert terminal[0] == "error"
    assert failed in str(terminal[2]).lower()
    assert terminal.output_paths == [str(raw.with_suffix(".srt"))]


@pytest.mark.parametrize("fail", [True, False])
def test_history_lists_all_completed_caption_exports(tmp_path, monkeypatch, fail):
    raw = tmp_path / "video.en.vtt"
    raw.write_text(ROLLING_VTT, encoding="utf-8")
    _popen_factory(monkeypatch, [f"Writing video subtitles to: {raw}"])
    app = _app(output_formats=["srt", "txt"])
    app.history = Mock()
    app.after = app.refresh_download_queue = app.subtitle_status_var = Mock()
    task = _task(tmp_path)
    task.status, task.history_id = "running", 1
    app.download_current = task
    service = _svc(app)
    monkeypatch.setattr(service, "process_queue", Mock())
    monkeypatch.setattr("app.services.download_service.desktop_alert.download_done", Mock())
    convert_file = convert.convert_file

    def export(path, fmt, *args, **kwargs):
        if fail and fmt == "txt":
            raise OSError("disk full")
        return convert_file(path, fmt, *args, **kwargs)

    monkeypatch.setattr(convert, "convert_file", export)
    service._run_caption_only_task(task)
    service.poll()
    saved = app.history.finish_download.call_args.kwargs
    assert saved["status"] == task.status == ("error" if fail else "finished")
    assert saved["output_paths"] == [str(raw.with_suffix(ext)) for ext in ([".srt"] if fail else [".srt", ".txt"])]
    if fail:
        assert "txt" in saved["error"]
        assert task.transcript_paths == saved["output_paths"]

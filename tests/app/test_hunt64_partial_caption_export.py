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

    # A device check that an earlier test left running can start its own program here.
    calls = [call for call in calls if "--sub-langs" in call]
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


@pytest.mark.parametrize("change", ["none", "edited", "source", "kind", "missing"])
def test_retry_partial_caption_exports(tmp_path, monkeypatch, change):
    import json

    incoming = tmp_path / "incoming"
    incoming.mkdir()
    raw = incoming / "گفت‌وگو 中文.en.vtt"
    raw.write_text(ROLLING_VTT, encoding="utf-8")
    _popen_factory(monkeypatch, [f"Writing video subtitles to: {raw}"])
    app = _app(output_formats=["txt", "express_scribe", "srt"])
    service = _svc(app)
    original = convert.convert_file

    def fail_srt(path, fmt, *args, **kwargs):
        if fmt == "srt":
            raise OSError("disk full")
        return original(path, fmt, *args, **kwargs)

    task = _task(tmp_path)
    monkeypatch.setattr(convert, "convert_file", fail_srt)
    service._run_caption_only_task(task)
    error, = [e for e in _drain(app) if e[0] == "error"]
    first, second = map(Path, error.output_paths)
    assert first != second
    if change == "edited":
        first.write_text("من می‌روم", encoding="utf-8")
    if change == "missing":
        first.unlink()
    before = {p: p.read_bytes() for p in tmp_path.glob("*.*") if p.is_file()}
    raw.write_text(ROLLING_VTT + ("追加\n" if change == "source" else ""), encoding="utf-8")
    retry = _task(tmp_path, caption_kind="manual" if change == "kind" else "auto")
    retry.subtitle_receipts = json.loads(json.dumps(task.subtitle_receipts))
    monkeypatch.setattr(convert, "convert_file", original)
    service._run_caption_only_task(retry)
    done, = [e for e in _drain(app) if e[0] == "done_full"]
    txt, srt, scribe = map(Path, done.output_paths)
    assert all(p.read_bytes() == data for p, data in before.items())
    assert srt.is_file() and txt != scribe
    assert (txt == first) == (change in {"none", "missing"})
    assert (scribe == second) == (change not in {"source", "kind"})


def test_retry_after_track_edit_refreshes_document_title(tmp_path, monkeypatch):
    incoming = tmp_path / "in"
    incoming.mkdir()
    raw = incoming / "video.en.vtt"
    _popen_factory(monkeypatch, [f"Writing video subtitles to: {raw}"])
    task = _task(tmp_path)
    service = _svc(_app(output_formats=["smtv_docx", "txt"]))
    raw.write_text(ROLLING_VTT, encoding="utf-8")
    service._run_caption_only_task(task)
    first, = tmp_path.glob("*.docx")
    (tmp_path / raw.name).write_text("edited", encoding="utf-8")
    raw.write_text(ROLLING_VTT, encoding="utf-8")
    service._run_caption_only_task(task)
    assert first.exists()
    assert len(list(tmp_path.glob("*.docx"))) == 2


def test_pause_between_caption_exports(tmp_path, monkeypatch):
    raw = tmp_path / "video.en.vtt"
    raw.write_text(ROLLING_VTT, encoding="utf-8")
    _popen_factory(monkeypatch, [f"Writing video subtitles to: {raw}"])
    task = _task(tmp_path)
    original = convert.convert_file

    def pause(*args, **kwargs):
        result = original(*args, **kwargs)
        task.paused = True
        return result

    monkeypatch.setattr(convert, "convert_file", pause)
    _svc(_app(output_formats=["txt", "srt"]))._run_caption_only_task(task)
    assert raw.with_suffix(".txt").exists()
    assert not raw.with_suffix(".srt").exists()


def test_caption_resume_waits_for_prior_writer(tmp_path, monkeypatch):
    from app.services import download_service as ds

    task = _task(tmp_path)
    service = _svc(_app(output_formats=["txt"]))
    monkeypatch.setattr(ds, "_STOP_WAIT", 0)
    monkeypatch.setattr(service, "_fetch_subtitles", Mock(return_value=([], False, 1)))
    with ds._media_lock(task), pytest.raises(ds.DownloadRefused):
        service._run_caption_only_task(task)
    service._fetch_subtitles.assert_not_called()

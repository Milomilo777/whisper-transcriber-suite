"""A partial caption conversion should report the missing format."""
from core import convert
from tests.core.test_caption_only_shortcut import ROLLING_VTT, _app, _drain, _popen_factory, _svc, _task


def test_caption_job_reports_disk_failure_after_writing_srt(tmp_path, monkeypatch):
    raw = tmp_path / "video.en.vtt"
    raw.write_text(ROLLING_VTT, encoding="utf-8")
    calls = _popen_factory(monkeypatch, [f"Writing video subtitles to: {raw}"])
    app = _app(output_formats=["srt", "txt"])
    convert_file = convert.convert_file

    def out_of_space(path, fmt, *args, **kwargs):
        if fmt == "txt":
            raise OSError("disk full")
        return convert_file(path, fmt, *args, **kwargs)

    monkeypatch.setattr(convert, "convert_file", out_of_space)
    _svc(app)._run_caption_only_task(_task(tmp_path))

    from pathlib import Path
    command, = calls
    assert Path(command[command.index("-o") + 1]).parent.parent == tmp_path
    assert raw.with_suffix(".srt").is_file()
    assert not raw.with_suffix(".txt").exists()
    terminal, = [event for event in _drain(app) if event[0] in {"error", "done_full"}]
    assert terminal[0] == "error"
    assert "txt" in str(terminal[2]).lower()

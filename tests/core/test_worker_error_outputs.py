"""The worker's ``error`` event carries the files already written, so the
parent can keep a finished transcript when a late step fails."""
from __future__ import annotations

import io
import json
import sys

import pytest

from core import worker


def _run(monkeypatch, capsys, fake_transcribe, source="/tmp/x.wav"):
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(worker, "transcribe", fake_transcribe)
    inputs = (
        json.dumps({"action": "transcribe", "file_path": str(source)}) + "\n"
        + json.dumps({"action": "shutdown"}) + "\n"
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(inputs))
    worker.main()
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_error_after_outputs_written_reports_them(monkeypatch, capsys):
    def fake(task, progress_cb, log_cb, language_cb=None):
        task.output_paths = ["/tmp/x.srt", "/tmp/x.json"]
        raise RuntimeError("late step failed")

    errs = [e for e in _run(monkeypatch, capsys, fake) if e["event"] == "error"]
    assert len(errs) == 1
    assert errs[0]["outputs"] == ["/tmp/x.srt", "/tmp/x.json"]
    assert "late step failed" in errs[0]["message"]


@pytest.mark.parametrize("change,code", [
    ("replaced", "publication_changed"),
    ("removed", "publication_unverified"),
    ("unknown", "publication_unverified"),
])
def test_publication_guard_reports_convertible_recovery(monkeypatch, capsys, tmp_path, change, code):
    from pathlib import Path
    from core import _checkpoint, convert, failure_clue, transcriber as tr

    folder = tmp_path / "Field"
    folder.mkdir()
    media = folder / "private recording.wav"
    media.write_bytes(b"original")
    segments = [{"start": 601., "end": 602., "text": "سلام", "speaker": "A",
                 "words": [{"word": "سلام", "start": 601., "end": 602.}]}]
    chapters = [{"start": 601., "title": "Intro"}]

    def fake(task, progress_cb, log_cb, language_cb=None):
        task.file_path = str(media)
        tr._note_run_identity(task)
        if change == "unknown":
            task.publication_stamp = ()
        else:  # only the folder decides: another one here, or none
            folder.rename(tmp_path / "first")
            if change == "replaced":
                folder.mkdir()
                media.write_bytes(b"original")
        tr._guard_publication(task, segments, "fa", chapters)

    events = _run(monkeypatch, capsys, fake)
    error, = [e for e in events if e["event"] == "error"]
    assert "outputs" not in error and not any(e["event"] == "done" for e in events)
    saved, = (_checkpoint.user_data_dir() / "transcript-recovery").glob("output-*.json")
    assert str(saved) in error["message"]
    payload = json.loads(saved.read_text(encoding="utf-8"))
    assert payload["source_path"] == "" and payload["language"] == "fa"
    assert payload["segments"] == segments and payload["chapters"] == chapters
    subtitle = Path(convert.convert_file(str(saved), "srt")).read_text(encoding="utf-8")
    assert "سلام" in subtitle and "00:10:01,000" in subtitle
    assert "Convert transcript" in error["message"]
    assert error["failure_site"] == "worker.output" and error["observed_code"] == code
    assert "private recording" not in str(failure_clue.sanitise_clue(error))
    assert "output-recovery" not in str(failure_clue.sanitise_clue(error))


@pytest.mark.parametrize("segments", [[], [{"start": 0., "end": 1., "text": "  "}]])
def test_empty_recovery_does_not_offer_conversion(tmp_path, segments):
    from core import transcriber as tr

    task = tr.TranscriptionTask(str(tmp_path / "gone.wav"))
    task.publication_stamp = ()
    with pytest.raises(tr._OutputRecoveryError) as error:
        tr._guard_publication(task, segments, "en")
    assert error.value.recovery_path in str(error.value)
    assert "Convert transcript" not in str(error.value)


def test_error_before_any_output_carries_no_outputs_field(monkeypatch, capsys):
    def fake(task, progress_cb, log_cb, language_cb=None):
        raise RuntimeError("model exploded")

    errs = [e for e in _run(monkeypatch, capsys, fake) if e["event"] == "error"]
    assert len(errs) == 1 and "outputs" not in errs[0]


@pytest.mark.parametrize("formats, names", [
    (["srt", "json"], ["kept.srt"]),
    (["srt", "json"], ["kept.srt", "kept.chapters.json"]),
    (["txt", "express_scribe"], ["kept.txt"]),
])
def test_failed_history_keeps_partial_output_paths(monkeypatch, tmp_path, formats, names):
    from types import SimpleNamespace
    from tests.core.test_worker_lifecycle_c251b import _Alive, _app, _svc

    app = _app()
    service = _svc(app)
    saved = []
    for name in names:
        path = tmp_path / name
        path.write_text("saved text", encoding="utf-8")
        saved.append(str(path))
    task = SimpleNamespace(
        status="running", file_path="audio.wav", output_formats=formats,
        output_paths=None, cancelled=False, recovery_note="", error_reason="",
    )
    worker_state = {"id": 1, "token": "tok1", "ready": True, "task": task,
                    "process": _Alive(), "device": "cpu", "last_event_at": 0}
    app.workers = [worker_state]
    paths = []
    monkeypatch.setattr(service, "finish_task", lambda worker, **kw: paths.append(task.output_paths))
    app.worker_events.put({
        "event": "error", "_pid": 4242, "_worker_id": 1, "_token": "tok1",
        "message": "An export failed", "outputs": saved,
    })
    service.poll()
    assert task.status == "error"
    assert paths == [saved]


def test_failed_export_recovery_is_reported_as_error_not_successful_output(monkeypatch, capsys, tmp_path):
    from pathlib import Path
    from core import _checkpoint, transcriber
    blocked = tmp_path / "exports"
    blocked.write_bytes(b"unrelated file blocks export directory")
    segments = [{"start": 30.0, "end": 32.0, "text": "completed clip"}]
    def fake(task, progress_cb, log_cb, language_cb=None):
        task.output_paths = transcriber._write_outputs(
            str(blocked / "clip"), segments, task.file_path, ["json"])
    events = _run(monkeypatch, capsys, fake)
    errors = [event for event in events if event["event"] == "error"]
    assert len(errors) == 1 and "outputs" not in errors[0]
    assert not any(event["event"] == "done" for event in events)
    saved, = (_checkpoint.user_data_dir() / "transcript-recovery").glob("output-*.json")
    assert str(saved) in errors[0]["message"]
    assert json.loads(Path(saved).read_text(encoding="utf-8"))["segments"] == segments
    assert blocked.read_bytes() == b"unrelated file blocks export directory"

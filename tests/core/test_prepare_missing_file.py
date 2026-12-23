"""A vanished source gets the existing file-not-found notice."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from core import failure_clue, transcriber as tr


def test_missing_source_is_file_not_found_before_probe(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("A missing source must be reported before launching ffprobe")

    monkeypatch.setattr(tr.subprocess, "run", forbidden)
    with pytest.raises(FileNotFoundError) as caught:
        tr.get_duration(str(tmp_path / "gone.wav"))
    clue = failure_clue.worker_clue(caught.value)
    assert clue["observed_code"] == "file_not_found"
    assert clue["failure_site"] == "worker.prepare"


@pytest.mark.parametrize("change,code", [
    ("missing", "file_not_found"),
    ("changed", "audio_input_changed"),
    ("appeared", "audio_input_unverified"),
])
def test_audio_guard_preserves_reason_and_guidance(tmp_path, monkeypatch, change, code):
    from core.paths import audio_input_guard
    from tests.core.test_worker_lifecycle_c251b import _Alive, _app, _svc

    source = tmp_path / "private recording.wav"
    if change != "appeared":
        source.write_bytes(b"original")
    check = audio_input_guard(str(source))
    if change == "missing":
        source.unlink()
    else:
        source.write_bytes(b"replacement")
    with pytest.raises(OSError) as caught:
        check()
    row = failure_clue.worker_clue(caught.value, SimpleNamespace(_failure_site="worker.language"))
    assert row["observed_code"] == code and "private" not in str(row)
    if change == "missing":
        assert int(row["os_error"]) > 0 and row["failure_site"] == "worker.decode"

    app = _app()
    service = _svc(app)
    task = SimpleNamespace(status="running", file_path=str(source), cancelled=False,
                           recovery_note="", error_reason="")
    app.workers = [{"id": 1, "token": "tok1", "ready": True, "task": task,
                    "process": _Alive(), "device": "cpu", "last_event_at": 0}]
    monkeypatch.setattr(service, "finish_task", lambda *a, **k: None)
    app.worker_events.put({"event": "error", "_pid": 4242, "_worker_id": 1, "_token": "tok1",
                           "message": str(caught.value), **row})
    service.poll()
    if change == "missing":
        assert "Browse files" in task.error_reason
    elif change == "changed":
        assert "Choose it again" in task.error_reason
    else:
        assert "verified" in task.error_reason
    assert "private" not in task.error_reason


@pytest.mark.parametrize("removed", [False, True])
def test_partial_result_notice_survives_audio_guard(tmp_path, monkeypatch, removed):
    from core import worker
    from core.backends.base import PartialResultError
    from core.paths import audio_input_guard
    from tests.core.test_worker_lifecycle_c251b import _Alive, _app, _svc

    path = tmp_path / "talk.wav"
    path.write_bytes(b"original")
    task = tr.TranscriptionTask(str(path))
    tr._note_run_identity(task)
    check = audio_input_guard(str(path))
    if removed:
        path.unlink()
    else:
        path.write_bytes(b"new")
    with pytest.raises(OSError) as caught:
        check()
    rows = [{"start": 0., "end": 1., "text": "retained"}]
    detail = tr._save_partial_subtitles(task, rows, None)
    assert "talk.partial.srt" in detail  # the folder is still the same one
    partial = PartialResultError("Stopped. " + detail, rows)
    partial.__cause__ = caught.value
    events = []
    monkeypatch.setattr(worker, "emit", lambda event, **kw: events.append(dict(event=event, **kw)))
    worker._report_error(partial, task)
    event, = events
    logs = []
    app = _app(log=logs.append)
    service = _svc(app)
    task.status = "running"
    app.workers = [{"id": 1, "token": "tok1", "ready": True, "task": task,
                    "process": _Alive(), "device": "cpu", "last_event_at": 0}]
    monkeypatch.setattr(service, "finish_task", lambda *a, **k: None)
    app.worker_events.put({**event, "_pid": 4242, "_worker_id": 1, "_token": "tok1"})
    service.poll()
    assert task.status == "error" and detail in task.recovery_note
    assert any(detail in line for line in logs)
    assert "talk" not in str(task.failure_clue)


def test_missing_prepare_file_uses_existing_plain_notice(monkeypatch):
    from tests.core.test_worker_lifecycle_c251b import _Alive, _app, _svc

    app = _app()
    service = _svc(app)
    task = SimpleNamespace(status="running", file_path="gone.wav", cancelled=False,
                           recovery_note="", error_reason="")
    worker = {"id": 1, "token": "tok1", "ready": True, "task": task,
              "process": _Alive(), "device": "cpu", "last_event_at": 0}
    app.workers = [worker]
    monkeypatch.setattr(service, "finish_task", lambda *a, **k: None)
    app.worker_events.put({"event": "error", "_pid": 4242, "_worker_id": 1, "_token": "tok1",
                           "message": "[Errno 2] No such file: secret.wav", "failure_site": "worker.prepare",
                           "exception_family": "FileNotFoundError", "observed_code": "file_not_found"})
    service.poll()
    assert "File not found: check the path, or click Browse files..." in task.error_reason
    assert "Errno" not in task.error_reason and "secret" not in task.error_reason


@pytest.mark.parametrize("site,expected", [("worker.decode", True), ("worker.output", False)])
def test_missing_source_notice_covers_the_decode_step(monkeypatch, site, expected):
    from tests.core.test_worker_lifecycle_c251b import _Alive, _app, _svc

    app = _app()
    service = _svc(app)
    task = SimpleNamespace(status="running", file_path="gone.wav", cancelled=False,
                           recovery_note="", error_reason="")
    worker = {"id": 1, "token": "tok1", "ready": True, "task": task,
              "process": _Alive(), "device": "cpu", "last_event_at": 0}
    app.workers = [worker]
    monkeypatch.setattr(service, "finish_task", lambda *a, **k: None)
    app.worker_events.put({"event": "error", "_pid": 4242, "_worker_id": 1, "_token": "tok1",
                           "message": "[Errno 2] No such file: secret.wav", "failure_site": site,
                           "exception_family": "FileNotFoundError", "observed_code": "file_not_found"})
    service.poll()
    notice = "File not found: check the path, or click Browse files..."
    assert (notice in task.error_reason) is expected
    if expected:  # the vanished file's name stays out of the line under the Queue row
        assert "Errno" not in task.error_reason and "secret" not in task.error_reason

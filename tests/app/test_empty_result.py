"""Only a current, completed, whole-file decode can explain an empty result."""
from types import SimpleNamespace

import pytest

from app.services import transcription_service as service
from app.widgets import tabs
from core import transcriber, worker
from core.task import NO_SPEECH_NOTE, TranscriptionTask
from tests.core.test_loop_guard_transcriber import t  # noqa: F401
from tests.app.test_done_metadata_finalization import completion  # noqa: F401


@pytest.mark.parametrize("seconds,active,peak,flags,expected", [
    (0, False, None, {"digital_silence": True}, "silent_audio"),
    (0, True, 0.0001, {}, "silent_audio"),
    (0, True, 0.4, {}, "no_speech_detected"),
    (1.25, True, 0.4, {}, "no_text"),
    (0, False, 0.4, {}, ""),
    (5, False, 0.4, {}, ""),
    (None, True, None, {}, ""),
    (float("nan"), True, 0.4, {}, ""),
    (float("inf"), True, 0.4, {}, ""),
    (-1, True, 0.4, {}, ""),
    (True, True, 0.4, {}, ""),
    ("1", True, 0.4, {}, ""),
    (1, True, 0.4, {"clip_start": 1}, ""),
    (0, True, 0.4, {"clip_end": 3}, ""),
    (0, True, 0.4, {"resume": True}, ""),
    (0, True, 0.4, {"cancelled": True}, ""),
    (1, True, 0.4, {"no_speech": False}, ""),
    (1, True, 0.4, {"task_id": "old"}, ""),
    (1, True, 0.4, {"task_id": ""}, ""),
    (0, True, None, {"digital_silence": True, "resume": True}, ""),
    (0, True, None, {"digital_silence": True, "clip_end": 1}, ""),
    (0, True, 0.4, {"mixed": True}, ""),
    (0, True, 0.4, {"parent_cancel": True}, ""),
    (1, True, 0.4, {"parent_resume": True}, ""),
])
def test_empty_result(monkeypatch, seconds, active, peak, flags, expected):
    task = TranscriptionTask("test.wav")
    task.no_speech = True
    vars(task).update(flags)
    info = SimpleNamespace(duration_after_vad=seconds, digital_silence=flags.get("digital_silence"))
    monkeypatch.setattr(transcriber._vad_window, "last_peak", lambda: peak)
    transcriber._remember_empty_reason(task, info, vad_active=active, mixed=flags.get("mixed", False))
    event = {}
    monkeypatch.setattr(worker, "emit", lambda kind, **data: event.update(data))
    monkeypatch.setattr(worker, "record", lambda: None)
    worker._emit_done(task, task.file_path, flags.get("task_id", "now"))
    if task.cancelled or not task.no_speech:
        assert not event.get("empty_hint")
    parent = TranscriptionTask(task.file_path)
    parent.task_id = "now"
    parent.cancelled = flags.get("parent_cancel", False)
    parent.resume = flags.get("parent_resume", False)
    parent.empty_hint = "previous"
    service._apply_done_metadata(parent, event)
    assert parent.empty_hint == expected
    parent.no_speech = event["no_speech"]
    parent.status = "finished"
    assert tabs.queue_failure_line([parent]) == {
        "silent_audio": "Audio is silent. Check the volume.",
        "no_speech_detected": "No speech detected. Check the audio track.",
        "no_text": "No words recognized. Check the language.",
        "": "",
    }[expected]


def test_empty_history_reopened(completion, tmp_path):
    import sqlite3

    app, handler, history, shown, new_job = completion
    task, _, event, output, _ = new_job()
    output.write_bytes(b"")
    event.update(no_speech=True, word_count=0, empty_hint="silent_audio")
    app.worker_events.put(dict(event, task_id="old", empty_hint="no_text"))
    app.worker_events.put(event)
    handler._poll_once()
    assert shown == [task] and task.empty_hint == "silent_audio"
    assert output.read_bytes() == b""
    with sqlite3.connect(tmp_path / "history.db") as db:
        assert db.execute("SELECT status, error FROM transcriptions").fetchone() == ("finished", NO_SPEECH_NOTE)


@pytest.mark.parametrize("field", ["joined_unreadable", "missing_parts"])
def test_partial_input_stays_generic(monkeypatch, field):
    task = TranscriptionTask("partial.wav")
    task.task_id = "now"
    task.no_speech = True
    task.empty_hint = "silent_audio"
    setattr(task, field, 1)
    event = {}
    monkeypatch.setattr(worker, "emit", lambda kind, **data: event.update(data))
    monkeypatch.setattr(worker, "record", lambda: None)
    worker._emit_done(task, task.file_path, task.task_id)
    service._apply_done_metadata(task, event)
    assert not task.empty_hint


def test_whole_file_vad_on_then_off(t, tmp_path, monkeypatch):
    from tests.core.test_loop_guard_transcriber import _wire

    source = tmp_path / "می‌گوید-العربية-中文-ไทย-Việt-English.wav"
    source.write_bytes(b"audio")
    task = TranscriptionTask(str(source))
    engine = SimpleNamespace(transcribe=lambda *a, **kw: (iter(()), SimpleNamespace(
        language="en", language_probability=1.0, duration_after_vad=2.0)))
    _wire(t, monkeypatch, tmp_path, engine)
    for enabled, expected in [(True, "no_text"), (False, "")]:
        monkeypatch.setitem(t.config, "vad_enabled", enabled)
        t.transcribe(task)
        assert task.no_speech and task.empty_hint == expected

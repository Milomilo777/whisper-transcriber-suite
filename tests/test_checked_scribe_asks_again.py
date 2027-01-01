"""One Yes to the paid upload is lost when History is locked, so the same question comes back.

Real code: TranscriptionService.dispatch_waiting, _dispatch_pool, _schedule_scribe.
Stand-ins: the app, the worker process, the message box and the History database.
"""
import sqlite3
from types import SimpleNamespace

import pytest

from app.services import transcription_service as ts


class Task:
    """The attributes that the real core.task.TranscriptionTask gives a waiting file."""

    def __init__(self, path):
        self.file_path, self.status, self.run_id, self.task_id = path, "waiting", "", ""
        self.audio_track = self.clip_start = self.clip_end = self.media_seconds = None
        self.cancelled = self.resume = False
        self.history_id = self.waiting_history_id = 0
        self.lan_host = self.lan_code = self.sample_model = self.queue_selection = ""


class History:
    def __init__(self, failures):
        self.failures = failures

    def insert_transcription(self, **row):
        if self.failures:
            self.failures -= 1
            raise sqlite3.OperationalError("database is locked")
        return 7


@pytest.mark.parametrize("locked_ticks", [1, 10])
def test_one_yes_is_enough(tmp_path, monkeypatch, locked_ticks):
    recording = tmp_path / "talk.mp3"
    recording.write_bytes(b"sound")
    task = Task(str(recording))
    worker = {"id": 1, "process": SimpleNamespace(poll=lambda: None), "ready": True, "task": None,
              "spawn_backend": "scribe", "model_name": "scribe_v2"}
    app = SimpleNamespace(queue=[task], workers=[worker], app_config={"transcribe_backend": "scribe"},
                          history=History(locked_ticks), _closing=False, _exit_waiting=False,
                          after_idle=lambda call: call(), after=lambda ms, call: None,
                          log=lambda *a: None, refresh=lambda: None,
                          update_overall_progress=lambda: None, _needs_model_download=lambda: False)
    service = ts.TranscriptionService(app)
    for name, value in (("source_unchanged", lambda *a, **k: True), ("output_formats_for", lambda *a, **k: ()),
                        ("task_run_options", lambda *a, **k: {}), ("reset_speed", lambda *a: None),
                        ("transcribe_command", lambda t: {"action": "transcribe"})):
        monkeypatch.setattr(ts, name, value)
    monkeypatch.setattr(ts.task_settings, "stamp", lambda *a: None)
    monkeypatch.setattr(ts.task_settings, "model_selection", lambda *a: "")
    monkeypatch.setattr(service, "worker_limit", lambda: 1)
    questions, sent = [], []
    monkeypatch.setattr(service, "_confirm_scribe", lambda *a, **k: questions.append(a) or 60)
    monkeypatch.setattr(service, "_dispatch_command_async", lambda w, t, command: sent.append(command))

    for _tick in range(locked_ticks + 2):  # the app's 500 ms loop; the user always answers Yes
        service.dispatch_waiting()

    assert len(sent) == 1 and sent[0]["scribe_consent"] is True and sent[0]["scribe_seconds"] == 60
    assert len(questions) == 1, f"the user was asked {len(questions)} times to pay for one file"

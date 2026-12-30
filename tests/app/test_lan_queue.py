"""One consent and one dedicated worker command for the selected file."""
import http.client
import secrets
import socket
import subprocess
import urllib.request
from types import SimpleNamespace

import pytest

CODE = "wts1:192.168.1.22:8765:" + "a" * 64 + ":" + "b" * 64


@pytest.fixture
def queue(monkeypatch, tmp_path):
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected external access")

    for obj, names in (
        (socket, ("socket", "getaddrinfo", "create_connection")),
        (urllib.request, ("urlopen",)), (http.client.HTTPConnection, ("request",)),
        (secrets, ("token_hex", "token_bytes", "token_urlsafe")), (subprocess, ("run", "Popen")),
    ):
        for name in names:
            monkeypatch.setattr(obj, name, blocked)
    from app import app as ui
    from app.dialogs import ask_text
    from app.services import transcription_service as service
    from core import task, offline
    from core.media_audio import repair_identity

    path = tmp_path / "試‌音.wav"
    path.write_bytes(b"audio")
    row = task.TranscriptionTask(str(path))
    row.source_identity = repair_identity(path)
    worker = dict(id=1, process=SimpleNamespace(poll=lambda: None), ready=True,
                  task=None, lan_worker=True, spawn_backend="faster_whisper")
    app = SimpleNamespace(queue=[row], workers=[worker], app_config={}, history=None, _closing=False,
                          update_overall_progress=lambda: None, log=lambda *_: None, refresh=lambda: None)
    sent, asks, codes, errors = [], [], [], []
    svc = service.TranscriptionService(app)
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda w, t, cmd: sent.append(cmd))
    monkeypatch.setattr(ask_text, "ask_text", lambda *a, **kw: codes.append(kw) or CODE)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: asks.append((a, kw)) or True)
    monkeypatch.setattr(ui, "show_error", lambda *a: errors.append(a))
    return SimpleNamespace(**locals())


def test_private_consent_is_one_row_only(queue):
    q = queue
    assert q.ui.App._choose_speech_server(q.app, q.row)
    assert q.codes[0]["private"]
    assert len(q.asks) == 1 and q.asks[0][1]["default"] == "no"
    assert q.row.lan_host in q.asks[0][0][1]
    assert q.row.lan_host == "192.168.1.22"
    q.svc.dispatch_waiting()
    assert len(q.sent) == 1 and q.sent[0]["lan_code"] == CODE
    assert not q.row.lan_code
    options = q.task.task_run_options(q.row, dispatched=True)
    assert CODE not in repr(options) and q.row.lan_host not in repr(options)
    restored = q.task.TranscriptionTask(q.row.file_path)
    q.task.apply_run_options(restored, {**options, "lan_code": CODE})
    assert "lan_code" not in q.service.transcribe_command(restored)
    q.svc.dispatch_waiting()
    assert len(q.sent) == 1


@pytest.mark.parametrize("change", ["cancel", "removed", "offline", "replaced"])
def test_modal_does_not_approve_stale_row(queue, monkeypatch, change):
    q = queue
    def ask(*args, **kwargs):
        if change == "removed":
            q.app.queue.clear()
        elif change == "offline":
            monkeypatch.setattr(q.offline, "is_offline", lambda: True)
        elif change == "replaced":
            q.path.write_bytes(b"changed")
        return change != "cancel"
    monkeypatch.setattr(q.ui.messagebox, "askyesno", ask)
    assert not q.ui.App._choose_speech_server(q.app, q.row)
    assert not q.row.lan_code and not q.row.lan_host


@pytest.mark.parametrize("change", ["offline", "code", "engine", "mixed", "speakers", "clip", "resume"])
def test_change_while_waiting_never_sends(queue, monkeypatch, change):
    q = queue
    assert q.ui.App._choose_speech_server(q.app, q.row)
    if change == "offline":
        monkeypatch.setattr(q.offline, "is_offline", lambda: True)
    elif change == "code":
        q.app._lan_code = "different"
    elif change == "engine":
        q.app.app_config["transcribe_backend"] = "scribe"
    elif change == "mixed":
        q.row.languages = ("fa", "en")
    elif change == "speakers":
        q.app.app_config["diarization_enabled"] = True
    elif change == "clip":
        q.row.clip_end = 30
    else:
        q.row.resume = True
    q.svc.dispatch_waiting()
    assert not q.sent and q.row.status == "error"


@pytest.mark.parametrize("remote", [True, False])
def test_loader_cannot_cross_between_local_and_lan(queue, monkeypatch, remote):
    q = queue
    if remote:
        assert q.ui.App._choose_speech_server(q.app, q.row)
    q.worker["lan_worker"] = not remote
    started = []
    monkeypatch.setattr(q.svc, "retire_worker", lambda w: q.app.workers.remove(w))
    monkeypatch.setattr(q.svc, "start_worker", lambda **kw: started.append(kw))
    q.app._needs_model_download = lambda: remote
    q.svc.dispatch_waiting()
    assert not q.sent and not q.app.workers
    assert len(started) == 1 and started[0].get("lan_worker", False) == remote


@pytest.mark.parametrize("remote", [True, False])
def test_spawn_mode_is_explicit_and_never_carries_the_code(queue, monkeypatch, remote):
    q = queue
    from core import hardware
    q.app.workers.clear()
    q.app.entry_file, q.app.next_worker_id = str(q.path), 1
    q.app.status_var = SimpleNamespace(set=lambda _: None)
    q.app._lan_code = CODE
    seen = []

    def intercept(cmd, **kwargs):
        seen.append(kwargs["env"].get("WTS_LAN_WORKER"))
        assert CODE not in repr((cmd, kwargs["env"]))
        raise OSError("fake launch")

    monkeypatch.setattr(hardware, "transcription_worker_env", lambda: {"WTS_LAN_WORKER": "inherited"})
    monkeypatch.setattr(subprocess, "Popen", intercept)
    with pytest.raises(OSError, match="fake launch"):
        q.svc.start_worker(lan_worker=remote)
    assert seen == ["1" if remote else None]


def test_forget_blocks_pending_send_even_if_paired_again(queue):
    q = queue
    assert q.ui.App._choose_speech_server(q.app, q.row)
    q.ui.App._forget_speech_server(q.app)
    assert not q.row.lan_code and not q.app._lan_code
    q.app._lan_code = CODE
    q.svc.dispatch_waiting()
    assert not q.sent and q.row.status == "error"


def test_failed_row_retries_only_locally(queue, monkeypatch):
    q = queue
    assert q.ui.App._choose_speech_server(q.app, q.row)
    q.row.status = "error"
    q.app._rerun_task = lambda task: q.ui.App._rerun_task(q.app, task)
    monkeypatch.setattr(q.ui.App, "_load_worker", lambda *args: True)
    q.app.app_config["transcribe_backend"] = "scribe"
    q.ui.App._retry_locally(q.app, q.row)
    assert q.errors and q.app.queue == [q.row]
    q.app.app_config["transcribe_backend"] = "faster_whisper"
    q.ui.App._retry_locally(q.app, q.row)
    new, = q.app.queue
    assert new is not q.row and new.status == "waiting" and not new.lan_host
    assert "lan_code" not in q.service.transcribe_command(new)


def test_malformed_code_never_opens_confirmation(queue, monkeypatch):
    q = queue
    monkeypatch.setattr(q.ask_text, "ask_text", lambda *a, **kw: "bad-code")
    assert not q.ui.App._choose_speech_server(q.app, q.row)
    assert not q.asks and not q.row.lan_code and q.errors and "bad-code" not in repr(q.errors)


def test_file_menu_skips_local_model_and_sends_only_after_choice(queue, monkeypatch):
    q = queue
    from app.dialogs import media_audio

    q.app.queue.clear()
    q.app.pb = {}
    q.app._same_job_active = lambda _: False
    monkeypatch.setattr(q.ui, "_set_aside_silent_files", lambda *_: True)
    monkeypatch.setattr(q.ui, "_sample_sources", lambda *_: None)
    monkeypatch.setattr(media_audio, "choose_queued_audio", lambda *_: True)
    monkeypatch.setattr(q.ui.App, "_show_queued_job", lambda *_: None)
    monkeypatch.setattr(q.ui.App, "_needs_model_download", lambda *_: pytest.fail("local model lookup"))
    q.ui.App._enqueue_checked_file(q.app, q.row, speech_server=True)
    assert q.app.queue == [q.row] and not q.sent and not q.row.follows_model_picker
    assert len(q.asks) == 1 and len(q.codes) == 1
    q.svc.dispatch_waiting()
    assert len(q.sent) == 1 and q.sent[0]["lan_code"] == CODE


def test_no_unsupported_pause(queue):
    q = queue
    q.row.lan_host = "192.168.1.22"
    q.row.status = "running"
    q.ui.App.pause(q.app, q.row)
    assert q.row.status == "running" and not q.row.paused


def test_save_precedes_notification(queue, monkeypatch):
    from core import transcriber as tr
    from core.backends import lan_speech
    q = queue
    q.row.lan_code = CODE
    events = []
    monkeypatch.setattr(tr, "config", dict(whisper_model="tiny"))
    monkeypatch.setattr(lan_speech, "run", lambda *a: dict(
        language="zh", segments=[dict(start=0, end=1, text="中文")], duration=1))
    monkeypatch.setattr(tr, "_keep_finished_text", lambda *a: events.append("keep"))
    monkeypatch.setattr(tr, "_guard_publication", lambda *a: None)
    monkeypatch.setattr(tr, "_write_task_outputs", lambda *a, **k: events.append("write"))
    monkeypatch.setattr(tr, "_drop_finished_text", lambda *a: events.append("drop"))

    def notify(*args):
        events.append("notify")
        raise BrokenPipeError

    tr._lan_pass(q.row, None, notify)
    assert events == ["keep", "write", "drop", "notify"]


def test_one_remote_decoder(queue, monkeypatch):
    q = queue
    other = q.path.with_name("عَرَبي.wav")
    other.write_bytes(b"other")
    second = q.task.TranscriptionTask(str(other))
    second.source_identity = q.repair_identity(other)
    q.app.queue.append(second)
    q.app.workers.append(dict(q.worker, id=2))
    monkeypatch.setattr(q.svc, "worker_limit", lambda: 2)
    for row in q.app.queue:
        assert q.ui.App._choose_speech_server(q.app, row)
    q.svc.dispatch_waiting()
    q.svc.dispatch_waiting()
    assert len(q.sent) == 1 and second.status == "waiting"


def test_forget_during_snapshot(queue, monkeypatch):
    q = queue
    assert q.ui.App._choose_speech_server(q.app, q.row)
    msg = q.service.transcribe_command(q.row)
    msg["output_formats"] = ["txt"]
    q.row.checked_output_template = ""
    q.row.task_id = msg["task_id"]

    def forget(row):
        q.ui.App._forget_speech_server(q.app)
        q.app._lan_code = CODE

    monkeypatch.setattr(q.svc, "_snapshot_previous_outputs", forget)
    monkeypatch.setattr(q.svc, "_ordered_stdin_write", lambda *a: q.sent.append(1))
    monkeypatch.setattr(q.service.threading.Thread, "start", lambda t: t.run())
    q.app.worker_events = __import__("queue").Queue()
    q.worker["process"].pid = 1
    q.service.TranscriptionService._dispatch_command_async(q.svc, q.worker, q.row, msg)
    assert not q.sent

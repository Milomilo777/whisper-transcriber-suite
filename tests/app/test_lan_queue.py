"""Manual submissions capture one destination before any asynchronous checks."""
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
    from app.dialogs import media_audio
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
    sent, errors = [], []
    app._lan_selected, app._lan_code, app._lan_name, app._lan_model = True, CODE, "Office", "tiny"
    app._lan_epoch = 1
    app._selected_transcribe_language = lambda: "fa"
    app.pb = {}
    app.nb = SimpleNamespace(select=lambda *_: None)
    app.t2 = "queue"
    app._same_job_active = lambda _: False
    app._run_input_check = lambda work, done: done(work())
    for method in ("_apply_task_options", "_prepare_batch", "_enqueue_checked_batch", "_enqueue_checked_file"):
        setattr(app, method, getattr(ui.App, method).__get__(app))
    app._check_task_destinations = lambda tasks, done: done()
    monkeypatch.setattr(ui, "_set_aside_silent_files", lambda _, tasks: tasks)
    monkeypatch.setattr(ui, "_sample_sources", lambda *_: None)
    monkeypatch.setattr(media_audio, "choose_queued_audio", lambda *_: True)
    monkeypatch.setattr(media_audio, "offer_subtitles", lambda a, t, done, current: done())
    monkeypatch.setattr(ui.App, "_show_queued_job", lambda *_: None)
    svc = service.TranscriptionService(app)
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda w, t, cmd: sent.append(cmd))
    monkeypatch.setattr(ui, "show_error", lambda *a: errors.append(a))
    return SimpleNamespace(**locals())


def assign(q, row):
    assert q.app._apply_task_options(row)
    assert row.lan_host == "Office"


def test_unpaired_retries_in_app_loop(queue, monkeypatch):
    q = queue
    q.app._lan_selected, q.app._lan_code = False, ""
    q.app.workers.clear()
    q.app.status_var = SimpleNamespace(set=lambda *_: None)
    monkeypatch.setattr(q.svc, "_refresh_device_badge", lambda: None)
    q.svc.update_model_state()
    assert q.app.model_loading
    other = _queued(q, "second.wav")
    def blocked(**kw):
        raise PermissionError(13, "worker blocked")
    monkeypatch.setattr(q.svc, "start_worker", blocked)
    for _ in range(2):
        with pytest.raises(PermissionError, match="worker blocked"):
            q.svc.dispatch_waiting()
        assert q.row.status == other.status == "waiting"
    q.app.workers.append(dict(q.worker, lan_worker=False))
    q.svc.dispatch_waiting()
    assert q.row.status == "running" and other.status == "waiting"


@pytest.mark.parametrize("temporary", [True, False])
def test_idle_local_beside_remote(queue, monkeypatch, temporary):
    q = queue
    assign(q, q.row)
    local = dict(q.worker, id=2, temporary=temporary, lan_worker=False)
    q.app.workers.append(local)
    monkeypatch.setattr(q.svc, "retire_worker", q.app.workers.remove)
    q.svc.dispatch_waiting()
    assert (local in q.app.workers) is not temporary
    late = dict(local, id=3)
    q.app.workers.append(late)
    q.svc.dispatch_waiting()
    assert (late in q.app.workers) is not temporary
    assert q.worker["task"] is q.row


def test_code_once_per_row_not_persisted(queue):
    q = queue
    assign(q, q.row)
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


@pytest.mark.parametrize("change", ["offline", "code", "epoch", "model", "mixed", "speakers", "clip", "resume"])
def test_change_while_waiting_never_sends(queue, monkeypatch, change):
    q = queue
    assign(q, q.row)
    if change == "offline":
        monkeypatch.setattr(q.offline, "is_offline", lambda: True)
    elif change == "code":
        q.app._lan_code = "different"
    elif change == "epoch":
        q.app._lan_epoch += 1
    elif change == "model":
        q.app._lan_model = "small"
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
        assign(q, q.row)
    q.worker["lan_worker"] = not remote
    started = []
    monkeypatch.setattr(q.svc, "retire_worker", lambda w: q.app.workers.remove(w))
    monkeypatch.setattr(q.svc, "start_worker", lambda **kw: started.append(kw))
    q.app._needs_model_download = lambda: remote
    q.svc.dispatch_waiting()
    assert not q.sent
    assert q.app.workers == ([q.worker] if remote else [])
    assert len(started) == 1 and started[0].get("lan_worker", False) == remote


def _queued(q, name, remote=False):
    path = q.path.with_name(name)
    path.write_bytes(b"audio")
    row = q.task.TranscriptionTask(str(path))
    row.source_identity = q.repair_identity(path)
    if remote:
        assign(q, row)
    q.app.queue.append(row)
    return row


@pytest.mark.parametrize("local_first", [False, True])
@pytest.mark.parametrize("limit", [1, 2])
def test_independent_dispatch(queue, monkeypatch, local_first, limit):
    q = queue
    q.app.parallel_workers = limit
    assign(q, q.row)
    second = _queued(q, "دوم.wav", remote=True)
    local = [_queued(q, f"本地{i}.wav") for i in range(limit + 1)]
    if local_first:
        q.app.queue[:] = local + [q.row, second]
    warm = [dict(q.worker, id=i + 2, lan_worker=False) for i in range(limit + 1)]
    q.app.workers.extend(warm)
    monkeypatch.setattr(q.svc, "retire_worker", lambda w: pytest.fail("lost a warm worker"))
    monkeypatch.setattr(q.svc, "start_worker", lambda **kw: pytest.fail("redundant load"))
    for _ in range(3):
        q.svc.dispatch_waiting()
    assert q.worker["task"] is q.row and second.status == "waiting"
    assert [w["task"] for w in warm] == local[:-1] + [None]
    assert local[-1].status == "waiting"
    assert len(q.sent) == limit + 1 and sum("lan_code" in cmd for cmd in q.sent) == 1
    q.row.status, q.worker["task"] = "finished", None
    q.svc.dispatch_waiting()
    assert q.worker["task"] is second and local[-1].status == "waiting"


def test_local_retry_beside_loading_remote(queue, monkeypatch):
    q = queue
    assign(q, q.row)
    q.worker["ready"] = False
    failed = _queued(q, "retry.wav", remote=True)
    failed.status = "error"
    q.app._rerun_task = lambda task: q.ui.App._rerun_task(q.app, task)
    monkeypatch.setattr(q.ui.App, "_load_worker", lambda *args: True)
    q.ui.App._retry_locally(q.app, failed)
    started = []
    monkeypatch.setattr(q.svc, "start_worker", lambda **kw: started.append(kw))
    q.svc.dispatch_waiting()
    assert started == [dict(temporary=True)] and not q.sent
    q.app.workers.append(dict(q.worker, id=2, ready=True, lan_worker=False))
    q.svc.dispatch_waiting()
    assert q.app.queue[1].status == "running" and q.row.status == "waiting"
    assert len(q.sent) == 1 and "lan_code" not in q.sent[0]


def test_same_source_stays_serial_across_destinations(queue, monkeypatch):
    q = queue
    assign(q, q.row)
    q.app.app_config["transcribe_backend"] = "scribe"
    q.svc._asking_scribe = object()
    local = q.task.TranscriptionTask(str(q.path))
    q.app.queue.append(local)
    q.app.workers.append(dict(q.worker, id=2, lan_worker=False))
    monkeypatch.setattr(q.svc, "retire_worker", lambda w: pytest.fail("lost warm worker"))
    q.svc.dispatch_waiting()
    assert q.worker["task"] is q.row
    q.svc._asking_scribe = None
    q.svc.dispatch_waiting()
    assert len(q.sent) == 1 and q.row.status == "running" and local.status == "waiting"


def test_remote_neither_loads_nor_replaces_local_model(queue, monkeypatch):
    q = queue
    q.worker.update(device="cuda", ready=False)
    assert not q.svc.model_load_pending()
    q.worker["ready"] = True
    q.worker["restart_ticket"] = object()
    assert not q.svc.model_load_pending()
    assert not q.svc.ready_workers() and q.svc.worker_limit() == 1
    assign(q, q.row)
    local = _queued(q, "local.wav")
    failed = dict(q.worker, ready=False, lan_worker=False, id=2, token=1)
    q.app.workers.append(failed)
    monkeypatch.setattr(q.svc, "retire_worker", q.app.workers.remove)
    assert not q.svc._retire_failed_worker_if_others_healthy(failed)
    q.svc._stop_workers_after_startup_error(failed)
    assert q.app.workers == [q.worker]
    assert not q.svc._note_failed_start(failed)
    assert q.svc._note_failed_start(dict(failed, token=2))
    assert local.status == "error" and q.row.status == "waiting"


def test_remote_loader_failure_keeps_local_job(queue):
    q = queue
    assign(q, q.row)
    local = _queued(q, "local.wav")
    q.app.workers[:] = [dict(q.worker, lan_worker=False)]
    assert not q.svc._note_failed_start(q.worker)
    assert q.svc._note_failed_start(q.worker)
    assert q.row.status == "error" and local.status == "waiting"


@pytest.mark.parametrize("remote", [True, False])
def test_ready_resets_only_own_startup_failures(queue, monkeypatch, remote):
    import queue as events
    q = queue
    q.svc._failed_starts = q.svc._failed_lan_starts = 1
    q.worker.update(ready=False, lan_worker=remote)
    q.app.worker_events = events.Queue()
    q.app.worker_events.put(dict(event="ready"))
    monkeypatch.setattr(q.svc, "worker_for_event", lambda event: q.worker)
    monkeypatch.setattr(q.svc, "update_model_state", lambda: None)
    q.svc._poll_once()
    assert (q.svc._failed_starts, q.svc._failed_lan_starts) == (int(remote), int(not remote))


@pytest.mark.parametrize("remote,progress,warn", [(True, 100, False), (True, 99, True), (False, 100, True)])
def test_remote_decode_quiet_clock(queue, monkeypatch, remote, progress, warn):
    from app.widgets import notice
    q = queue
    if remote:
        assign(q, q.row)
    q.worker.update(task=q.row, lan_worker=remote)
    q.row.status, q.row.progress, q.row.lan_waiting = "running", progress, False
    notices = []
    monkeypatch.setattr(notice, "notify", lambda *args: notices.append(args))
    monkeypatch.setattr(notice, "discard_notice", lambda *args: None)
    monkeypatch.setattr(q.svc, "_sample_work", lambda w: (1.0, 100))
    for now in range(1000, 1900, 5):
        q.svc._quiet_seconds(q.worker, q.row, now)
    assert bool(notices) is warn


def test_upload_finished_allows_local_retry(queue, monkeypatch):
    import queue as events
    q = queue
    assign(q, q.row)
    q.worker["task"] = q.row
    q.row.status = "running"
    q.app.worker_events = events.Queue()
    monkeypatch.setattr(q.svc, "worker_for_event", lambda event: q.worker)
    for progress in (50, 100):
        q.app.worker_events.put(dict(event="progress", percent=progress))
        q.svc._poll_once()
        assert q.row.progress == progress and q.row.lan_waiting == (progress == 100)
    cancelled = []
    q.app.cancel = cancelled.append
    q.ui.App._retry_locally(q.app, q.row)
    assert q.row.lan_retry_local and cancelled == [q.row]


@pytest.mark.parametrize("remote", [True, False])
def test_failed_spawn_leaves_other_pool_running(queue, monkeypatch, remote):
    from core import hardware
    q = queue
    assign(q, q.row)
    local = _queued(q, "local.wav")
    failed, running = (q.row, local) if remote else (local, q.row)
    q.worker["lan_worker"] = not remote
    q.app.entry_file, q.app.next_worker_id = str(q.path), 2
    q.app.status_var = SimpleNamespace(set=lambda _: None)
    attempts = []

    def fail(cmd, **kwargs):
        attempts.append(kwargs["env"].get("WTS_LAN_WORKER"))
        raise OSError("launch failed")

    monkeypatch.setattr(hardware, "transcription_worker_env", lambda: {})
    monkeypatch.setattr(subprocess, "Popen", fail)
    q.svc.dispatch_waiting()
    assert q.worker["task"] is running and failed.status == "waiting"
    for _ in range(4):
        q.svc.dispatch_waiting()
    assert attempts == ["1" if remote else None] * 2
    assert failed.status == "error" and failed.error_reason
    assert not failed.lan_code
    assert q.app.workers == [q.worker] and running.status == "running"
    assert len(q.sent) == 1 and ("lan_code" in q.sent[0]) != remote


@pytest.mark.parametrize("ready", [True, False])
def test_failed_extra_spawn_keeps_existing_worker(queue, monkeypatch, ready):
    q = queue
    q.app.parallel_workers = 2
    q.worker.update(lan_worker=False, ready=ready)
    other = _queued(q, "local.wav")
    attempts = []

    def fail(**kw):
        attempts.append(kw)
        raise OSError("second worker unavailable")

    monkeypatch.setattr(q.svc, "start_worker", fail)
    for _ in range(3):
        q.svc.dispatch_waiting()
    assert len(q.sent) == int(ready)
    q.worker["ready"] = True
    q.svc.dispatch_waiting()
    assert len(attempts) == len(q.sent) == 1
    assert q.worker["task"] is q.row and other.status == "waiting"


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
    assign(q, q.row)
    q.app._lan_epoch += 1
    q.app._lan_code = q.row.lan_code = ""
    assert not q.row.lan_code and not q.app._lan_code
    q.app._lan_code = CODE
    q.svc.dispatch_waiting()
    assert not q.sent and q.row.status == "error"


def test_failed_row_retries_only_locally(queue, monkeypatch):
    q = queue
    assign(q, q.row)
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


@pytest.mark.parametrize("mode", ["start", "multi", "folder", "drop"])
def test_manual_queue_skips_laptop_engine(queue, monkeypatch, mode):
    q = queue
    q.app.queue.clear()
    q.app.app_config.update(transcribe_backend="scribe", whisper_model="turbo", translate_to_english=True)
    monkeypatch.setattr(q.ui.App, "_needs_model_download", lambda *_: pytest.fail("local model lookup"))
    monkeypatch.setattr(q.ui, "_confirm_task_model", lambda *_: pytest.fail("local model confirmation"))
    monkeypatch.setattr(q.ui, "_find_saved_part", lambda *_: pytest.fail("local checkpoint"))
    monkeypatch.setattr(q.ui, "_offer_saved_parts", lambda *_: pytest.fail("local resume"))
    monkeypatch.setattr("core.media_audio.start_recording_samples", lambda *_: None)
    monkeypatch.setattr(q.ui, "check_output_folders_writable", lambda *_: (True, "", ""))
    q.app._check_task_destinations = q.ui.App._check_task_destinations.__get__(q.app)
    if mode == "start":
        q.app.fv = SimpleNamespace(get=lambda: str(q.path))
        q.ui.App.add(q.app)
    else:
        other = q.path.with_name("عَرَبي.wav")
        other.write_bytes(b"other")
        if mode == "drop":
            q.app.open_paths = q.ui.App.open_paths.__get__(q.app)
            q.app._bulk_enqueue = q.ui.App._bulk_enqueue.__get__(q.app)
            q.ui.App._on_drop(q.app, SimpleNamespace(data=f"{{{q.path}}} {{{other}}}"))
        else:
            q.ui.App._bulk_enqueue(q.app, [str(q.path), str(other)], folder=mode == "folder",
                                   choices=q.ui.batch_choices(q.app))
    assert len(q.app.queue) == (1 if mode == "start" else 2)
    for row in q.app.queue:
        assert row.lan_host == "Office" and row.lan_code == CODE and not row.follows_model_picker
        assert row.language == "fa" and row.whisper_task == "translate"
    q.svc.dispatch_waiting()
    cmd, = q.sent
    assert cmd["lan_code"] == CODE and cmd["lan_model"] == "tiny"
    assert not cmd.get("scribe_consent")


def test_destination_changed_during_folder_scan(queue):
    q = queue
    choices = q.ui.batch_choices(q.app)
    q.app._lan_epoch += 1
    q.ui.App._bulk_enqueue(q.app, [str(q.path)], folder=True, choices=choices)
    assert q.app.queue == [q.row] and not q.sent and q.errors


def test_automatic_add_never_inherits_destination(queue, monkeypatch):
    q = queue
    seen = []
    q.app._run_input_check = lambda work, done: done(q.ui._OpenedPaths([str(q.path)] * 2, [], [], [], [], [], []))
    q.app._bulk_enqueue = lambda paths, choices: seen.append(choices)
    q.ui.App.open_paths(q.app, [str(q.path)] * 2)
    assert len(seen) == 1 and seen[0].lan_destination is None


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
    second = _queued(q, "عَرَبي.wav", remote=True)
    q.app.workers.append(dict(q.worker, id=2))
    monkeypatch.setattr(q.svc, "worker_limit", lambda: 2)
    assign(q, q.row)
    q.svc.dispatch_waiting()
    q.svc.dispatch_waiting()
    assert len(q.sent) == 1 and second.status == "waiting"


def test_forget_during_snapshot(queue, monkeypatch):
    q = queue
    assign(q, q.row)
    msg = q.service.transcribe_command(q.row)
    msg["output_formats"] = ["txt"]
    q.row.checked_output_template = ""
    q.row.task_id = msg["task_id"]

    def forget(row):
        q.app._lan_epoch += 1
        q.app._lan_code = CODE

    monkeypatch.setattr(q.svc, "_snapshot_previous_outputs", forget)
    monkeypatch.setattr(q.svc, "_ordered_stdin_write", lambda *a: q.sent.append(1))
    monkeypatch.setattr(q.service.threading.Thread, "start", lambda t: t.run())
    q.app.worker_events = __import__("queue").Queue()
    q.worker["process"].pid = 1
    q.service.TranscriptionService._dispatch_command_async(q.svc, q.worker, q.row, msg)
    assert not q.sent


def test_local_retry_offers_missing_model_and_preserves_formats(queue, monkeypatch):
    q = queue
    assign(q, q.row)
    q.row.status = "error"
    q.row.output_formats = ["txt", "json"]
    q.app._rerun_task = lambda t: q.ui.App._rerun_task(q.app, t)
    requested = []
    monkeypatch.setattr(q.ui.App, "_needs_model_download", lambda _: True)
    monkeypatch.setattr(q.ui.App, "_ensure_transcribe_ready", lambda _: requested.append(1) or True)
    monkeypatch.setattr(q.ui.App, "_load_worker", lambda *_: pytest.fail("model still missing"))
    q.ui.App._retry_locally(q.app, q.row)
    new, = q.app.queue
    assert requested and new is not q.row and not new.lan_host and new.output_formats == ["txt", "json"]


def test_paired_retry_cannot_switch_to_cloud_in_generic_rerun(queue, monkeypatch):
    q = queue
    assign(q, q.row)
    q.row.status = "error"
    q.app.app_config["transcribe_backend"] = "cloud_stt"
    monkeypatch.setattr(q.ui.App, "_load_worker", lambda *_: pytest.fail("cloud worker"))
    q.ui.App._rerun_task(q.app, q.row)
    assert q.errors and q.app.queue == [q.row]


def test_incoming_count_and_close_order(queue):
    q = queue
    stopped = []
    q.app._lan_sharing = SimpleNamespace(active=lambda: True, close=lambda: stopped.append("speech"))
    q.app._server_handle = SimpleNamespace(active_jobs=lambda: 2, stop=lambda **kw: stopped.append("web"))
    assert q.ui.App.active_server_jobs(q.app) == 3
    q.ui.App._shutdown_server_on_exit(q.app)
    assert stopped == ["speech", "web"]


def test_paired_output_with_missing_word_times(queue, monkeypatch):
    import json
    from core import transcriber as tr
    from core.backends import lan_speech
    from core.config import DEFAULT_CONFIG

    q = queue
    assign(q, q.row)
    q.row.whisper_task = "translate"
    q.row.output_formats = ["txt", "json", "srt"]
    q.row.task_settings = {"corrections": "wrong = right", "word_timestamps": True, "auto_chapters_enabled": True}
    cfg = dict(DEFAULT_CONFIG, transcribe_backend="scribe", whisper_model="turbo", model={"name": "turbo"})
    monkeypatch.setattr(tr, "config", cfg)
    monkeypatch.setattr(tr, "load_config", lambda *, fetch_online: dict(cfg) if not fetch_online else pytest.fail())
    monkeypatch.setattr(tr, "_keep_finished_text", lambda *_: None)
    seen, logs = [], []

    def reply(task, options, progress):
        seen.append(options)
        return dict(language="fa", duration=100, segments=[
            dict(start=0.0, end=1.0, text="wrong", words=[]),
            dict(start=85.0, end=100.0, text="Second", words=[])])

    monkeypatch.setattr(lan_speech, "run", reply)
    q.row.audio_track = 0
    tr.transcribe(q.row, log_cb=logs.append)
    assert q.path.name not in repr(logs)
    assert cfg["whisper_model"] == "turbo" and cfg["transcribe_backend"] == "scribe"
    assert seen == [dict(language="fa", model="tiny", words=True, translate=True)]
    assert any("Per-word timestamps" in msg for msg in logs)
    base = q.path.with_suffix(".en-translated")
    for ext in (".txt", ".srt", ".json"):
        output = base.with_name(base.name + ext).read_text(encoding="utf-8-sig")
        assert "right" in output and "Second" in output
    data = json.loads(output)
    assert len(data) == 2 and all(not row.get("words") for row in data)
    chapters = json.loads(base.with_name(base.name + ".chapters.json").read_text(encoding="utf-8"))
    assert chapters and chapters[0]["start"] == 0


@pytest.mark.parametrize("change", ["unpaired", "store", "translate", "link"])
def test_invalid_destination_never_falls_back(queue, monkeypatch, change):
    q = queue
    q.app.queue.clear()
    q.app.fv = SimpleNamespace(get=lambda: str(q.path))
    if change == "unpaired":
        q.app._lan_code = ""
    elif change == "store":
        monkeypatch.setattr(q.ui.distribution, "is_store_build", lambda: True)
    elif change == "translate":
        q.app.app_config.update(translate_to_english=True)
        q.app._lan_model = "large-v3-turbo"
    else:
        q.app.fv.get = lambda: "https://example.invalid/video"
    q.ui.App.add(q.app)
    if change == "translate":
        # Never downgrade translation. Only the live model can refuse it.
        from core.backends import lan_speech
        import io
        assert q.app.queue[0].whisper_task == "translate"
        assert q.app.queue[0].lan_code == CODE
        def check(peer, options, stream, size, revision, *args):
            assert not revision
            return dict(model="large-v3-turbo", unsupported=True)
        monkeypatch.setattr(lan_speech, "_request", check)
        with pytest.raises(lan_speech.Refused, match="cannot translate"):
            lan_speech.send(CODE, dict(model="tiny", language="fa", words=False, translate=True),
                            io.BytesIO(), 100, lambda: False, lambda _: None)
    else:
        assert q.errors and not q.app.queue and not q.sent


def test_disabled_destination_has_no_effect(queue):
    q = queue
    q.app._lan_selected = False
    assert q.app._apply_task_options(q.row)
    assert not q.row.lan_code and not q.row.lan_host
    assert "lan_code" not in q.service.transcribe_command(q.row)


def test_mixed_language_warning_survives(queue):
    q = queue
    q.app.mixed_lang_var = True
    q.app._selected_language_pair = lambda: (None, "unsupported language pair")
    assert not q.app._apply_task_options(q.row)
    assert not q.row.lan_code and q.errors
    local = q.ui.batch_choices(q.app, manual=False)
    assert local.pair_warning and not local.translation_warning


def test_relocating_paired_recording_stays_local(queue, monkeypatch):
    q = queue
    assign(q, q.row)
    q.row.status = "error"
    q.app.app_config["transcribe_backend"] = "cloud_stt"
    monkeypatch.setattr(q.ui.filedialog, "askopenfilename", lambda **kw: pytest.fail("cloud relocation"))
    q.ui.App._locate_task_file(q.app, q.row)
    assert q.errors and q.app.queue == [q.row]


def test_lan_normalizes_chinese_language(queue, monkeypatch):
    from core import transcriber as tr
    from core.backends import lan_speech

    assign(queue, queue.row)
    queue.row.language = "zh-Hans,zh-CN"
    monkeypatch.setattr(tr, "config", {"whisper_model": "tiny"})
    rows = [dict(start=0, end=1, text="中文")]
    saved = []
    monkeypatch.setattr(tr, "_keep_finished_text", lambda task, data, lang, _: saved.append((data, lang)))
    monkeypatch.setattr(tr, "_write_task_outputs", lambda *a, **kw: pytest.fail("published after cancel"))

    def capture(task, options, progress):
        assert options["language"] == "zh"
        task.cancelled = True
        return dict(segments=rows, language="zh", duration=1)

    monkeypatch.setattr(lan_speech, "run", capture)
    tr._lan_pass(queue.row, None, None)
    assert saved == [(rows, "zh")]


def test_remote_reason_only(queue):
    q = queue
    assign(q, q.row)
    q.row.error_reason = "Check the private code."
    assert q.service._failed_line(q.row, CODE).shown == q.row.error_reason
    q.row.error_reason = CODE
    assert CODE not in str(q.service._failed_line(q.row, CODE))


def test_refresh_pending_only(queue, monkeypatch, tmp_path):
    from core import lan_pair
    q = queue
    assign(q, q.row)
    monkeypatch.setattr(lan_pair, "user_data_dir", lambda: tmp_path)
    lan_pair.save_target(lan_pair.Target(CODE, "Office", "tiny"), False)
    pending = q.task.TranscriptionTask(str(q.path))
    assign(q, pending)
    q.row.status = "running"
    q.app.queue.append(pending)
    q.worker["task"] = q.row
    seen = []
    q.app._lan_refresh = seen.append
    update = dict(lan_address="10.1.2.3", lan_model="base")
    q.service._lan_update(q.app, q.worker, update)
    target = lan_pair.destination()
    assert target == lan_pair.Target(CODE.replace("192.168.1.22", "10.1.2.3"), "Office", "base", False)
    assert seen == [target] and q.row.lan_model == q.worker["model_name"] == pending.lan_model == "base"
    assert pending.lan_code == target.code
    q.app._lan_code = target.code
    q.app._lan_epoch += 1
    q.service._lan_update(q.app, q.worker, dict(update, lan_model="small"))
    assert seen == [target] and lan_pair.destination() == target
    lan_pair.save_target(lan_pair.Target(), False)
    assert lan_pair.refresh_target(target.code, "10.1.2.3", "tiny") is None
    assert not lan_pair.destination().code


def test_local_wait_requires_cancel_ack(queue):
    q = queue
    assign(q, q.row)
    q.row.status, q.row.lan_waiting = "running", True
    cancelled, retried = [], []
    q.app.cancel, q.app._rerun_task = cancelled.append, retried.append
    q.app.app_config["transcribe_backend"] = "scribe"
    q.ui.App._retry_locally(q.app, q.row)
    assert q.errors and not cancelled
    q.app.app_config["transcribe_backend"] = "faster_whisper"
    q.ui.App._retry_locally(q.app, q.row)
    assert q.row.lan_retry_local and cancelled == [q.row] and not retried
    q.row.status = "cancelled"
    q.ui.App._retry_locally(q.app, q.row)
    assert retried == [q.row]


@pytest.mark.parametrize("reason", ["Pair again with a new code from Phone access.",
                                    "This model cannot translate. Choose another model or run locally.", CODE])
def test_remote_worker_events(queue, monkeypatch, reason):
    import queue as events
    q = queue
    assign(q, q.row)
    q.row.status = "running"
    q.worker["task"] = q.row
    q.app.worker_events = events.Queue()
    q.app.worker_events.put(dict(event="progress", percent=-1, lan_address="192.168.1.22", lan_model="tiny"))
    q.app.worker_events.put(dict(event="error", message=reason))
    monkeypatch.setattr(q.svc, "worker_for_event", lambda event: q.worker)
    monkeypatch.setattr(q.svc, "_adopt_owned_checkpoint", lambda *a: None)
    monkeypatch.setattr(q.svc, "_salvage_error_with_outputs", lambda *a: False)
    monkeypatch.setattr(q.svc, "_note_pace", lambda *a: None)
    from core import lan_pair
    monkeypatch.setattr(lan_pair, "refresh_target", lambda *a: None)
    lines = []
    q.app.log = lines.append
    class Finished(BaseException):
        pass
    def finish(*a, **kw):
        raise Finished
    monkeypatch.setattr(q.svc, "finish_task", finish)
    with pytest.raises(Finished):
        q.svc._poll_once()
    assert q.row.progress == 0 and q.row.lan_waiting
    expected = reason if reason != CODE else "Check your network and free disk space."
    assert q.row.error_reason == lines[-1].shown == expected
    assert CODE not in str(lines) and str(q.path) not in str(lines)


def test_refresh_during_file_checks(queue):
    q = queue
    choices = q.ui.batch_choices(q.app)
    q.app._lan_model = "small"
    assert q.app._apply_task_options(q.row, choices) and q.row.lan_model == "small"
    q.app._lan_model = "base"
    q.app._lan_code = CODE.replace("192.168.1.22", "10.1.2.3")
    q.app.queue.clear()
    q.ui._queue_approved(q.app, q.row, sample=False, persist=False)
    assert q.row.lan_code == q.app._lan_code and q.row.lan_model == "base"

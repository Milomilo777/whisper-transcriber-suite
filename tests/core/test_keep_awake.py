"""core/keep_awake.py: no idle sleep while a transcription runs, never a crash."""
from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from core import keep_awake as ka
from core import config
from tests.timing import HANG_TIMEOUT


@pytest.fixture(autouse=True)
def _isolate_sleep_requests(monkeypatch):
    """Exercise the real request dispatch with a clean local preference."""
    monkeypatch.setattr(config, "read_local_config_for_switches", lambda: {})


@pytest.fixture
def ownership(monkeypatch):
    events = []

    @contextmanager
    def request(platform):
        events.append(("start", threading.get_ident()))
        try:
            yield True
        finally:
            events.append(("end", threading.get_ident()))

    monkeypatch.setattr(ka, "_request", request)
    return events


@pytest.mark.parametrize("mode", ["mic", "loopback"])
@pytest.mark.parametrize("wedged", [False, True])
def test_device_error_or_stuck_stop_releases_on_owner_thread(mode, wedged, ownership, monkeypatch, tmp_path):
    from core import recorder

    monkeypatch.setattr(recorder, "mic_available", lambda: True)
    monkeypatch.setattr(recorder, "loopback_available", lambda: True)
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        query_devices=lambda *a, **kw: dict(index=0, hostapi=0, max_input_channels=1),
        query_hostapis=lambda i: dict(name="MME")))
    rec = recorder.Recorder(str(tmp_path / "test.wav"), mode=mode)
    rec._capture_stalled = True

    started, entered = threading.Event(), threading.Event()
    released, unblock = threading.Event(), threading.Event()
    request = ka._request

    @contextmanager
    def observed(platform):
        with request(platform) as active:
            started.set()
            yield active
        released.set()

    def fail():
        if not started.wait(HANG_TIMEOUT):
            return
        entered.set()
        if wedged:
            unblock.wait(HANG_TIMEOUT)
        rec.last_error = "lost device"

    monkeypatch.setattr(ka, "_request", observed)
    monkeypatch.setattr(rec, f"_{mode}_loop", fail)
    rec.start()
    try:
        assert entered.wait(HANG_TIMEOUT)
        if wedged:
            rec.stop(timeout=0)
            assert rec.is_running() and "incomplete" in rec.last_error
        assert released.wait(HANG_TIMEOUT)  # device failure needs no Stop
        tid = ownership[0][1]
        assert tid != threading.get_ident()
        assert ownership == [("start", tid), ("end", tid)]
    finally:
        unblock.set()
        rec.stop()
    assert not rec.gap_detected
    assert rec.last_error == "lost device"


def test_live_capture_and_tail_share_one_request(ownership, tmp_path, monkeypatch):
    from core import live, recorder

    capturing = threading.Event()
    monkeypatch.setattr(recorder, "loopback_available", lambda: True)

    def capture(rec):
        capturing.set()
        rec._stop_event.wait(HANG_TIMEOUT)

    monkeypatch.setattr(recorder.Recorder, "_loopback_loop", capture)
    session = live.LiveSession(lambda path: "", str(tmp_path), mode="loopback")
    session.start()
    try:
        assert capturing.wait(HANG_TIMEOUT)
    finally:
        session.stop()
        session.finish_recording()
    assert ownership == [("start", session._consumer.ident), ("end", session._consumer.ident)]


def test_live_keeps_request_until_tail_finishes(ownership, tmp_path):
    from core import live

    session = live.LiveSession(lambda path: "", str(tmp_path))
    session._consume_one = lambda item: ownership.append(("tail", threading.get_ident()))
    session._chunks.put((1, b"audio", 0, 16000))
    session._capture_done.set()
    session._put_sentinel()
    session._consume()
    assert [event for event, _ in ownership] == ["start", "tail", "end"]


@pytest.mark.parametrize("opened_consumer", [False, True])
def test_live_setup_error_never_leaves_a_waiting_consumer(ownership, tmp_path, monkeypatch, opened_consumer):
    from core import live

    def denied():
        raise PermissionError("device setup")

    def recorder(**kwargs):
        if not opened_consumer:
            raise RuntimeError("device setup")
        return SimpleNamespace(start=denied)

    monkeypatch.setattr(live._rec, "Recorder", recorder)
    session = live.LiveSession(lambda path: "", str(tmp_path / "take"))
    try:
        with pytest.raises(PermissionError if opened_consumer else RuntimeError, match="device setup"):
            session.start()
        if opened_consumer:
            assert session.wait_drained(timeout=HANG_TIMEOUT)
            assert ownership == [("start", session._consumer.ident), ("end", session._consumer.ident)]
        else:
            assert session._consumer is None and not ownership
    finally:
        session.finish_recording()
    assert session._lease is None


def test_failed_tail_flush_releases_request_and_keeps_audio(ownership, tmp_path, monkeypatch):
    from core import live

    def broken():
        raise RuntimeError("tail flush")

    rec = SimpleNamespace(start=lambda: None, stop=lambda: None, last_error=None,
                          is_running=lambda: False)
    monkeypatch.setattr(live._rec, "Recorder", lambda **kw: rec)
    session = live.LiveSession(lambda path: "", str(tmp_path))
    session.start()
    wav = tmp_path / "live-session.wav"
    wav.write_bytes(b"captured audio")
    monkeypatch.setattr(session._segmenter, "flush", broken)
    with pytest.raises(RuntimeError, match="tail flush"):
        session.stop_capture()
    assert session.wait_drained(timeout=HANG_TIMEOUT)
    assert [event for event, _ in ownership] == ["start", "end"]
    session.finish_recording()
    assert wav.read_bytes() == b"captured audio"


def test_resumed_download_supersedes_a_run_waiting_for_sleep_request(ownership, monkeypatch):
    from app.services.download_service import DownloadService

    task = SimpleNamespace(_run_generation=0)
    service = DownloadService(SimpleNamespace(download_events=SimpleNamespace(put=lambda event: None)))
    service._refused_store_policy = lambda task, generation: False
    service._refused_offline = lambda task, generation: False
    service._start_history = lambda task: None
    service.maybe_update_yt_dlp = lambda task: pytest.fail("stale run reached the downloader")

    def resume():
        task._run_generation += 1
        return {}

    monkeypatch.setattr(config, "read_local_config_for_switches", resume)
    service._run_task(task)
    assert task._run_generation == 2
    assert [event for event, _ in ownership] == ["start", "end"]


def test_pause_during_sleep_request_does_not_start_an_update(ownership, monkeypatch):
    from app.services.download_service import DownloadService
    from app.domain.tasks import VideoDownloadTask

    task = VideoDownloadTask("url", "folder", "format", {})
    service = DownloadService(SimpleNamespace(download_events=SimpleNamespace(put=lambda event: None)))
    service._refused_store_policy = lambda task, generation: False
    service._refused_offline = lambda task, generation: False
    service.maybe_update_yt_dlp = lambda task: pytest.fail("paused run reached the updater")

    def pause():
        task.paused = True
        return {}

    monkeypatch.setattr(config, "read_local_config_for_switches", pause)
    service._run_task(task)
    assert [event for event, _ in ownership] == ["start", "end"]


@pytest.mark.parametrize("captions", [False, True])
@pytest.mark.parametrize("stop", ["paused", "cancelled"])
def test_stop_during_sleep_request_skips_updater(ownership, monkeypatch, captions, stop):
    from app.services import download_service as ds

    task = SimpleNamespace(_run_generation=1, paused=False, cancelled=False,
                           caption_only=captions, format_info={})
    events, cleanup = [], []
    service = ds.DownloadService(SimpleNamespace(download_events=SimpleNamespace(put=events.append)))
    service._refused_store_policy = service._refused_offline = lambda task, generation: False
    service.remove_partial_files = cleanup.append
    service.maybe_update_yt_dlp = lambda task: pytest.fail("already stopped")
    monkeypatch.setattr(ds.yt_dlp_update, "begin_download", lambda key: pytest.fail("already stopped"))

    def stop_now():
        setattr(task, stop, True)
        return {}

    monkeypatch.setattr(config, "read_local_config_for_switches", stop_now)
    service._run_task(task, 1)
    terminal = [e for e in events if e[0] == "done"]
    assert terminal == ([("done", task, "cancelled")] if stop == "cancelled" else [])
    assert cleanup == ([task] if stop == "cancelled" and not captions else [])
    assert [event for event, _ in ownership] == ["start", "end"]


@pytest.mark.parametrize("stop", ["pause", "cancel"])
def test_server_link_stopped_during_request_never_downloads(ownership, monkeypatch, tmp_path, stop):
    from core.server import jobs

    manager = jobs.JobManager(lambda *_: pytest.fail("transcription started"),
                              download_fn=lambda url, path: pytest.fail("download started"),
                              jobs_root=str(tmp_path / "jobs"), record_history=False)
    with manager._lock:
        job = manager._new_job("url", ["txt"], "", "https://example.org/clip")
        job.status = jobs.STATUS_DOWNLOADING

    def stop_now():
        assert getattr(manager, stop)(job.job_id)
        return {}

    def wait(predicate):
        assert not predicate()
        assert [event for event, _ in ownership] == ["start", "end"]
        # Simulate a cancellation on the other side of the condition wait.
        job.paused, job.cancelled = False, True
        assert predicate()

    monkeypatch.setattr(jobs.offline, "require_online", lambda *_: None)
    monkeypatch.setattr(manager._ready, "wait_for", wait)
    monkeypatch.setattr(config, "read_local_config_for_switches", stop_now)
    manager._run_one(job)
    assert job.status == jobs.STATUS_CANCELLED
    assert [event for event, _ in ownership] == ["start", "end"]


def test_server_job_releases_on_early_return(ownership):
    from core.server.jobs import JobManager

    manager = SimpleNamespace(_set_status=lambda job, status: None)
    JobManager._run_one(manager, SimpleNamespace(kind="file", cancelled=True))
    assert [event for event, _ in ownership] == ["start", "end"]


def test_first_transformer_load_keeps_awake_through_weight_fetch(ownership, monkeypatch):
    from core import language_model_fetch
    from core.backends import nvidia_asr

    backend = nvidia_asr.NvidiaAsrBackend(config={"nvidia_asr_model_id": "custom/model"})
    monkeypatch.setattr(backend, "prepare_engine", lambda *a: True)
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setattr(nvidia_asr, "_import_torch_and_transformers", lambda: (torch, None))

    def source(model):
        ownership.append(("resolve", threading.get_ident()))
        return model

    def fetch(*args):
        ownership.append(("fetch", threading.get_ident()))
        raise OSError("drive full")

    monkeypatch.setattr(language_model_fetch, "transformer_source", source)
    monkeypatch.setattr(nvidia_asr, "_build_pipeline", fetch)
    assert not backend.load()
    assert [event for event, _ in ownership] == ["start", "resolve", "fetch", "end"]


@pytest.mark.parametrize("single", [True, False])
def test_manual_downloader_update_keeps_awake(ownership, monkeypatch, single):
    from core import distribution, yt_dlp_update as update

    monkeypatch.setattr(distribution, "is_store_build", lambda: False)
    monkeypatch.setattr(update, "bundled_binary", lambda name: "downloader")
    monkeypatch.setattr(update, "can_self_update", lambda path: True)
    monkeypatch.setattr(update.offline, "is_offline", lambda: False)
    monkeypatch.setattr(update, "_can_copy_bundled", lambda path: single)

    def fetch(*args):
        ownership.append(("transfer", threading.get_ident()))
        raise OSError("drive removed")

    monkeypatch.setattr(update, "_update", fetch)
    monkeypatch.setattr(update, "_install_onedir", fetch)
    assert update.update_cached_copy().status == "failed"
    assert [event for event, _ in ownership] == ["start", "transfer", "end"]


def test_model_transfer_without_progress_callback_releases_on_failure(ownership, tmp_path):
    from core.model_manager import _progress_feed

    with pytest.raises(OSError):
        with _progress_feed(tmp_path, 0, None):
            assert [event for event, _ in ownership] == ["start"]
            raise OSError("full disk")
    assert [event for event, _ in ownership] == ["start", "end"]


def test_live_warns_once_and_keeps_listening_after_a_gap():
    from app.widgets import live_tab

    shown = []
    label = SimpleNamespace(master=None, winfo_manager=lambda: bool(shown), grid=lambda **kw: shown.append(kw),
                            configure=lambda **kw: None)
    session = SimpleNamespace(gap_detected=True, capture_error=lambda: "", input_signal_state=lambda: "ok")
    app = SimpleNamespace(live_session=session, live_gap_label=label)
    live_tab._check_health(app)
    live_tab._check_health(app)
    assert len(shown) == 1 and app.live_session is session


def test_interrupted_recording_never_promises_the_missing_words():
    from app.widgets import live_tab

    assert live_tab._incomplete_note(SimpleNamespace(incomplete_reason="recording interrupted")) == (
        " (recording interrupted)")


def test_missing_gap_widget_cannot_prevent_live_error_handling(monkeypatch):
    from app.widgets import live_tab

    def gone():
        raise live_tab.tk.TclError("widget was destroyed")

    failed = []
    session = SimpleNamespace(gap_detected=True, capture_error=lambda: "lost device")
    app = SimpleNamespace(live_session=session, live_gap_label=SimpleNamespace(winfo_manager=gone))
    monkeypatch.setattr(live_tab, "_fail_live", lambda app, reason, *, detail: failed.append((reason, detail)))
    live_tab._check_health(app)
    assert failed == [("Check that the audio device is connected and selected.", "lost device")]


def test_voice_sample_with_gap_is_still_validated(monkeypatch):
    from app.widgets import voice_clone_tab as tab

    events = []
    rec = SimpleNamespace(stop=lambda: "take.wav", is_running=lambda: False, gap_detected=True)
    app = SimpleNamespace(vc_recorder=rec, vc_status_var=SimpleNamespace(set=lambda value: None),
                          vc_gap_label=SimpleNamespace(
        grid=lambda **kw: events.append("warning")))
    monkeypatch.setattr(tab, "_sync_lock", lambda app: None)
    monkeypatch.setattr(tab, "_validate_and_add_sample", lambda app, path: events.append(path))
    tab._finish_recording(app)
    assert events == ["warning", "take.wav"]


def test_gap_follows_the_affected_voice_sample():
    from app.widgets import voice_clone_tab as tab

    hidden, rows = [], []
    app = SimpleNamespace(vc_samples=["one.wav", "two.wav"], vc_recorder=None,
                          vc_samples_listbox=SimpleNamespace(delete=lambda *a: rows.clear(),
                                                             insert=lambda _, name: rows.append(name)),
                          vc_gap_label=SimpleNamespace(grid=lambda **kw: None,
                                                       grid_remove=lambda: hidden.append(True)))
    tab._show_capture_gap(app, SimpleNamespace(gap_detected=True, output_path="one.wav"))
    tab._refresh_samples_listbox(app)
    assert "⚠" in rows[0] and "⚠" not in rows[1]
    app.vc_samples.remove("one.wav")
    tab._refresh_samples_listbox(app)
    assert hidden == [True] and "⚠" not in rows[0]


def test_missing_gap_widget_cannot_strand_a_new_recording(monkeypatch, tmp_path):
    from app import mac_permissions
    from app.widgets import live_tab, voice_clone_tab as tab
    from core import recorder, voice_clone

    def gone():
        raise tab.tk.TclError("widget was destroyed")

    events = []
    monkeypatch.setattr(recorder, "mic_available", lambda: True)
    monkeypatch.setattr(voice_clone, "session_work_dir", lambda: str(tmp_path))
    monkeypatch.setattr(mac_permissions, "microphone_status", lambda: mac_permissions.AUTHORIZED)
    monkeypatch.setattr(recorder, "Recorder", lambda **kw: SimpleNamespace(
        start=lambda: events.append("started")))
    monkeypatch.setattr(tab, "_tick_recording", lambda app, seconds: events.append("countdown"))
    app = SimpleNamespace(
        app_config={live_tab._MAC_NOTICE_KEY: True},
        vc_samples=[], vc_recorder=None, vc_busy=False, vc_confirm_open=False,
        vc_gap_label=SimpleNamespace(grid_remove=gone),
        vc_record_btn=SimpleNamespace(configure=lambda **kw: None),
    )
    tab._record_sample(app)
    assert events == ["started", "countdown"]


def test_voice_countdown_finishes_on_wake_even_if_monotonic_stopped(monkeypatch):
    from app.widgets import voice_clone_tab as tab

    stopped = []
    monkeypatch.setattr(tab, "time", SimpleNamespace(monotonic=lambda: 12))
    monkeypatch.setattr(tab, "_finish_recording", stopped.append)
    app = SimpleNamespace(vc_recorder=SimpleNamespace(sample_seconds_left=0.0),
                          vc_busy=True, vc_recording_end=16, after=lambda *a: pytest.fail("expired"))
    tab._tick_recording(app, 4)
    assert stopped == [app]


def test_windows_sets_and_resets_the_request(monkeypatch):
    calls = []
    monkeypatch.setattr(ka, "_windows_set", lambda flags: calls.append(flags) or True)
    with ka.keep_awake("win32") as active:
        assert active is True
        assert calls == [ka.ES_CONTINUOUS | ka.ES_SYSTEM_REQUIRED]
    assert calls[-1] == ka.ES_CONTINUOUS


def test_windows_reset_runs_when_the_job_raises(monkeypatch):
    calls = []
    monkeypatch.setattr(ka, "_windows_set", lambda flags: calls.append(flags) or True)
    with pytest.raises(RuntimeError):
        with ka.keep_awake("win32"):
            raise RuntimeError("job failed")
    assert calls[-1] == ka.ES_CONTINUOUS


@pytest.mark.parametrize("recover", [True, False])
def test_windows_failed_reset_gets_one_retry_on_the_owner_thread(monkeypatch, recover, caplog):
    calls = []
    owner = threading.get_ident()

    def request(flags):
        calls.append((threading.get_ident(), flags))
        return len(calls) == 1 or (recover and len(calls) == 3)

    monkeypatch.setattr(ka, "_windows_set", request)
    with pytest.raises(ValueError, match="original error"):
        with ka.keep_awake("win32") as active:
            assert active
            raise ValueError("original error")
    assert calls == [(owner, ka.ES_CONTINUOUS | ka.ES_SYSTEM_REQUIRED),
                     (owner, ka.ES_CONTINUOUS), (owner, ka.ES_CONTINUOUS)]
    assert ("Could not reset the sleep request" in caplog.text) == (not recover)


def test_a_failing_request_never_stops_the_job(monkeypatch):
    def boom(flags):
        raise OSError("no kernel32")

    monkeypatch.setattr(ka, "_windows_set", boom)
    ran = []
    with ka.keep_awake("win32") as active:
        ran.append(1)
    assert active is False and ran == [1]


def test_macos_runs_caffeinate_for_this_process_and_stops_it(monkeypatch):
    started = []

    class FakeProc:
        terminated = False

        def __init__(self, args, **kw):
            started.append(args)

        def terminate(self):
            FakeProc.terminated = True

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(ka.os.path, "exists", lambda p: p == ka.CAFFEINATE)
    monkeypatch.setattr(ka.subprocess, "Popen", FakeProc)
    with ka.keep_awake("darwin") as active:
        assert active is True
        assert FakeProc.terminated is False
    assert started == [[ka.CAFFEINATE, "-i", "-w", str(ka.os.getpid())]]
    assert FakeProc.terminated is True


@pytest.mark.parametrize("platform", ["linux", "freebsd"])
def test_missing_linux_helper_and_other_systems_do_nothing(monkeypatch, platform):
    monkeypatch.setattr(ka.os.path, "exists", lambda p: False)
    monkeypatch.setattr(ka.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("must not start anything"))
    with ka.keep_awake(platform) as active:
        assert active is False


@pytest.mark.parametrize("usage, options", [
    (b"--what=WHAT --mode=MODE", []),  # systemd 256 and earlier
    (b"--what=WHAT --mode=MODE --no-ask-password", ["--no-ask-password"]),
    (b"", ["--no-ask-password"]),  # unknown helper: never risk prompting
])
def test_linux_idle_only_and_pipe_lifetime(monkeypatch, usage, options):
    from io import BytesIO

    class Helper:
        stdin = BytesIO()
        stdout = BytesIO(b"x")
        reaped = False

        def wait(self, timeout):
            assert self.stdin.closed
            self.reaped = True

    proc = Helper()
    calls = []
    monkeypatch.setattr(ka, "_linux_options", ka._linux_options.__wrapped__)
    monkeypatch.setattr(ka.subprocess, "run", lambda args, **kw: SimpleNamespace(stdout=usage))
    monkeypatch.setattr(ka.os.path, "exists", lambda p: True)
    monkeypatch.setattr(ka.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)) or proc)
    monkeypatch.setattr(ka.select, "select", lambda *args: ([proc.stdout], [], []))
    with pytest.raises(ValueError):
        with ka.keep_awake("linux") as active:
            assert active and not proc.stdin.closed
            assert calls[0][0] == [ka.INHIBIT, "--what=idle", *options, "/bin/cat"]
            assert calls[0][1]["stdin"] == ka.subprocess.PIPE
            raise ValueError("interrupted")
    assert proc.reaped and proc.stdout.closed


@pytest.mark.parametrize("ready", [True, False])
def test_denied_or_unresponsive_linux_helper_is_reaped_before_work(monkeypatch, ready):
    from io import BytesIO

    events = []
    monkeypatch.setattr(ka, "_linux_options", lambda: ("--no-ask-password",))
    proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(),
                           wait=lambda timeout: events.append("reaped"))
    monkeypatch.setattr(ka.os.path, "exists", lambda path: True)
    monkeypatch.setattr(ka.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(ka.select, "select", lambda *a: ([proc.stdout] if ready else [], [], []))
    with ka.keep_awake("linux") as active:
        assert not active
        assert proc.stdin.closed and proc.stdout.closed
        assert events == ["reaped"]
    assert events == ["reaped"]


def test_interrupt_while_waiting_for_linux_grant_releases_helper(monkeypatch):
    from io import BytesIO

    reaped = []
    proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(),
                           wait=lambda timeout: reaped.append(True))
    monkeypatch.setattr(ka.os.path, "exists", lambda path: True)
    monkeypatch.setattr(ka, "_linux_options", lambda: ())
    monkeypatch.setattr(ka.subprocess, "Popen", lambda *a, **kw: proc)

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(ka.select, "select", interrupt)
    with pytest.raises(KeyboardInterrupt):
        with ka.keep_awake("linux"):
            pytest.fail("an interrupt should propagate")
    assert proc.stdin.closed and proc.stdout.closed and reaped == [True]


@pytest.mark.parametrize("settings, enabled", [
    ({}, True), ({"prevent_idle_sleep": 1}, True), ({"prevent_idle_sleep": "off"}, False),
    ({"prevent_idle_sleep": []}, False), (None, False),
])
def test_local_sleep_preference_on_each_job(monkeypatch, ownership, settings, enabled):
    monkeypatch.setattr(config, "read_local_config_for_switches", lambda: settings)
    with ka.keep_awake() as active:
        assert active is enabled
    assert len(ownership) == (2 if enabled else 0)


def test_disabled_then_reenabled_in_same_worker(monkeypatch):
    settings = {"prevent_idle_sleep": False}
    monkeypatch.setattr(config, "read_local_config_for_switches", lambda: settings)
    calls = []
    monkeypatch.setattr(ka, "_windows_set", lambda flags: calls.append(flags) or True)
    with ka.keep_awake("win32") as active:
        assert not active
        ka.set_job_paused(True)
        ka.set_job_paused(False)
    assert not calls
    settings.clear()
    with ka.keep_awake("win32") as active:
        assert active
    assert calls == [ka.ES_CONTINUOUS | ka.ES_SYSTEM_REQUIRED, ka.ES_CONTINUOUS]


def test_transcription_pause_releases_then_resumes_on_job_thread(ownership, monkeypatch):
    from core import transcriber

    task = SimpleNamespace(paused=True, cancelled=False)
    meter = SimpleNamespace(pause=lambda: None, resume=lambda: None)

    def wait(seconds):
        assert [event for event, _ in ownership] == ["start", "end"]
        task.paused = False

    monkeypatch.setattr(transcriber, "time", SimpleNamespace(sleep=wait))
    with ka.keep_awake():
        transcriber._wait_while_paused(task, meter)
        assert [event for event, _ in ownership] == ["start", "end", "start"]
    assert [event for event, _ in ownership] == ["start", "end", "start", "end"]


@pytest.mark.parametrize("clear_pause", [False, True])
def test_cancel_during_decode_pause_never_restarts_a_helper(ownership, monkeypatch, clear_pause):
    from core import transcriber

    task = SimpleNamespace(paused=True, cancelled=False)
    meter = SimpleNamespace(pause=lambda: None, resume=lambda: None)

    def cancel(seconds):
        assert [event for event, _ in ownership] == ["start", "end"]
        task.cancelled = True
        if clear_pause:
            task.paused = False

    monkeypatch.setattr(transcriber, "time", SimpleNamespace(sleep=cancel))
    with ka.keep_awake():
        transcriber._wait_while_paused(task, meter)
        assert task.cancelled and not transcriber._task_paused(task)
    assert [event for event, _ in ownership] == ["start", "end"]


def test_cancel_during_pause_does_not_leave_a_request(ownership):
    with ka.keep_awake():
        ka.set_job_paused(True)
        ka.set_job_paused(True)
    assert [event for event, _ in ownership] == ["start", "end"]
    with ka.keep_awake() as active:
        assert active
    assert [event for event, _ in ownership] == ["start", "end", "start", "end"]


def test_nested_calls_and_other_threads_release_only_their_own_request(monkeypatch):
    calls = []
    monkeypatch.setattr(ka, "_windows_set", lambda flags: calls.append(
        (threading.get_ident(), flags)) or True)

    @ka.keep_awake("win32")
    def nested():
        pass

    with ka.keep_awake("win32"):
        nested()
        assert len(calls) == 1
        thread = threading.Thread(target=nested)
        thread.start()
        thread.join(timeout=HANG_TIMEOUT)
        assert len(calls) == 3
    main, other = calls[0][0], calls[1][0]
    assert main != other
    on = ka.ES_CONTINUOUS | ka.ES_SYSTEM_REQUIRED
    assert calls == [(main, on), (other, on), (other, ka.ES_CONTINUOUS), (main, ka.ES_CONTINUOUS)]


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows API")
def test_real_windows_call_succeeds():
    with ka.keep_awake() as active:
        assert active is True

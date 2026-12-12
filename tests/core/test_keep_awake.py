"""core/keep_awake.py: no idle sleep while a transcription runs, never a crash."""
from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from core import keep_awake as ka
from core import config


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
def test_device_error_releases_on_capture_thread(mode, ownership, monkeypatch, tmp_path):
    from core import recorder

    monkeypatch.setattr(recorder, "mic_available", lambda: True)
    monkeypatch.setattr(recorder, "loopback_available", lambda: True)
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        query_devices=lambda *a, **kw: dict(index=0, hostapi=0, max_input_channels=1),
        query_hostapis=lambda i: dict(name="MME")))
    rec = recorder.Recorder(str(tmp_path / "test.wav"), mode=mode)
    rec._capture_stalled = True

    def fail():
        ownership.append(("capture", threading.get_ident()))
        rec.last_error = "lost device"

    monkeypatch.setattr(rec, f"_{mode}_loop", fail)
    rec.start()
    rec.stop()
    assert not rec.gap_detected
    tid = rec._thread.ident
    assert tid != threading.get_ident()
    assert ownership == [("start", tid), ("capture", tid), ("end", tid)]


def test_live_keeps_request_until_tail_finishes(ownership, tmp_path):
    from core import live

    session = live.LiveSession(lambda path: "", str(tmp_path))
    session._consume_one = lambda item: ownership.append(("tail", threading.get_ident()))
    session._chunks.put((1, b"audio", 0, 16000))
    session._capture_done.set()
    session._put_sentinel()
    session._consume()
    assert [event for event, _ in ownership] == ["start", "tail", "end"]


def test_live_setup_error_never_leaves_a_waiting_consumer(ownership, tmp_path, monkeypatch):
    from core import live

    def broken(**kwargs):
        raise RuntimeError("device setup")

    monkeypatch.setattr(live._rec, "Recorder", broken)
    session = live.LiveSession(lambda path: "", str(tmp_path))
    with pytest.raises(RuntimeError, match="device setup"):
        session.start()
    assert session._consumer is None and not ownership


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
    assert session.wait_drained(timeout=2)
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


def test_server_job_releases_on_early_return(ownership):
    from core.server.jobs import JobManager

    manager = SimpleNamespace(_set_status=lambda job, status: None)
    JobManager._run_one(manager, SimpleNamespace(kind="file", cancelled=True))
    assert [event for event, _ in ownership] == ["start", "end"]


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
    label = SimpleNamespace(winfo_manager=lambda: bool(shown), grid=lambda **kw: shown.append(kw))
    session = SimpleNamespace(gap_detected=True, capture_error=lambda: "", input_signal_state=lambda: "ok")
    app = SimpleNamespace(live_session=session, live_gap_label=label)
    live_tab._check_health(app)
    live_tab._check_health(app)
    assert len(shown) == 1 and app.live_session is session


def test_voice_sample_with_gap_is_still_validated(monkeypatch):
    from app.widgets import voice_clone_tab as tab

    events = []
    rec = SimpleNamespace(stop=lambda: "take.wav", is_running=lambda: False, gap_detected=True)
    app = SimpleNamespace(vc_recorder=rec, vc_gap_label=SimpleNamespace(
        grid=lambda **kw: events.append("warning")))
    monkeypatch.setattr(tab, "_sync_lock", lambda app: None)
    monkeypatch.setattr(tab, "_validate_and_add_sample", lambda app, path: events.append(path))
    tab._finish_recording(app)
    assert events == ["warning", "take.wav"]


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


def test_linux_idle_only_and_pipe_lifetime(monkeypatch):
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
    monkeypatch.setattr(ka.os.path, "exists", lambda p: True)
    monkeypatch.setattr(ka.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)) or proc)
    monkeypatch.setattr(ka.select, "select", lambda *args: ([proc.stdout], [], []))
    with pytest.raises(ValueError):
        with ka.keep_awake("linux") as active:
            assert active and not proc.stdin.closed
            assert calls[0][0] == [ka.INHIBIT, "--what=idle", "--no-ask-password", "/bin/cat"]
            assert calls[0][1]["stdin"] == ka.subprocess.PIPE
            raise ValueError("interrupted")
    assert proc.reaped and proc.stdout.closed


@pytest.mark.parametrize("ready", [True, False])
def test_denied_or_unresponsive_linux_helper_is_reaped_before_work(monkeypatch, ready):
    from io import BytesIO

    events = []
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
        thread.join(timeout=2)
        assert len(calls) == 3
    main, other = calls[0][0], calls[1][0]
    assert main != other
    on = ka.ES_CONTINUOUS | ka.ES_SYSTEM_REQUIRED
    assert calls == [(main, on), (other, on), (other, ka.ES_CONTINUOUS), (main, ka.ES_CONTINUOUS)]


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows API")
def test_real_windows_call_succeeds():
    with ka.keep_awake() as active:
        assert active is True

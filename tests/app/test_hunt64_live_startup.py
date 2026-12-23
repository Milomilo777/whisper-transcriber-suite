"""Stop must work on both sides of the Live worker-to-window handoff."""
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import live_service
from app.widgets import live_tab
from core import live


@pytest.mark.parametrize("launch_error", [True, False])
def test_download_restores_start_if_launch_or_delivery_fails(monkeypatch, launch_error):
    app = SimpleNamespace(app_config={}, live_model_dl_btn=Mock(), live_model_dl_var=Mock(),
                          live_start_btn=Mock(), after=Mock(), log=Mock(), post_to_main=Mock())
    monkeypatch.setattr(live_tab, "_selected_live_value", lambda app: "tiny")
    monkeypatch.setattr(live_tab, "_rebuild_model_menu", Mock())
    monkeypatch.setattr(live_tab, "_refresh_model_status", Mock())
    monkeypatch.setattr(live_tab, "show_error", Mock())
    monkeypatch.setattr("core.model_manager.ensure_model", Mock())

    def launch(thread):
        if launch_error:
            raise RuntimeError("out of threads")
        thread.run()

    monkeypatch.setattr(threading.Thread, "start", launch)
    live_tab._download_live_model(app)
    if not launch_error:
        app.after.call_args.args[1]()
        app.post_to_main.call_args.args[0]()
    assert not app._live_model_downloading
    app.live_start_btn.configure.assert_called_with(state="normal")
    live_tab._rebuild_model_menu.assert_called_once()


def test_stop_during_microphone_discovery_skips_stream(tmp_path, monkeypatch):
    import sys
    from core import recorder

    startup = live_tab._LiveStartup()
    app = SimpleNamespace(live_session=None, live_transcriber=None, _live_startup=startup,
                          live_stop_btn=Mock(), live_status_var=Mock())

    def query(*args, **kwargs):
        live_tab._stop(app)
        return {"index": 1}

    sd = SimpleNamespace(query_devices=query, RawInputStream=Mock())
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    monkeypatch.setattr(recorder, "mic_available", lambda: True)
    monkeypatch.setattr(recorder, "_check_mic_host", lambda *a: None)
    rec = recorder.Recorder(str(tmp_path / "capture.wav"), startup_cancel=startup.cancel)
    with pytest.raises(recorder.RecorderUnavailable, match="cancelled"):
        rec.start()
    sd.RawInputStream.assert_not_called()
    assert not rec.is_running()


@pytest.fixture
def starting(tmp_path, monkeypatch):
    app = SimpleNamespace(
        _closing=False, _main_thread_calls=queue.Queue(maxsize=2000),
        entry_file="gui.py", app_config={"download_folder": str(tmp_path)}, log=Mock(), after=Mock(),
        live_session=None, live_transcriber=None, live_lines=[], live_text=Mock(),
        live_lang_var=SimpleNamespace(get=lambda: "English"),
        live_device_var=SimpleNamespace(get=lambda: "default"),
        live_keep_var=SimpleNamespace(get=lambda: True),
        live_stop_btn=Mock(), live_status_var=Mock(),
    )
    app.post_to_main = lambda fn: App.post_to_main(app, fn)
    app._drain_main_calls = lambda: App._drain_main_calls(app)
    worker = Mock()
    worker.transcribe_chunk.return_value = "words recorded after cancellation"
    capture = Mock()
    capture.is_running.return_value = False
    capture.last_error = None
    pending_audio = []

    def recorder(output_path, on_frames, **kwargs):
        def deliver():
            pcm = b"\x00\x20" * 16000
            live.write_wav(output_path, pcm, 16000)
            on_frames(pcm, 16000)

        def start():
            capture.is_running.return_value = True
            pending_audio.append(deliver)

        capture.start.side_effect = start
        capture.stop.side_effect = lambda: setattr(capture.is_running, "return_value", False)
        return capture

    monkeypatch.setattr(live._rec, "Recorder", recorder)
    monkeypatch.setattr(live, "session_work_dir", lambda: str(tmp_path / "session"))
    monkeypatch.setattr(live_service, "LiveTranscriber", lambda *a, **kw: worker)
    monkeypatch.setattr(live_tab, "_prepare_live_model", lambda *a: "tiny")
    monkeypatch.setattr(live_tab, "_report_leftover_sessions", lambda app: None)
    monkeypatch.setattr(live_tab, "_set_running", lambda *a: None)

    # Run each tab worker at a controlled point. Leave the real Live consumer alone.
    background = []
    real_start = threading.Thread.start

    def schedule(thread):
        if thread.name in {"live-start", "live-stop", "live-start-cancel"}:
            background.append(thread.run)
        else:
            real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", schedule)

    def pump():
        while background or not app._main_thread_calls.empty():
            if background:
                background.pop(0)()
            # The device has a second to record before Tk gets its next turn.
            if pending_audio and capture.is_running():
                pending_audio.pop(0)()
            app._drain_main_calls()

    live_tab._start_session(app, "mic")
    try:
        yield app, worker, capture, pump
    finally:
        app._live_exit_discard = True
        live_tab.stop_live_session(app)


@pytest.mark.parametrize("timer_first", [False, True])
def test_stop_after_full_callback_queue(starting, timer_first):
    app, worker, capture, pump = starting

    def busy_ui():
        for _ in range(app._main_thread_calls.maxsize):
            App.log_threadsafe(app, "background progress")

    worker.wait_ready.side_effect = busy_ui
    startup_timer = app.after.call_args.args[1]
    pump()
    worker.wait_ready.assert_called_once()
    if timer_first:
        startup_timer()
        assert app.live_session is not None
    if capture.is_running():
        live_tab._stop(app)
    pump()
    assert not capture.is_running(), "Stop lost the unpublished capture session"
    assert app.live_session is None and app._live_startup is None


def test_decoder_lost_after_ready_does_not_open_capture(starting, monkeypatch):
    app, worker, capture, pump = starting
    monkeypatch.setattr(live_tab, "show_error", Mock())
    worker.is_running.return_value = False
    pump()
    capture.start.assert_not_called()
    worker.stop.assert_called_once()
    assert app.live_session is None


def test_stop_while_loading_never_opens_capture(starting, tmp_path):
    app, worker, capture, pump = starting
    worker.wait_ready.side_effect = lambda: live_tab._stop(app)
    pump()
    worker.wait_ready.assert_called_once()
    recorded = (tmp_path / "session/live-session.wav").exists()
    assert (capture.start.call_count, recorded, worker.transcribe_chunk.call_count,
            app.live_lines) == (0, False, 0, [])
    worker.stop.assert_called_once()
    assert app._live_startup is None and not app._live_cancel_pending


def test_live_start_launch_failure_releases_the_timer(starting, monkeypatch):
    app, worker, capture, pump = starting
    live_tab._stop(app)
    pump()
    app.after.reset_mock()
    error = Mock()
    monkeypatch.setattr(live_tab, "show_error", error)
    monkeypatch.setattr(threading.Thread, "start", Mock(side_effect=RuntimeError("no threads")))
    live_tab._start_session(app, "mic")
    assert app._live_startup is None and not capture.is_running()
    error.assert_called_once()
    app.after.assert_not_called()

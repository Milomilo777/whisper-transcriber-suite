"""Stop still owns the live recorder if its background worker cannot start."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import live_tab
from core import live, recorder


def test_stop_thread_failure_does_not_leave_capture_running(tmp_path, monkeypatch):
    take = str(tmp_path / "run" / "live-session.wav")
    session = live.LiveSession(lambda path: "", str(tmp_path / "run"))
    mic = recorder.Recorder(take, on_frames=session._on_frames)
    mic._thread = SimpleNamespace(is_alive=lambda: not mic._stop_event.is_set())
    session._recorder = mic
    session.recording_path = take
    posted = []
    app = SimpleNamespace(
        app_config={"download_folder": str(tmp_path)},
        live_session=session, live_transcriber=Mock(), live_stop_btn=Mock(),
        live_status_var=Mock(), live_keep_var=SimpleNamespace(get=lambda: True),
        live_lines=[], post_to_main=posted.append, log=Mock(), after=Mock(),
    )
    monkeypatch.setattr(live_tab, "show_error", Mock())
    monkeypatch.setattr(live_tab, "_set_running", lambda *a: None)
    original = threading.Thread.start
    failed = []

    def start(thread):
        if thread.name == "live-stop" and not failed:
            failed.append(True)
            raise RuntimeError("can't start new thread")
        if thread.name in {"live-stop", "live-discard"}:
            thread.run()
        else:
            original(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    try:
        live_tab._stop(app)
    except RuntimeError as exc:
        assert "can't start new thread" in str(exc)
    assert failed
    assert mic._stop_event.is_set(), "Stop must reach capture on the first press"
    if session.is_running():
        app._live_stop_at = 0.0
        monkeypatch.setattr(live_tab, "_STOP_DEBOUNCE_S", 0.0)
        live_tab._stop(app)
    for callback in posted:
        callback()
    assert not session.is_running(), "The recorder never received Stop"
    assert app.live_session is None

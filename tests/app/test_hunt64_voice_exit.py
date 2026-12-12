"""The app's exit confirmation should cover running speech synthesis."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from app import app as desktop


def test_decline_exit_keeps_one_pass_voice_job_running(monkeypatch):
    worker = Mock()
    worker.is_running.return_value = True
    cancel = threading.Event()
    app = SimpleNamespace(
        _closing=False, _exit_from_tray=False, _exit_prompt_open=False,
        queue=[], download_queue=[], app_config={}, tray=None, _folder_watcher=None,
        _save_window_geometry=Mock(), withdraw=Mock(), destroy=Mock(),
        transcription_service=Mock(), _shutdown_server_on_exit=Mock(),
        vc_busy=True, vc_planning=False, vc_confirm_open=False,
        vc_plan=SimpleNamespace(engine="omnivoice", text="Read this. " * 350,
                                settings={"mode": "design"}, job=None),
        vc_worker=worker, vc_cancel_event=cancel,
    )
    prompt = Mock(return_value=False)
    monkeypatch.setattr(desktop.messagebox, "askyesno", prompt)
    monkeypatch.setattr(desktop, "confirm_unsaved_viewers_before_exit", lambda *a, **k: True)
    monkeypatch.setattr(desktop, "live_save_before_exit", lambda owner: True)
    monkeypatch.setattr(desktop, "_dirty_viewers_now", lambda: [])
    for name in ("_finish_viewer_exports", "stop_live_session", "_stop_installs_on_exit",
                 "_record_exit_interruptions"):
        monkeypatch.setattr(desktop, name, Mock())
    from core import burn_subs
    monkeypatch.setattr(burn_subs, "abandon_active_burns", Mock())

    desktop.App.on_exit(app)
    prompt.assert_called_once()
    assert not app._closing and not app._exit_prompt_open
    assert not cancel.is_set()
    worker.stop.assert_not_called()
    app.destroy.assert_not_called()

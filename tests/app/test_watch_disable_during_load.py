"""Switching off the watcher must exclude subsequent replacements."""

from unittest.mock import Mock

from app.app import App
from app.dialogs import advanced
from tests.app.test_file_input import _watch_app
from tests.core.test_advanced_simplified import _V, _base_cfg, _fake_dialog


def test_new_recording_after_disable_is_not_enqueued(tmp_path, monkeypatch):
    ready = []
    app, timer = _watch_app(ready)
    app.app_config = dict(_base_cfg(), watched_folder=str(tmp_path), watched_folder_enabled=True)
    app._enqueue_watched_file = App._enqueue_watched_file.__get__(app)
    app._restart_watched_folder = App._restart_watched_folder.__get__(app)
    observer = app._folder_watcher = Mock()
    recording = tmp_path / "current.wav"
    recording.write_bytes(b"first")
    app._enqueue_watched_file(str(recording))
    timer.run_all()
    assert len(ready) == 1 and not app.queue

    monkeypatch.setattr(advanced, "save_config", lambda cfg: None)
    dialog = _fake_dialog(
        app, _watched_folder=_V(str(tmp_path)), _watched_folder_enabled=_V(False),
    )
    advanced.AdvancedDialog._save_and_close(dialog)
    observer.stop.assert_called_once_with()
    assert app.app_config["watched_folder_enabled"] is False

    recording.unlink()
    recording.write_bytes(b"a different recording")
    ready.pop()()
    timer.run_all()
    for callback in list(ready):
        callback()
    assert not app.queue

"""A pending model callback must respect disabling the watched folder."""

from unittest.mock import Mock

from app.app import App
from tests.app.test_file_input import _watch_app


def test_file_replaced_after_disabling_watcher_is_not_queued(tmp_path):
    ready = []
    app, timer = _watch_app(ready)
    app.app_config = {"watched_folder_enabled": True, "watched_folder": str(tmp_path)}
    observer = app._folder_watcher = Mock()
    app._enqueue_watched_file = lambda path: App._enqueue_watched_file(app, path)
    path = tmp_path / "take.wav"
    path.write_bytes(b"first")
    app._enqueue_watched_file(str(path))
    timer.run_all()
    assert len(ready) == 1

    app.app_config["watched_folder_enabled"] = False
    App._restart_watched_folder(app)
    observer.stop.assert_called_once()
    assert not app._watched_pending
    path.unlink()
    path.write_bytes(b"another recording")
    ready.pop()()
    timer.run_all()
    for callback in ready:
        callback()

    assert app.queue == []
    assert not ready

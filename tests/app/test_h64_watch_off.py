"""Events queued under a former watch cannot authorize processing new content."""

from queue import Queue
from unittest.mock import Mock

import pytest

from app import app as main


@pytest.mark.parametrize("stage", ["before_drain", "stability", "loading_model"])
def test_file_replaced_after_watching_stops_is_not_queued(tmp_path, monkeypatch, stage):
    watcher = Mock()
    monkeypatch.setattr(main, "FolderWatcher", watcher)
    app = main.App.__new__(main.App)
    app.app_config = {"watched_folder": str(tmp_path), "watched_folder_enabled": True}
    app._folder_watcher = None
    app._closing = False
    app.queue = []
    app._watched_path_queue = Queue()
    app._watched_after_ids = {}
    app._watched_pending = set()
    app.log = app.refresh = app._warn_english_only = Mock()
    pending = []
    app.after = lambda ms, fn: pending.append(fn) if ms == main._WATCH_CHECK_MS else None
    app.after_cancel = Mock()
    app._when_worker_ready = lambda ready, **kw: pending.append(ready)
    app._restart_watched_folder()
    path = tmp_path / "take.wav"
    path.write_bytes(b"first")
    watcher.call_args.args[1](str(path))
    if stage != "before_drain":
        app._drain_watched_paths()
    if stage == "loading_model":
        for _ in range(main._WATCH_STABLE_CHECKS):
            pending.pop(0)()
        assert app._watched_pending

    app.app_config["watched_folder_enabled"] = False
    app._restart_watched_folder()
    watcher.return_value.stop.assert_called_once()
    watcher.call_args.args[1](str(path))  # a last event from the stopped observer
    path.write_bytes(b"new recording created only after disabling the watcher")
    app._drain_watched_paths()
    for _ in range(10):
        if not pending:
            break
        pending.pop(0)()
    assert not app.queue


def test_the_window_says_that_files_of_another_folder_wait(tmp_path, monkeypatch):
    watcher = Mock()
    monkeypatch.setattr(main, "FolderWatcher", watcher)
    app = main.App.__new__(main.App)
    app.app_config = {"watched_folder": str(tmp_path), "watched_folder_enabled": True}
    app._folder_watcher = None
    posted, app.log = [], Mock()
    app.post_to_main = posted.append
    app._restart_watched_folder()
    app.log.reset_mock()
    watcher.call_args.kwargs["on_replaced"](5)
    app.log.assert_not_called()  # the watcher's own thread never touches the window
    posted.pop()()
    line = app.log.call_args.args[0]
    assert line.person == "The files already in the watched folder are not transcribed automatically."
    assert "5 media file(s)" in line and line.kind == "problem"

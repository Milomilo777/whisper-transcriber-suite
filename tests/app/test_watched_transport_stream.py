"""Classify a watched .ts file once it has content."""

import pytest

from app.app import App
from core import watcher
from tests.app.test_file_input import _watch_app
from tests.core.test_watcher import _Event, _install_fake_watchdog


@pytest.mark.parametrize("payload, media", [
    (b"export const n = 1", False),
    (b"\x47" + bytes(187), True),
])
def test_empty_ts_at_creation_is_checked_when_stable(tmp_path, monkeypatch, payload, media):
    ready = []
    app, timer = _watch_app(ready)
    app._enqueue_watched_file = lambda path: App._enqueue_watched_file(app, path)
    observers = _install_fake_watchdog(monkeypatch, watcher)
    watch = watcher.FolderWatcher(str(tmp_path), app._enqueue_watched_file)
    path = tmp_path / "notes.ts"
    watch.start()
    try:
        path.touch()
        observers[-1].handler.on_created(_Event(src_path=str(path)))
        path.write_bytes(payload)
        assert watcher.is_media_file(str(path)) is media
        timer.run_all()
        assert len(ready) == int(media)
        for callback in ready:
            callback()
        assert [task.file_path for task in app.queue] == ([str(path)] if media else [])
    finally:
        watch.stop()

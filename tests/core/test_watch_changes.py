import os
import time

from core import watcher
from tests.core.test_hunt70_settings_watch_return import _Watch, _wait
from tests.app.test_file_input import _watch_app
from app.app import App


def test_changed_file(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher, "_FOLDER_CHECK_SECONDS", .1)
    path = tmp_path / "می‌روم.wav"
    path.write_bytes(b"old")
    with _Watch(tmp_path) as watch:
        os.utime(path, (100, 100))
        time.sleep(2.5)
        assert not watch.got
        path.write_bytes(b"longer")
        assert _wait(lambda: watch.got)
        other = tmp_path / "new.tmp"
        other.write_bytes(b"second")
        other.replace(path)
        assert _wait(lambda: len(watch.got) == 2)
        time.sleep(2.5)
        assert watch.got == [path.name] * 2


def test_growth_during_job(tmp_path):
    path = tmp_path / "中文.wav"
    ready = []
    app, timer = _watch_app(ready)
    path.write_bytes(b"first")
    App._enqueue_watched_file(app, str(path))
    timer.run_all()
    ready.pop()()
    path.write_bytes(b"second")
    App._enqueue_watched_file(app, str(path))
    for _ in range(3):
        timer.pending.pop(next(iter(timer.pending)))()
    assert not ready
    app.queue[0].status = "finished"
    timer.run_all()
    ready.pop()()
    app.queue[-1].status = "finished"
    os.utime(path, (100, 100))
    App._enqueue_watched_file(app, str(path))
    timer.run_all()
    assert not ready and len(app.queue) == 2


def test_replacement_while_loading(tmp_path):
    path = tmp_path / "录音.wav"
    path.write_bytes(b"first")
    ready = []
    app, timer = _watch_app(ready)
    app._enqueue_watched_file = lambda p: App._enqueue_watched_file(app, p)
    app._enqueue_watched_file(str(path))
    timer.run_all()
    other = tmp_path / "new.tmp"
    other.write_bytes(b"other")
    os.utime(other, ns=(0, path.stat().st_mtime_ns))
    other.replace(path)
    ready.pop()()
    assert not app.queue and timer.pending
    timer.run_all()
    ready.pop()()
    assert len(app.queue) == 1


def test_creation_does_not_mask_replacement():
    once = watcher._Once()
    assert once.first("音.wav", "event", (3, 10))
    once.next_round()
    assert not once.first("音.wav", "listing", (3, 10))
    assert once.first("音.wav", "listing", (3, 11))

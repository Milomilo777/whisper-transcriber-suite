import os
import time

from core import watcher
from tests.core.test_hunt70_settings_watch_return import _Watch, _wait


def test_vacant_names_are_new(tmp_path, monkeypatch):
    from watchdog.observers import Observer

    monkeypatch.setattr(Observer, "start", lambda self: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(watcher, "_FOLDER_CHECK_SECONDS", .05)
    paths = [tmp_path / name for name in ("می‌روم.wav", "中文.wav", "take.wav")]
    for p in paths:
        p.write_bytes(b"a")
        os.utime(p, (1700000000, 1700000000))
    with _Watch(tmp_path) as watch:
        for p in paths:
            p.unlink()
        time.sleep(.4)
        for p, delta in zip(paths, (0, 900, 3600)):
            p.write_bytes(b"b")
            stamp = 1700000000 + delta
            os.utime(p, (stamp, stamp))
        assert _wait(lambda: len(watch.got) == 3, 2)
        assert sorted(watch.got) == sorted(p.name for p in paths)

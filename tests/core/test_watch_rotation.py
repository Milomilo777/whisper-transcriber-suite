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


def test_failed_stat_is_not_a_vacancy(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock

    entry = Mock()
    entry.name = "take.wav"
    entry.stat.side_effect = PermissionError
    monkeypatch.setattr(os, "scandir", lambda _: nullcontext([entry]))
    previous = {"take.wav": (1, 2)}
    versions = {}
    watcher._listing(".", versions, previous)
    assert versions == previous


def test_vacancy_releases_taken_signature(tmp_path, monkeypatch):
    from app import app as main
    from tests.app.test_file_input import _watch_app

    app, timer = _watch_app([])
    app._folder_watcher = None
    app.app_config.update(watched_folder_enabled=True, watched_folder=str(tmp_path))
    monkeypatch.setattr(watcher.FolderWatcher, "start", lambda self: None)
    main.App._restart_watched_folder(app)
    path = os.path.normcase(str(tmp_path / "take.wav"))
    app._watched_taken[path] = (10, 0)
    app._folder_watcher.on_vacant(path)
    main.App._drain_watched_paths(app)
    assert path not in app._watched_taken


def test_reused_name_waits_for_active_job(tmp_path, monkeypatch):
    from app import app as main
    from tests.app.test_file_input import _watch_app

    ready = []
    app, timer = _watch_app(ready)
    app._folder_watcher = None
    app.app_config.update(watched_folder_enabled=True, watched_folder=str(tmp_path))
    monkeypatch.setattr(watcher.FolderWatcher, "start", lambda self: None)
    main.App._restart_watched_folder(app)
    path = tmp_path / "take.wav"
    path.write_bytes(b"a")
    main.App._enqueue_watched_file(app, str(path))
    timer.run_all()
    ready.pop()()
    app._folder_watcher.on_vacant(str(path))
    main.App._drain_watched_paths(app)
    timer.pending.clear()
    path.write_bytes(b"b")
    main.App._enqueue_watched_file(app, str(path))
    for _ in range(3):
        if timer.pending:
            timer.pending.pop(next(iter(timer.pending)))()
    assert not ready
    app.queue[0].status = "finished"
    timer.run_all()
    ready.pop()()
    assert len(app.queue) == 2


def test_vacancy_ends_event_deduplication():
    once = watcher._Once()
    assert once.first("a.wav", "event", (1, 0))
    assert not once.first("a.wav", "listing", (1, 0))
    once.forget("a.wav")
    assert once.first("a.wav", "listing", (1, 0))


def test_unreadable_second_poll_retries_and_preserves_reconnect(monkeypatch):
    from unittest.mock import Mock

    steps = iter([0, 1, 2, 3, 4, 5, 6])
    stopped = Mock()
    stopped.is_set.return_value = False
    stopped.wait.side_effect = lambda _: (current := next(steps, None)) is None or tick(current)
    reports = []
    folder = watcher.FolderWatcher(".", reports.append)
    identity = (1, 1)

    def tick(i):
        stopped.index = i
        return False

    def listing(folder, versions, previous):
        if stopped.index == 0:
            return set()
        versions["a.wav"] = (1, 2)
        return set() if stopped.index in (2, 4) else {("a.wav", 1, 100)}

    monkeypatch.setattr(watcher, "_listing", listing)
    monkeypatch.setattr(watcher, "_folder_identity", lambda _: None if stopped.index == 5 else identity)
    monkeypatch.setattr(watcher, "_volume_key", lambda key: key)
    folder._follow_folder(Mock(side_effect=OSError), lambda _: reports.append(stopped.index),
                          identity, stopped, watcher._Once())
    assert reports == [3]


def test_consecutive_replacements_skip_each_inventory(tmp_path):
    from unittest.mock import Mock

    root = tmp_path / "in"
    root.mkdir()
    reports, notices = [], []

    def polls():
        yield False
        for name in ("می‌روم", "中文", "third"):
            root.rename(tmp_path / name)
            root.mkdir()
            (root / f"{name}.wav").write_bytes(name.encode())
            yield False
        yield False
        (root / "fresh.wav").touch()
        yield False
        yield False
        yield True

    stopped = Mock()
    stopped.is_set.return_value = False
    stopped.wait.side_effect = polls()
    folder = watcher.FolderWatcher(str(root), reports.append, on_replaced=notices.append)
    folder._follow_folder(Mock(side_effect=OSError), reports.append, watcher._folder_identity(str(root)),
                          stopped, watcher._Once())
    assert reports == [str(root / "fresh.wav")]
    assert notices == [1, 1, 1]


def test_a_share_that_renumbers_between_looks_still_reports_new_files(tmp_path, monkeypatch):
    from unittest.mock import Mock

    reports, look = [], [0]

    def polls():
        for index in range(9):
            look[0] += 1
            if index == 7:
                (tmp_path / "fresh.wav").touch()
            yield False
        yield True

    stopped = Mock()
    stopped.is_set.return_value = False
    stopped.wait.side_effect = polls()
    # Two looks within one round agree, the next round finds another number.
    monkeypatch.setattr(watcher, "_folder_identity", lambda _: (1, look[0]))
    folder = watcher.FolderWatcher(str(tmp_path), reports.append)
    folder._follow_folder(Mock(side_effect=OSError), reports.append, (1, 0), stopped, watcher._Once())
    assert reports == [str(tmp_path / "fresh.wav")]

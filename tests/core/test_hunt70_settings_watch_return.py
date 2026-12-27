"""A watched folder that disappears (USB stick, network drive) is watched again."""
import os
import shutil
import time

import pytest

from core import watcher as w

pytest.importorskip("watchdog")


def _wait(check, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def _drop_until_seen(folder, got):
    n = 0

    def seen():
        nonlocal n
        if folder.is_dir():
            n += 1
            (folder / f"take{n}.mp3").write_bytes(b"x")
        time.sleep(0.1)
        return bool(got)

    return _wait(seen)


@pytest.mark.parametrize("at_start", [False, True])
def test_folder_that_returns_is_watched_again(tmp_path, monkeypatch, at_start):
    monkeypatch.setattr(w, "_FOLDER_CHECK_SECONDS", 0.1, raising=False)
    folder = tmp_path / "in"
    if not at_start:
        folder.mkdir()
    got: list[str] = []
    lost: list[int] = []
    watcher = w.FolderWatcher(str(folder), got.append, on_lost=lambda: lost.append(1))
    watcher.start()
    try:
        if not at_start:
            assert _drop_until_seen(folder, got)
            shutil.rmtree(folder)
            assert _wait(lambda: bool(lost))
        got.clear()
        os.mkdir(folder)
        assert _drop_until_seen(folder, got)
        assert len(lost) == (0 if at_start else 1)
    finally:
        watcher.stop()
    got.clear()
    time.sleep(0.5)
    (folder / "after-stop.mp3").write_bytes(b"x")
    time.sleep(0.5)
    assert not got


def test_files_recorded_while_the_folder_was_away_are_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "_FOLDER_CHECK_SECONDS", 0.1)
    folder, away = tmp_path / "in", tmp_path / "away"
    folder.mkdir()
    (folder / "old.mp3").write_bytes(b"old")
    got: list[str] = []
    lost: list[int] = []
    watcher = w.FolderWatcher(str(folder), got.append, on_lost=lambda: lost.append(1))
    watcher.start()
    try:
        time.sleep(0.5)
        (folder / "seen.mp3").write_bytes(b"seen")
        (folder / "again.mp3").write_bytes(b"one")
        assert _wait(lambda: len(got) >= 2)
        time.sleep(0.5)
        os.rename(folder, away)  # the stick is pulled
        assert _wait(lambda: bool(lost))
        got.clear()
        (away / "new.mp3").write_bytes(b"new")
        (away / "again.mp3").write_bytes(b"a second take")
        (away / "notes.txt").write_bytes(b"no media")
        os.rename(away, folder)  # and comes back
        assert _wait(lambda: len(got) >= 2)
        time.sleep(0.5)
        assert sorted(os.path.basename(p) for p in got) == ["again.mp3", "new.mp3"]
    finally:
        watcher.stop()


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(w, "_FOLDER_CHECK_SECONDS", 0.4)  # an event can come 1 s late


class _Watch:
    def __init__(self, folder):
        self.got: list[str] = []
        self.lost: list[int] = []
        self.replaced: list[int] = []
        self.watcher = w.FolderWatcher(
            str(folder), lambda p: self.got.append(os.path.basename(p)), on_lost=lambda: self.lost.append(1),
            on_replaced=self.replaced.append)

    def __enter__(self):
        self.watcher.start()
        time.sleep(1.2)
        return self

    def __exit__(self, *_exc):
        self.watcher.stop()


def _fill(folder, *names, at=1.4e9):
    folder.mkdir(exist_ok=True)
    for i, name in enumerate(names):
        (folder / name).write_bytes(b"x" * (i + 1))
        os.utime(folder / name, (at, at))


def _swap(watch, folder, away, back):
    os.rename(folder, away)
    assert _wait(lambda: watch.lost)
    os.rename(back, folder)
    time.sleep(1.5)


def test_another_stick_at_the_path_is_not_transcribed(tmp_path, fast):
    folder, other = tmp_path / "E", tmp_path / "other"
    _fill(folder, "mine.mp3")
    _fill(other, *(f"album{i}.mp3" for i in range(5)), "cover.jpg")
    with _Watch(folder) as watch:
        assert watch.replaced == []  # what is there at the start needs no word
        _swap(watch, folder, tmp_path / "pulled", other)
        assert watch.got == [] and watch.replaced == [5]
        (folder / "dropped.mp3").touch()  # it is watched from now on; one step, so one event
        assert _wait(lambda: watch.got)
        time.sleep(1.2)
        assert watch.got == ["dropped.mp3"]
        # The first stick is still known when it is put back.
        _fill(tmp_path / "pulled", "taken.mp3")
        watch.got.clear()
        watch.lost.clear()
        _swap(watch, folder, other, tmp_path / "pulled")
        assert watch.got == ["taken.mp3"] and watch.replaced == [5]


@pytest.mark.parametrize("names, told", [(("a.mp3", "b.mp3", "cover.jpg"), [2]), (("notes.txt",), []), ((), [])])
def test_files_of_a_folder_that_was_missing_at_the_start_are_named(tmp_path, fast, names, told):
    folder, stick = tmp_path / "E", tmp_path / "stick"
    _fill(stick, *names)
    with _Watch(folder) as watch:
        os.rename(stick, folder)
        time.sleep(1.5)
        assert watch.got == [] and watch.replaced == told
        (folder / "dropped.mp3").touch()
        assert _wait(lambda: watch.got)
        _swap(watch, folder, tmp_path / "pulled", tmp_path / "pulled")
        assert watch.got == ["dropped.mp3"] and watch.replaced == told  # the same stick again


def test_another_folder_without_media_needs_no_word(tmp_path, fast):
    folder, other = tmp_path / "E", tmp_path / "other"
    _fill(folder, "mine.mp3")
    _fill(other, "notes.txt")
    with _Watch(folder) as watch:
        _swap(watch, folder, tmp_path / "pulled", other)
        assert watch.got == [] and watch.replaced == []


def test_an_emptied_stick_with_new_takes_is_the_same_stick(tmp_path, fast, monkeypatch):
    monkeypatch.setattr(w, "_volume_key", lambda identity: identity)
    folder, away = tmp_path / "E", tmp_path / "away"
    _fill(folder, "old1.mp3", "old2.mp3")
    with _Watch(folder) as watch:
        os.rename(folder, away)
        assert _wait(lambda: watch.lost)
        (away / "old1.mp3").unlink()
        (away / "old2.mp3").unlink()
        _fill(away, "new1.mp3", "new2.mp3", "new3.mp3")
        os.rename(away, folder)
        assert _wait(lambda: len(watch.got) == 3)
        assert watch.got == ["new1.mp3", "new2.mp3", "new3.mp3"]


def test_a_share_that_returns_under_another_number_is_recognised(tmp_path, fast, monkeypatch):
    real, number = w._folder_identity, [1]

    def identity(folder):
        found = real(folder)
        return found and (number[0], found[1])

    monkeypatch.setattr(w, "_folder_identity", identity)
    folder, away = tmp_path / "share", tmp_path / "away"
    _fill(folder, "a.mp3", "b.mp3", "c.mp3")
    with _Watch(folder) as watch:
        number[0] = 2  # mounted again, never away
        time.sleep(1.2)
        assert watch.got == [] and watch.lost == []
        os.rename(folder, away)
        assert _wait(lambda: watch.lost)
        number[0] = 3
        _fill(away, "taken.mp3")
        os.rename(away, folder)
        assert _wait(lambda: watch.got)
        time.sleep(1.2)
        assert watch.got == ["taken.mp3"] and watch.lost == [1]


@pytest.mark.parametrize("shift, new", [(3600, []), (-3600, []), (5 * 3600 + 2700, []),
                                        (3602, ["a.mp3", "b.mp3"]), (86400, ["a.mp3", "b.mp3"])])
def test_files_whose_times_moved_with_the_clock_are_not_new(tmp_path, fast, monkeypatch, shift, new):
    monkeypatch.setattr(w, "_volume_key", lambda identity: identity)
    folder, away = tmp_path / "F", tmp_path / "away"
    _fill(folder, "a.mp3", "b.mp3")
    with _Watch(folder) as watch:
        os.rename(folder, away)
        assert _wait(lambda: watch.lost)
        _fill(away, "a.mp3", "b.mp3", at=1.4e9 + shift)
        os.rename(away, folder)
        time.sleep(1.5)
        assert watch.got == new


@pytest.mark.parametrize("how", ["refused", "stops", "silent"])
def test_a_folder_without_notifications_is_still_watched(tmp_path, fast, monkeypatch, how):
    import watchdog.observers as observers

    class Emitter:
        def is_alive(self):
            return how != "stops"

    class Observer:
        emitters = [Emitter()]

        def schedule(self, *_args, **_kwargs):
            pass

        def start(self):
            if how == "refused":
                raise SystemError("Cannot start fsevents stream")

        def stop(self):
            pass

        def join(self, timeout=None):
            pass

    monkeypatch.setattr(observers, "Observer", Observer)
    folder, away = tmp_path / "N", tmp_path / "away"
    _fill(folder, "old.mp3")
    with _Watch(folder) as watch:
        (folder / "new.mp3").write_bytes(b"x")
        (folder / "notes.txt").write_bytes(b"x")
        assert _wait(lambda: watch.got)
        with open(folder / "new.mp3", "ab") as growing:  # a recording that goes on is one file
            for _ in range(5):
                growing.write(b"more")
                growing.flush()
                time.sleep(0.2)
        time.sleep(0.5)
        assert watch.got == ["new.mp3"] and watch.lost == []
        os.rename(folder, away)
        assert _wait(lambda: watch.lost)
        time.sleep(1.2)
        assert watch.lost == [1]  # said once
        os.rename(away, folder)
        time.sleep(1.2)
        os.rename(folder, away)
        assert _wait(lambda: len(watch.lost) == 2)
        os.rename(away, folder)
        time.sleep(1.2)
        assert watch.got == ["new.mp3"]


def test_the_listing_does_not_repeat_what_an_event_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "_FOLDER_CHECK_SECONDS", 0.6)  # inotify holds its events for 0.5 s
    folder = tmp_path / "in"
    folder.mkdir()
    names = [f"take{i:02}.mp3" for i in range(20)]
    with _Watch(folder) as watch:
        for name in names:
            # In one step: a size that grows after the event is rightly told again.
            (folder / name).touch()
            time.sleep(0.05)
        time.sleep(2.5)
        assert sorted(watch.got) == names


def test_a_folder_numbered_anew_at_each_look_is_still_watched(tmp_path, fast, monkeypatch):
    real, looks = w._folder_identity, []

    def identity(folder):
        looks.append(1)
        found = real(folder)
        return found and (found[0], len(looks))

    monkeypatch.setattr(w, "_folder_identity", identity)
    folder = tmp_path / "cloud"
    _fill(folder, *(f"old{i}.mp3" for i in range(5)))
    with _Watch(folder) as watch:
        observer = watch.watcher._observer
        for i in range(4):
            (folder / f"new{i}.mp3").touch()
            assert _wait(lambda: f"new{i}.mp3" in watch.got)
        time.sleep(1.2)
        assert watch.got == [f"new{i}.mp3" for i in range(4)] and watch.lost == []
        assert watch.watcher._observer is observer is not None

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

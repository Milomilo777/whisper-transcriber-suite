"""A virus scanner that looks at a new file for a moment must not cost the finished file."""
from __future__ import annotations

import ctypes
import os
import threading
import time
from collections import namedtuple
from pathlib import Path

import pytest

from core import convert
from core import transcriber as tr

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Only Windows refuses to move an open file")
SEGMENTS = [{"start": 0.0, "end": 1.0, "text": "hello"}]


class _Scanner:
    """Open files the way a scanner does: others may read and write, but not move or delete them."""

    def __init__(self) -> None:
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateFileW.restype = ctypes.c_void_p
        self.api.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        self.timers: list[threading.Timer] = []

    def hold(self, path: str, seconds: float) -> None:
        handle = self.api.CreateFileW(path, 0x80000000, 3, None, 3, 0, None)
        assert handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
        timer = threading.Timer(seconds, self.api.CloseHandle, [ctypes.c_void_p(handle)])
        timer.start()
        self.timers.append(timer)

    def finish(self) -> None:
        for timer in self.timers:
            timer.join()


@pytest.fixture
def scanner():
    scanner = _Scanner()
    yield scanner
    scanner.finish()


@pytest.fixture
def finished(tmp_path):
    folder = tmp_path / "private"
    folder.mkdir()
    staged = folder / "movie.part"
    staged.write_bytes(b"finished movie")
    return staged


def test_a_short_scan_is_waited_out(scanner, finished, tmp_path, monkeypatch):
    monkeypatch.setattr(convert, "_copy_new_output", lambda *_args: pytest.fail("a second copy was written"))
    scanner.hold(str(finished), 1.0)
    owned: dict[str, os.stat_result] = {}
    saved = convert._publish_staged_output(str(finished), str(tmp_path / "movie.mp4"), ownership=owned)
    assert saved == str(tmp_path / "movie.mp4") and Path(saved).read_bytes() == b"finished movie"
    assert not finished.exists()
    assert convert.settled_stat(saved, owned[saved]) is not None


def test_a_long_scan_still_leaves_the_finished_file(scanner, finished, tmp_path, monkeypatch):
    monkeypatch.setattr(convert, "_HELD_FILE_SECONDS", 0.3)
    scanner.hold(str(finished), 1.5)
    owned: dict[str, os.stat_result] = {}
    saved = convert._publish_staged_output(str(finished), str(tmp_path / "movie.mp4"), ownership=owned)
    assert Path(saved).read_bytes() == b"finished movie"
    assert convert.settled_stat(saved, owned[saved]) is not None


def test_without_room_for_a_copy_the_finished_file_is_kept(finished, tmp_path, monkeypatch):
    def held(_source, _target):
        raise PermissionError(13, "The process cannot access the file", None, 32)

    monkeypatch.setattr(convert, "_HELD_FILE_SECONDS", 0.2)
    monkeypatch.setattr(convert.os, "rename", held)
    monkeypatch.setattr(convert.shutil, "disk_usage", lambda _path: namedtuple("Usage", "free")(3))
    with pytest.raises(PermissionError):
        convert._publish_staged_output(str(finished), str(tmp_path / "movie.mp4"))
    assert not (tmp_path / "movie.mp4").exists()
    assert finished.read_bytes() == b"finished movie"


def test_a_name_that_is_taken_meanwhile_is_not_waited_for_or_replaced(finished, tmp_path):
    (tmp_path / "movie.mp4").write_bytes(b"other")
    began = time.monotonic()
    with pytest.raises(FileExistsError):
        convert._install_new_output(str(finished), str(tmp_path / "movie.mp4"))
    assert time.monotonic() - began < 2
    assert (tmp_path / "movie.mp4").read_bytes() == b"other"


def test_every_format_of_a_transcript_is_saved(scanner, tmp_path, monkeypatch):
    stage = convert._stage_output_chunks

    def scanned(target, payload):
        staged = stage(target, payload)
        scanner.hold(staged, 0.4)
        return staged

    monkeypatch.setattr(convert, "_stage_output_chunks", scanned)
    written = tr._write_outputs(str(tmp_path / "talk"), SEGMENTS, str(tmp_path / "talk.mp4"),
                                ["srt", "vtt", "json"], chapters=[{"title": "One", "start": 0.0, "end": 1.0}],
                                template="{base}.{ext}")
    names = ["talk.chapters.json", "talk.json", "talk.srt", "talk.vtt"]
    assert sorted(os.path.basename(p) for p in written) == names
    assert sorted(p.name for p in tmp_path.iterdir()) == names


def test_a_recovered_recording_waits_too(scanner, finished, tmp_path):
    scanner.hold(str(finished), 0.5)
    saved = convert._publish_staged_output(str(finished), str(tmp_path / "live.wav"), require_atomic=True)
    assert Path(saved).read_bytes() == b"finished movie"

import sqlite3
import time
from contextlib import closing
from itertools import count

import pytest

from core.subtitle_translate import Draft, StaleDraft


def test_shared_draft_forks_on_retimed_edits(tmp_path, monkeypatch):
    monkeypatch.setattr("core.subtitle_translate.time.time_ns", count(1).__next__)

    def draft(name, start=0):
        source = tmp_path / (name + ".srt")
        source.write_text(f"00:00:0{start},000 --> 00:00:09,000\nbank\n", "utf8")
        return Draft.open(source, "fa", folder=tmp_path)

    original = draft("A")
    original.keep(0, "بانک", 0)
    shared = draft("B")
    assert shared.database == original.database
    draft("B", 2).keep(0, "ساحل", 0)
    assert draft("B").lines[0].translation == "ساحل"
    assert draft("A").lines[0].translation == "بانک"
    with pytest.raises(StaleDraft):
        shared.keep(0, "old window", 0)
    draft("A").keep(0, "بانک دوم", 0)
    assert draft("B").lines[0].translation == "ساحل"
    draft("B").keep(0, "", 0)
    assert draft("B", 2).empty == 1
    assert draft("A").lines[0].translation == "بانک دوم"


@pytest.mark.parametrize("existing", [True, False])
def test_busy_sibling_defers_sync_until_next_open(tmp_path, existing, monkeypatch):
    monkeypatch.setattr("core.subtitle_translate.time.time_ns", count(1).__next__)

    def draft(start):
        return Draft.open(tmp_path / "clip.json", "fa", folder=tmp_path,
                          segments=[dict(start=start, end=start + 1, text="Hello")])

    if existing:
        draft(0).keep(0, "old", 0)
    sibling = draft(2)
    sibling.keep(0, "سلام", 0)
    with closing(sqlite3.connect(sibling.database)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        before = time.monotonic()
        current = draft(0)
        assert time.monotonic() - before < 1
        assert current.lines[0].translation == ("old" if existing else "")
    assert draft(0).lines[0].translation == "سلام"


def test_moving_a_single_retimed_draft_twice(tmp_path):
    source = tmp_path / "A.srt"
    raw = "00:00:00,000 --> 00:00:09,000\nbank\n"
    source.write_text(raw, "utf8")
    Draft.open(source, "fa", folder=tmp_path).keep(0, "old", 0)
    moved = source.rename(tmp_path / "B.srt")
    Draft.open(moved, "fa", folder=tmp_path)
    moved.write_text(raw.replace("00,000", "02,000"), "utf8")
    Draft.open(moved, "fa", folder=tmp_path).keep(0, "new", 0)
    moved.write_text(raw, "utf8")
    assert Draft.open(moved, "fa", folder=tmp_path).lines[0].translation == "new"
    again = moved.rename(tmp_path / "再见.srt")
    assert Draft.open(again, "fa", folder=tmp_path).lines[0].translation == "new"


def test_offline_owner_and_moved_private_file(tmp_path):
    a, b = tmp_path / "a.srt", tmp_path / "b.srt"
    raw = "00:00:00,000 --> 00:00:09,000\nbank\n"
    for path in (a, b):
        path.write_text(raw, "utf8")

    def read(path):
        return Draft.open(path, "fa", folder=tmp_path)

    read(a).keep(0, "original", 0)
    read(b)
    b.write_text(raw.replace("00,000", "02,000"), "utf8")
    read(b).keep(0, "private", 0)
    offline = a.rename(tmp_path / "offline")
    b.write_text(raw, "utf8")
    assert read(b).lines[0].translation == "private"
    offline.rename(a)
    assert read(a).lines[0].translation == "original"
    moved = b.rename(tmp_path / "ไทย.srt")
    assert read(moved).lines[0].translation == "private"
    assert read(a).lines[0].translation == "original"


def test_fork_retains_edit_order_when_newest_sibling_is_offline(tmp_path, monkeypatch):
    monkeypatch.setattr("core.subtitle_translate.time.time_ns", count(1).__next__)

    def draft(name, start):
        return Draft.open(tmp_path / name, "fa", folder=tmp_path,
                          segments=[dict(start=start, end=start + 1, text="bank")])

    draft("A", 0).keep(0, "original", 0)
    draft("B", 0)
    draft("B", 1).keep(0, "older", 0)
    latest = draft("B", 2)
    latest.keep(0, "newest", 0)
    assert draft("B", 0).lines[0].translation == "newest"
    latest.database.rename(tmp_path / "offline")
    assert draft("B", 0).lines[0].translation == "newest"
    assert draft("A", 0).lines[0].translation == "original"

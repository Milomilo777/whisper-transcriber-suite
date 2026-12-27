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

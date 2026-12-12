"""Rendering across midnight must keep the chapter name reserved at planning."""

import datetime
from pathlib import Path

from core import transcriber as tr


def test_chapter_publication_stays_on_the_reserved_date(tmp_path, monkeypatch):
    tomorrow = tmp_path / "lecture.2026-12-13.chapters.json"
    original = b'[{"title":"Earlier edit","start":0,"end":10}]'
    tomorrow.write_bytes(original)

    class ClockDate(datetime.date):
        day_of_month = 12

        @classmethod
        def today(cls):
            return cls(2026, 12, cls.day_of_month)

    real_writer = tr.get_writer("json")

    def render(segments, path):
        result = real_writer(segments, path)
        ClockDate.day_of_month = 13
        return result

    monkeypatch.setattr(datetime, "date", ClockDate)
    monkeypatch.setattr(tr, "get_writer", lambda fmt: render)
    outputs = tr._write_outputs(
        str(tmp_path / "lecture"), [{"start": 0.0, "end": 1.0, "text": "Lecture"}],
        str(tmp_path / "lecture.wav"), ["json"], template="{base}.{date}.{ext}",
        chapters=[{"title": "Introduction", "start": 0.0, "end": 1.0}],
    )

    assert tomorrow.read_bytes() == original
    assert not list(tmp_path.glob("*.claim"))
    assert {Path(p).name for p in outputs} == {
        "lecture.2026-12-12.json", "lecture.2026-12-12.chapters.json",
    }

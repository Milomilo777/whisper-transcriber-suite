"""Adverse examples for the private, plain-text-only viewer export."""
import os
from threading import Event

import pytest

from core import search
from core.private_text import Review, scan
from app.dialogs import private_review, viewer_exports


@pytest.mark.parametrize("value", [
    "test+5@\nexample.net", "desk@example.\nnet", "+1 (212) 555-\n0198",
    "۱۲۳۴\u200c۵۶\n۷۸۹", "١٢٣٤ ٥٦٧٨ ٩٠١٢", "๐๘๑๒๓๔๕๖๗",
])
def test_suggestions(value):
    prefix = "文" * 16380 + " "
    text = prefix + value + " | 2026-12-30 | ۲۳.۱۱.۲۰۲۴ | ٢٣/١١/٢٠٢٤ | 1234"
    assert scan(text) == [(len(prefix), len(prefix) + len(value))]


@pytest.mark.parametrize("term,value,control", [
    ("kiSS", "kiß", "kit"), ("میروم", "می\u200cروم", "می\u200cرفت"),
    ("كتاب", "كِتاب", "كِتابة"[:-2]), ("cafe", "cafe\u0301", "caff"),
    ("小船", "小\n船", "小屋"), ("เรือ", "เรือ", "เสือ"), ("tết", "TẾT", "ten"),
    ("blue sky", "BLUE\nsky", "sky"),
])
def test_terms(term, value, control):
    text = "😀" + value + "|" + control
    assert scan(text, term) == [(1, 1 + len(value))]
    assert not scan(text, " \u200c ")


def test_no_shared_cache():
    caches = [search._folded_non_ascii, search._index, search._match_index,
              search._match_text, search._split_edges]
    search.folded_contains("پیش", "پ")
    before = [f.cache_info() for f in caches]
    assert scan("پنهان ۱۲۳۴۵۶۷۸", "پنهان")
    assert scan("پنهان ۱۲۳۴۵۶۷۸")
    assert before == [f.cache_info() for f in caches]


@pytest.mark.parametrize("value", [
    "jo\nhn@example.org", "anna@exa\nmple.org", "desk@example.\r\n net",
    "1234-56-78", "555-12-34-5678", "۱۲۳۴-۵۶-۷۸",
])
def test_full_value(value):
    review = Review("ID: " + value + " | 2024-02-29")
    assert len(review.pending) == 1
    review.decide(True)
    assert review.preview() == "ID: […] | 2024-02-29"


def test_separate_numbers():
    review = Review("۱۲۳۴۵۶۷۸\n98765432. 987-6543")
    assert len(review.pending) == 3
    review.decide(False)
    review.decide(True)
    review.decide(False)
    assert review.preview() == "۱۲۳۴۵۶۷۸\n[…]. 987-6543"


def test_mixed_breaks():
    text = "New \r\n Yo\nrk | New Y ork"
    assert scan(text, "new york") == [(0, text.index(" |"))]
    stop = Event()
    stop.set()
    assert not scan(text, "new", stop)
    assert scan(text, "new") == [(0, 3), (15, 18)]


def test_dense():
    with pytest.raises(ValueError):
        scan("a" * 100001, "a")
    with pytest.raises(ValueError):
        scan("a" * 513, "a" * 513)
    assert scan("a" * 512, "a" * 512) == [(0, 512)]
    assert scan("a" * 100001, "z") == []


def test_groups_and_neighbors():
    for value in ("1234 5678 9012 3456", "۱۲۳۴ ۵۶۷۸\n۹۰۱۲ ۳۴۵۶"):
        assert scan(value) == [(0, len(value))]
    assert scan("12345678\nmail@foo.org") == [(0, 8), (9, 21)]


def test_disk_full(tmp_path, monkeypatch):
    from core import _checkpoint
    path = tmp_path / "input.json"
    path.write_bytes(b"aaa")
    stamp = viewer_exports.file_stamp(str(path))

    def full(stream):
        raise OSError(28, "Disk full")

    monkeypatch.setattr(_checkpoint, "_flush_to_disk", full)
    with pytest.raises(OSError):
        private_review.publish(str(tmp_path), "reviewed", (str(path), stamp))
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == b"aaa"


def test_choices():
    review = Review("x secret 12345678 | ١٢٣٤٥٦٧٨ y")
    review.add([(2, 11), (4, 7)])
    assert list(review.pending) == [(2, 17), (20, 28)]
    review.decide(True)
    with pytest.raises(ValueError):
        review.preview()
    review.decide(False)
    assert review.preview() == "x […] | ١٢٣٤٥٦٧٨ y"
    review.add([(2, 8)])
    review.decide(False)
    assert review.preview() == "x […] | ١٢٣٤٥٦٧٨ y"


def test_hide_all_leaves_earlier_keeps_visible():
    review = Review("12345678 | sam met sam | sam")
    review.decide(False)
    review.add(scan(review.text, "sam"))
    review.hide_all()
    assert review.preview() == "12345678 | […] met […] | […]"


def test_copies(tmp_path, monkeypatch, caplog):
    source = tmp_path / "مسیر.json"
    original = b'{"media":"file:///source.wav","text":"hidden"}'
    source.write_bytes(original)
    stamp = viewer_exports.file_stamp(str(source))
    target = tmp_path / "Transcript.txt"
    data = "文 […] می\u200cروم\nไทย"
    private_review.publish(str(tmp_path), data, (str(source), stamp))
    assert target.read_bytes() == data.encode()
    assert source.read_bytes() == original
    with pytest.raises(FileExistsError):
        private_review.publish(str(tmp_path), "replacement", (str(source), stamp))
    assert target.read_bytes() == data.encode()
    assert set(tmp_path.iterdir()) == {source, target}
    assert not any(s in caplog.text for s in (str(source), str(target), data, "hidden"))


def test_stale_source(tmp_path):
    path = tmp_path / "input.json"
    path.write_bytes(b"aaa")
    stamp = viewer_exports.file_stamp(str(path))
    path.write_bytes(b"bbb")
    os.utime(path, ns=(stamp[0], stamp[0]))
    with pytest.raises(viewer_exports.ChangedWhileBuilding):
        private_review.publish(str(tmp_path), "reviewed", (str(path), stamp))
    assert list(tmp_path.iterdir()) == [path]


def test_no_false_success(tmp_path, monkeypatch):
    path = tmp_path / "input.json"
    path.write_bytes(b"aaa")
    stamp = viewer_exports.file_stamp(str(path))
    monkeypatch.setattr(viewer_exports, "write_atomically", lambda *a, **kw: stamp)
    with pytest.raises(OSError):
        private_review.publish(str(tmp_path), "reviewed", (str(path), stamp))

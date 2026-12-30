"""Returning speakers are deliberately independent of global voice profiles."""
from contextlib import closing
import math
import sqlite3
from threading import Event

import pytest

from core import returning_speakers as rs


def v(x=1.0, y=0.0):
    return [x, y, math.sqrt(max(0, 1-x*x-y*y))] + [0.] * 509


def test_scores():
    bank = {1: v(), 2: v(0, 1)}
    assert rs.match((v(), v()), bank) == 1
    assert rs.match((v(), v(.49)), {1: v()}) is None
    assert rs.match((v(.72, .66), v(.72, .66)), bank) is None
    assert rs.match((v(), v(0, 1)), bank) is None
    assert rs.match((v(.8, .5), v(.5, .8)), bank) is None
    assert rs.match((v(), v()), {}) is None
    assert rs.match((v(), v()), {1: v(), 2: v()}) is None
    assert rs.match((v(.6, .8), v(.6, -.8)), {1: v()}) is None
    assert rs.reference((v(), v(.49))) is None
    assert rs.reference((v(), v())) == v()


@pytest.mark.parametrize("bad", [[0.]*512, [1.], [float("nan")]*512, [float("inf")]*512])
def test_malformed(bad):
    with pytest.raises(ValueError):
        rs.reference((bad, bad))


@pytest.mark.parametrize("name", ["می‌خواهم", "عَلِيّ ٢", "汉字", "ไทย", "Việt", "Voice"])
def test_scope(tmp_path, monkeypatch, name):
    monkeypatch.setattr(rs, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(rs.voiceprint, "voices_db_path", lambda: pytest.fail("global"))
    rs.remember("A", name, v())
    rs.remember("B", name, v(0, 1))
    with pytest.raises(sqlite3.IntegrityError):
        rs.remember("A", name, v())
    a, b = rs.catalog().values()
    assert a[0].vector == v() and b[0].vector == v(0, 1)
    with pytest.raises(ValueError):
        rs.forget("B", a[0].id)
    rs.forget("A", a[0].id)
    assert list(rs.catalog()) == ["B"]
    rs.forget("B", b[0].id)
    assert not rs.catalog()
    assert name.encode() not in rs.database().read_bytes()
    with pytest.raises(ValueError):
        rs.remember("A", name+"\nX", v())


def cue(t, **kw):
    return dict(start=t, end=t+4, speaker="S", text="می‌روم", **kw)


def test_spans():
    rows = [cue(0), cue(4), cue(7), cue(12, words=[{"speaker":"T"}]), cue(16)]
    assert rs.select(rows, range(5)) == [0, 4]
    assert rs.select([cue(i*4) for i in range(900)], range(900)) == list(range(12))
    assert rs.select([cue(0), cue(1)], range(2)) == []
    for end in (3.99, 9, float("nan")):
        assert not rs.select([dict(cue(0), end=end)], [0])


def test_cancel_before_decode(monkeypatch):
    cancel = Event()
    cancel.set()
    monkeypatch.setattr(rs.subprocess, "Popen", lambda *a, **kw: pytest.fail("decoded"))
    with pytest.raises(InterruptedError):
        rs.analyse("x", [cue(0)], cancel)


def test_low_signal():
    assert not rs.signal_ok([0.]*100)
    assert not rs.signal_ok([.3]*100)
    assert rs.signal_ok([.1, -.1]*50)


def test_crash_and_missing(monkeypatch):
    from unittest.mock import MagicMock
    child = MagicMock()
    child.__enter__.return_value = child
    child.communicate.return_value = (b'{"pairs":[]}', b"")
    monkeypatch.setattr(rs.subprocess, "Popen", lambda *a, **kw: child)
    for status in (1, 0):
        child.returncode = status
        with pytest.raises(ValueError):
            rs.analyse("x", [cue(0)], Event())


def test_tree_cancel(monkeypatch):
    from unittest.mock import MagicMock
    from core import _proc
    cancel = Event()
    child = MagicMock()
    child.__enter__.return_value = child
    child.poll.return_value = None
    def wait(*a, **kw):
        cancel.set()
        raise rs.subprocess.TimeoutExpired("worker", .2)
    child.communicate.side_effect = wait
    monkeypatch.setattr(rs.subprocess, "Popen", lambda *a, **kw: child)
    stopped = []
    monkeypatch.setattr(_proc, "kill_process_tree", lambda p, force: stopped.append((p, force)))
    with pytest.raises(InterruptedError):
        rs.analyse("x", [cue(0)], cancel)
    assert stopped == [(child, True)]


def test_partial_audio(monkeypatch):
    from unittest.mock import MagicMock
    child = MagicMock()
    child.__enter__.return_value = child
    import json
    child.communicate.return_value = (json.dumps({"pairs":[None, [v(), v()]]}), b"")
    child.returncode = 0
    monkeypatch.setattr(rs.subprocess, "Popen", lambda *a, **kw: child)
    assert rs.analyse("x", [cue(0), cue(4)], Event()) == [None, (v(), v())]


def test_corrupt_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(rs, "user_data_dir", lambda: tmp_path)
    rs.remember("A", "می‌نا", v())
    rs.remember("B", "Speaker", v())
    with closing(sqlite3.connect(rs.database())) as db, db:
        db.execute("UPDATE voices SET vector=X'00' WHERE name='Speaker'")
    book = rs.catalog()
    assert book["A"][0].vector == v()
    assert rs.match((v(), v()), {1:v(),2:book["B"][0].vector}) is None
    rs.forget("B", book["B"][0].id)
    assert list(rs.catalog()) == ["A"]


def test_visible():
    assert rs.valid("می‌روم")
    assert not rs.valid("\u200c")
    assert not rs.valid("x/y")

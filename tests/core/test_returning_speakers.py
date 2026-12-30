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
    labels, spans = rs.plan(rows)
    assert [r["start"] for r in spans] == [0, 16]
    assert labels["S"].conflict
    assert not rs.plan([cue(0), cue(1)])[1]
    assert len(rs.plan([cue(i*4) for i in range(900)])[1]) == 900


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

def test_auto_windows():
    rows = [dict(cue(i*2), end=i*2+2) for i in range(600)]
    labels, spans = rs.plan(rows)
    assert len(spans) == 300 and spans[0] == dict(start=0,end=4) and spans[-1]["end"] == 1200
    assert labels["S"].seconds == 1200
    assert labels["S"].samples[299] == (598,599)
    rows[1]["speaker"] = "王"
    assert rs.plan(rows)[1][0]["start"] == 4
    rows[1].update(speaker="S", start=2.5)
    assert rs.plan(rows)[1][0]["start"] > 0
    assert not rs.plan([dict(cue(0),end=3.99)])[1]
    assert len(rs.plan([dict(cue(0),end=13)])[1]) == 2
    for end in (True, float("nan"), float("inf"), 1e100):
        with pytest.raises(ValueError):
            rs.plan([dict(cue(0),end=end)])


def test_agreement():
    a, b = (v(),v()), (v(0,1),v(0,1))
    bank = {1:v(),2:v(0,1)}
    label = rs.plan([cue(0),cue(4),cue(8)])[0]["S"]
    c = v(.9), v()
    ok = rs.assess(label,[a,c,a],bank)
    assert ok.key == 1 and ok.lines == {0,1,2} and not ok.mixed
    for pairs in ([a,a,b],[a,None,b]):
        result = rs.assess(label,pairs,bank)
        assert result.mixed and not result.lines and result.key is None and result.vector is None
    for other in (None,b):
        result = rs.assess(label,[a,other,c],{1:v()})
        assert result.mixed and result.lines == {0,2}
    assert not rs.assess(label,[None,a,None],bank).lines
    assert rs.assess(label,[a,c,a],{}).vector == v()
    assert rs.assess(label,[a,b,b],{}).vector is None
    assert rs.assess(label,[a,c,b],{}).mixed
    long = rs.plan([cue(0),cue(4),dict(cue(8),end=21)])[0]["S"]
    assert rs.assess(long,[a,c,a,None],bank).lines == {0,1}


def test_shared_mount(tmp_path, monkeypatch):
    from core import embedded_subtitles
    monkeypatch.setattr(rs, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(embedded_subtitles, "local_video_or_subtitle", lambda *a, **kw: False)
    with pytest.raises(ValueError):
        rs.database()

def test_confirmed_enrolment_samples():
    label = rs.plan([cue(0),cue(4),cue(8)])[0]["S"]
    a = v(), v()
    result = rs.assess(label,[a,None,(v(.9),v())],{})
    assert result.vector == v() and result.previews == [0,2]
    assert rs.assess(label,[a,None,None],{}).vector is None
    assert rs.assess(label,[None,None,None],{}).vector is None


def test_duplicate_or_rejected_sample():
    a, other = (v(), v()), (v(.9), v())
    bank = {1:v()}
    label = rs.plan([cue(0),cue(4)])[0]["S"]
    assert not rs.assess(label,[a,a],bank).lines
    assert rs.assess(label,[a,a],{}).vector is None
    assert rs.assess(label,[a,other],bank).lines == {0,1}
    split = rs.plan([dict(cue(0),end=13),cue(13)])[0]["S"]
    assert not rs.assess(split,[a,None,other],bank).lines
    assert not rs.plan([cue(0,words={})])[1]


def test_large_recording():
    with pytest.raises(OverflowError):
        rs.plan([cue(i*4) for i in range(2049)])


@pytest.mark.parametrize("name", ["می‌نا", "عَلِيّ", "汉字", "ไทย", "Việt", "Mina"])
def test_conflicted_label_abstains(name):
    rows = [dict(cue(t), speaker=name) for t in (0,4,8)]
    a, c = (v(), v()), (v(.9), v())
    label = rs.plan(rows)[0][name]
    assert rs.assess(label, [a,c,a], {1:v()}).lines == {0,1,2}
    for damaged in (rows+[cue(9)], [*rows[:2],dict(rows[2],words=[dict(speaker="Other")])]):
        label = rs.plan(damaged)[0][name]
        result = rs.assess(label, [a,c], {1:v()})
        assert result.mixed and not result.lines and result.key is None
        assert rs.assess(label, [a,c], {}).vector is None

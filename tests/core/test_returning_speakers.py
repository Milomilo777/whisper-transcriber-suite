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
    assert labels["S"].lines == set(range(5)) and labels["S"].samples == {0: (0,), 1: (4,)}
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


def test_bad_pair_keeps_window_positions(monkeypatch):
    import json
    from unittest.mock import MagicMock

    child = MagicMock()
    child.__enter__.return_value = child
    child.returncode = 0
    monkeypatch.setattr(rs.subprocess, "Popen", lambda *a, **kw: child)
    for bad in ([v(), [0.]*512], [v()], [v(), v(), v()], [[True]*512, v()], "bad"):
        pairs = [[v(), v()], bad, [v(0, 1), v(0, 1)]]
        child.communicate.return_value = (json.dumps({"pairs": pairs}), "")
        assert rs.analyse("x", [cue(0), cue(4), cue(8)], Event()) == [
            (v(), v()), None, (v(0, 1), v(0, 1))]
    child.communicate.return_value = ('{"pairs":"abc"}', "")
    with pytest.raises(ValueError):
        rs.analyse("x", [cue(0), cue(4), cue(8)], Event())


@pytest.mark.parametrize("bad", [[float("nan")]*512, ValueError("bad window")])
def test_bad_embedding_keeps_other_windows(tmp_path, monkeypatch, bad):
    import sys
    from unittest.mock import Mock
    import numpy as np

    model = tmp_path / "model"
    model.write_bytes(b"test")
    monkeypatch.setattr(rs.diarization, "_model_path", lambda name: model)
    monkeypatch.setattr(rs, "_MODEL", rs.hashlib.sha256(b"test").hexdigest())
    monkeypatch.setattr(rs.os, "cpu_count", lambda: 1)
    monkeypatch.setattr(rs, "bundled_binary", lambda name: name)
    audio = np.tile(np.array([.1, -.1], dtype="<f4"), 12 * 8000)
    monkeypatch.setattr(rs.subprocess, "run", Mock(return_value=Mock(stdout=audio.tobytes())))
    sherpa = Mock()
    monkeypatch.setitem(sys.modules, "sherpa_onnx", sherpa)
    sherpa.SpeakerEmbeddingExtractor.return_value.compute.side_effect = [
        v(), v(), v(), bad, v(0, 1), v(0, 1)]
    assert rs.extract("x", [[0, 4], [4, 8], [8, 12]]) == [
        (v(), v()), None, (v(0, 1), v(0, 1))]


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
    for other in (b, (v(0), v(0))):
        result = rs.assess(label,[a,other,c],{1:v()})
        assert result.mixed and result.lines == {0,2}
    assert not rs.assess(label,[None,a,None],bank).lines
    assert rs.assess(label,[a,c,a],{}).vector == v()
    assert rs.assess(label,[a,b,b],{}).vector is None
    assert rs.assess(label,[a,c,b],{}).mixed
    long = rs.plan([cue(0),cue(4),dict(cue(8),end=21)])[0]["S"]
    assert rs.assess(long,[a,c,a,b],bank).lines == {0,1}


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
    assert not rs.assess(split,[a,(v(0),v(0)),other],bank).lines
    assert not rs.plan([cue(0,words={})])[1]


def test_large_recording():
    with pytest.raises(OverflowError):
        rs.plan([cue(i*4) for i in range(2049)])


@pytest.mark.parametrize("name", ["می‌نا", "عَلِيّ", "汉字", "ไทย", "Việt", "Mina"])
def test_skipped_cues_are_not_votes(name):
    rows = [dict(cue(t), speaker=name) for t in (0,4,8)]
    a, c = (v(), v()), (v(.9), v())
    label = rs.plan(rows)[0][name]
    assert rs.assess(label, [a,c,a], {1:v()}).lines == {0,1,2}
    assert rs.suggest(label, [a,c,a], {1:v()}).lines == {0,1,2}
    for damaged in (rows+[cue(9)], [*rows[:2],dict(rows[2],words=[dict(speaker="Other")])]):
        label = rs.plan(damaged)[0][name]
        result = rs.assess(label, [a,c], {1:v()})
        assert len(label.samples) == 2
        proven = rs.suggest(label, [a,c], {1:v()})
        assert proven.mixed and proven.lines == {n for n, in label.samples.values()}
        assert not result.mixed and result.lines == {0,1,2} and result.key == 1
        assert rs.assess(label, [a,c], {}).vector == v()


@pytest.mark.parametrize("name", ["می‌نا", "عَلِيّ", "汉字", "ไทย", "Việt", "Mina"])
def test_label_evidence(name):
    rows = [dict(cue(t), speaker=name) for t in range(0,40,4)]
    rows.append(dict(cue(50), speaker=name, end=50.2))
    label = rs.plan(rows)[0][name]
    a, other = (v(),v()), (v(0,1),v(0,1))
    c = (v(.98),v())
    weak = (v(.48,.8), v(.65,-.7))  # Incoherent halves, even with a new reference.
    pairs = [a,weak,None,a,a,c,c,a,c,c]
    bank = {1:v()}
    for book in (bank, {}):
        clean = rs.assess(label,pairs,book)
        assert not clean.mixed
        if book:
            assert clean.lines == set(range(11)) and clean.key == 1
        else:
            assert clean.vector is not None
        mixed = rs.assess(label,[other]+pairs[1:],book)
        assert mixed.mixed and mixed.vector is None
        assert mixed.lines == (set(range(3,10)) if book else set())
    assert not rs.assess(label,[a,c]+[weak]*8,bank).lines
    assert not rs.assess(label,[a,c]+[weak]*8,{}).vector
    for book in (bank, {}):
        empty = rs.assess(label,[None]*10,book)
        assert not empty.mixed and not empty.lines and not empty.vector
    # A rival can be close to the main voice and still win by the frozen margin.
    rival = v(.60,.80)
    known = rs.assess(label,[(rival,rival)]+pairs[1:],{1:v(),2:rival})
    assert known.mixed and 0 not in known.lines and known.key == 1
    assert not rs.assess(label,[(rival,rival)]+pairs[1:],bank).mixed


def test_two_seconds_per_half(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    import numpy as np

    path = tmp_path / "model"
    path.write_bytes(b"fake")
    monkeypatch.setattr(rs.diarization, "_model_path", lambda _: path)
    monkeypatch.setattr(rs, "_MODEL", rs.hashlib.sha256(b"fake").hexdigest())
    chunks = []
    stream = SimpleNamespace(accept_waveform=lambda rate, data: chunks.append((rate,len(data),data[0])),
                             input_finished=lambda: None)
    model = SimpleNamespace(create_stream=lambda: stream, compute=lambda _: v())
    monkeypatch.setitem(sys.modules, "sherpa_onnx", SimpleNamespace(
        SpeakerEmbeddingExtractor=lambda _: model, SpeakerEmbeddingExtractorConfig=lambda **kw: None))
    audio = np.arange(12*16000, dtype="<f4")
    monkeypatch.setattr(rs.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=audio.tobytes()))
    assert rs.extract("sample", [[0.,8.],[8.,12.]]) == [(v(),v()),(v(),v())]
    assert sorted(chunks, key=lambda item: item[2]) == [(16000,32000,t*16000) for t in (0,4,8,10)]


def test_repeat_and_tail():
    label = rs.plan([cue(i*4) for i in range(11)])[0]["S"]
    a, b, c = (v(),v()), (v(0,1),v(0,1)), (v(.9),v())
    for book in ({}, {1:v(),2:v(0,1)}):
        mix = rs.assess(label,[a]*9+[b,c],book)
        assert mix.mixed and 9 not in mix.lines and mix.vector is None
        repeat = rs.assess(label,[a,c]+[None]*8+[a],book)
        assert not repeat.lines and repeat.vector is None
        repeat = rs.assess(label,[a,c]+[None]*8+[c],book)
        assert not repeat.lines and repeat.vector is None
        tail = rs.plan([cue(0),cue(4),dict(cue(500),end=501)])[0]["S"]
        sparse = rs.assess(tail,[a,c],book)
        assert not sparse.lines and sparse.vector is None and not sparse.mixed


def test_no_unheard_mixed_reply():
    rows = [dict(cue(a),end=b) for a,b in [(0,3),(3,3.25),(3.25,8),(8,12),(12,16)]]
    label = rs.plan(rows)[0]["S"]
    pairs = [(v(),v()), (v(.9),v()), (v(0,1),v(0,1))]
    result = rs.assess(label,pairs,{1:v()})
    assert result.mixed and result.lines == {0,2,3}


@pytest.mark.parametrize("angles", [(0,2,45,88,90), (0,90,45,2,88)])
def test_ambiguous_enrolment(angles):
    label = rs.plan([cue(i*4) for i in range(5)])[0]["S"]
    pairs = [(v(math.cos(math.radians(x))),)*2 for x in angles]
    result = rs.assess(label,pairs,{})
    assert result.vector is None and result.mixed


def test_vote_boundaries():
    # Unlike repeated audio, independent probes all contribute to speech share.
    same = [(v(1-i/1000),v()) for i in range(10)]
    def decide(n, score):
        label = rs.plan([cue(i*4) for i in range(n)])[0]["S"]
        return rs.assess(label, same[:n-1]+[(v(score,.8),)*2], {1:v()})
    assert decide(10,.40).mixed
    assert not decide(11,.40).mixed
    assert decide(10,.47).mixed
    assert not decide(10,.51).mixed
    label = rs.plan([cue(i*4) for i in range(10)])[0]["S"]
    near = (v(.47,.8),v(.51,.8))
    assert not rs.assess(label,same[:9]+[near],{1:v()}).mixed


def test_each_turn_needs_independent_profile_evidence():
    pairs = [(v(x),)*2 for x in (.8, .81, .49)]
    label = rs.plan([cue(0), cue(4), cue(8)])[0]["S"]
    assert rs.assess(label, pairs, {1:v()}).key == 1
    result = rs.suggest(label, pairs, {1:v()})
    assert (result.key, result.lines, result.mixed, result.previews) == (1, {0, 1}, True, [0, 1])
    joined = rs.plan([dict(cue(0), end=2), dict(cue(2), end=4), cue(4)])[0]["S"]
    # A sample over two cues counts only while every sample agrees.
    assert rs.suggest(joined, pairs[:2], {1:v()}).lines == {0, 1, 2}
    assert not rs.suggest(joined, [pairs[0], pairs[2]], {1:v()}).lines


def test_only_proven_lines_of_a_shared_label_are_named():
    (a, b, c, d), stranger = ((v(), v(.95+n/100)) for n in range(4)), (v(0),)*2
    label = rs.plan([cue(i*4) for i in range(6)])[0]["S"]
    # Rows 1 and 4 are a stranger and a turn without usable audio.
    pairs = [a, stranger, b, c, None, d]
    result = rs.suggest(label, pairs, {1:v()})
    assert (result.key, result.lines, result.mixed) == (1, {0, 2, 3, 5}, True)
    # A guest inside the profile's range but unlike the host stays unnamed.
    side = [.6, .8]
    (a, b, c, d, e), far = ((v(side[0]+n/100),)*2 for n in range(5)), ([side[0], -side[1]] + [0.]*510,)*2
    assert rs.match(far, {1:v()}) == 1
    assert rs.suggest(label, [a, b, far, c, d, e], {1:v()}).lines == {0, 1, 3, 4, 5}
    # One contradiction does not tell the guest from the host.
    guest, host = (v(.6, -.8),)*2, (v(.6, .8),)*2
    centre = [(v(1-n/1000),)*2 for n in range(6)]
    longer = rs.plan([cue(i*4) for i in range(8)])[0]["S"]
    assert rs.suggest(longer, [host, *centre, guest], {1:v()}).lines == {1, 2, 3, 4, 5, 6}
    # One proven line is no pattern.
    assert not rs.suggest(label, [a] + [stranger]*5, {1:v()}).lines


@pytest.mark.parametrize("hosts,guests,named", [(3, 3, 0), (5, 3, 0), (10, 10, 0), (7, 3, 7)])
def test_two_voices_near_one_profile(hosts, guests, named):
    """Both match the stored voice and contradict each other, in alternating order."""
    side = math.sqrt(1-.36)
    kinds = [n % 2 and n//2 < guests or n >= 2*hosts for n in range(2*max(hosts, guests))]
    kinds = [k for n, k in enumerate(kinds) if n//2 < (guests if n % 2 else hosts)]
    pairs = [(v(.6, -side if guest else side)[:10+n] + [.01] + [0.]*(501-n),)*2 for n, guest in enumerate(kinds)]
    assert kinds.count(True) == guests and all(rs.match(p, {1:v()}) == 1 for p in pairs)
    label = rs.plan([cue(n*4) for n in range(len(kinds))])[0]["S"]
    result = rs.suggest(label, pairs, {1:v()})
    assert len(result.lines) == named and not any(kinds[n] for n in result.lines)

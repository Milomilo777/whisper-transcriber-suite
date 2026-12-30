from pathlib import Path
import json
from threading import Event
from types import SimpleNamespace

import pytest

from app.dialogs import viewer_exports, viewer_voices as ui


def source(tmp_path):
    a = tmp_path / "پادکست.wav"
    a.write_bytes(b"input")
    p = tmp_path / "نسخه.json"
    cues = [dict(start=i*4, end=i*4+4, text=t, speaker="S", words=[dict(speaker="S")])
            for i,t in enumerate(["می‌روم", "ไทย", "عَلِيّ ٢", "你好", "Việt"])]
    p.write_text(json.dumps([None, *cues]), encoding="utf8")
    return ui.Source(str(a), str(p), viewer_exports.file_stamp(str(p)),
                     SimpleNamespace(original_recording=lambda a,p: 3)), cues


def test_unsaved_rename(tmp_path):
    src, saved = source(tmp_path)
    renamed = [dict(row, speaker="王", words=[dict(speaker="王")]) for row in saved]
    ui.verify(src, src.check(), saved, renamed)
    renamed[0]["start"] += 1
    with pytest.raises(ValueError):
        ui.verify(src, src.check(), saved, renamed)


@pytest.mark.parametrize("what", ["audio", "transcript", "history", "cue"])
def test_stale(tmp_path, what):
    src, cues = source(tmp_path)
    identity = src.check()
    if what == "history":
        src.history.original_recording = lambda a,p: None
    elif what == "cue":
        cues[0]["text"] += "X"
    else:
        with open(src.audio if what == "audio" else src.path, "ab") as f:
            f.write(b" ")
    target = tmp_path / "new.json"
    with pytest.raises((ValueError, OSError)):
        ui.verify(src, identity, cues, cues)
    assert not target.exists()


def test_missing_and_offline(tmp_path, monkeypatch):
    src, cues = source(tmp_path)
    monkeypatch.setattr(ui.diarization, "is_available", lambda: False)
    with pytest.raises(FileNotFoundError):
        ui.prepare(src, cues, cues, Event())
    monkeypatch.setattr(ui.diarization, "is_available", lambda: True)
    monkeypatch.setattr(ui.media_audio, "probe_audio_tracks", lambda path: [0, 1])
    with pytest.raises(ValueError):
        ui.prepare(src, cues, cues, Event())
    monkeypatch.setattr(ui.media_audio, "probe_audio_tracks", lambda path: [0])
    monkeypatch.setattr(ui.media_audio, "audio_delay", lambda path: 0)
    monkeypatch.setattr(ui.speech_collect, "_read_packet_clock", lambda *a, **kw: (False, False))
    monkeypatch.setattr(ui.voices, "analyse", lambda *a: ["offline"])
    assert ui.prepare(src, cues, cues, Event())[3] == ["offline"]


def test_disk_full(tmp_path, monkeypatch):
    src, cues = source(tmp_path)
    def full(*args, **kwargs):
        raise OSError
    monkeypatch.setattr(ui.voices, "remember", full)
    review = fake_review(src, cues)
    with pytest.raises(OSError):
        ui.Review.enrol(review, "Name")
    assert not review.catalog
    assert json.loads(open(src.path, "rb").read()) == [None, *cues]


def fake_review(src, cues):
    review = SimpleNamespace(source=src, identity=src.check(), current=lambda: True,
                             project="A", original=cues, cues=cues,
                             results={"Name": SimpleNamespace(vector=[1.]+[0.]*511)},
                             saved=SimpleNamespace(current=lambda: 1), catalog={})
    review.status = SimpleNamespace(configure=lambda **kw: None)
    review.update_book = lambda book: setattr(review, "catalog", book)
    review.run = lambda job, done, **kw: done(job())
    return review


def test_commit_needs_no_reload(monkeypatch, tmp_path):
    monkeypatch.setattr(ui.voices, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ui.voices, "catalog", lambda: pytest.fail("reload after commit"))
    src, cues = source(tmp_path)
    review = fake_review(src, cues)
    ui.Review.enrol(review, "Name")
    assert review.catalog["A"][0].name == "Name"
    ui.Review.remove(review)
    assert not review.catalog


def test_exit_stops_analysis():
    stop = Event()
    finished = Event()
    finished.set()
    ui._analyses[stop] = finished
    try:
        ui.stop_for_exit(1)
        assert stop.is_set()
    finally:
        ui._analyses.pop(stop, None)


def test_bad_clock(tmp_path, monkeypatch):
    src, cues = source(tmp_path)
    monkeypatch.setattr(ui.diarization, "is_available", lambda: True)
    monkeypatch.setattr(ui.media_audio, "probe_audio_tracks", lambda path: [0])
    monkeypatch.setattr(ui.media_audio, "audio_delay", lambda path: 0)
    monkeypatch.setitem(ui.speech_collect._clocks, src.audio, (False, False))
    monkeypatch.setattr(ui.speech_collect, "_read_packet_clock", lambda *a, **kw: (True, False))
    monkeypatch.setattr(ui.voices, "analyse", lambda *a: pytest.fail("stale clock"))
    with pytest.raises(ValueError):
        ui.prepare(src, cues, cues, Event())


def test_failed_group_switch():
    previous = {"A": object()}
    review = SimpleNamespace(labels={"A": object()}, pairs=[], project="B", catalog={}, results=previous)
    review.draw = lambda results: setattr(review,"results",results)
    review.run = lambda job, done: None
    ui.Review.score(review)
    assert not review.results


def test_mixed_name_warning():
    assert ui.row_status(True, True) == ui._("Possible mix. Rename manually.")
    assert ui.row_status(True, False) == ui._("Remembered")
    assert ui.row_status(False, False) == ui._("Unknown")


def test_apply_guards(tmp_path, monkeypatch):
    src, cues = source(tmp_path)
    review = fake_review(src, cues)
    edits = []
    review.viewer = SimpleNamespace(_apply_speaker_names=lambda names, *, preserve_foreign: edits.append(names) if preserve_foreign else None)
    review.suggestions = {"S": "Name"}
    review.results = {"S": SimpleNamespace(lines={0,1})}
    review.ticks = {"S": SimpleNamespace(get=lambda: True)}
    review.labels = {"S": object(), "Name": object()}
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: False)
    ui.Review.apply(review)
    assert not edits
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: kw["default"] == "no")
    monkeypatch.setattr(ui.voices, "catalog", lambda: {"A": [object()]})
    with pytest.raises(ValueError):
        ui.Review.apply(review)
    monkeypatch.setattr(ui.voices, "catalog", lambda: {})
    current = iter([True,False])
    review.current = lambda: next(current)
    ui.Review.apply(review)
    assert not edits
    review.current = lambda: True
    ui.Review.apply(review)
    assert edits == [{0:"Name",1:"Name"}]
    with open(src.audio, "ab") as f:
        f.write(b"bad")
    with pytest.raises(ValueError):
        ui.Review.apply(review)
    assert len(edits) == 1


def test_word_only_merge(tmp_path, monkeypatch):
    src, cues = source(tmp_path)
    cues[1]["words"].append({"speaker":" می‌نا "})
    Path(src.path).write_text(json.dumps(cues), encoding="utf8")
    src = ui.Source(src.audio, src.path, ui.viewer_exports.file_stamp(src.path), src.history)
    review = fake_review(src, cues)
    review.suggestions = {"S": "می‌نا"}
    review.results = {"S": SimpleNamespace(lines={0,1})}
    review.ticks = {"S": SimpleNamespace(get=lambda: True)}
    review.labels = {"S": object()}
    review.viewer = SimpleNamespace(_apply_speaker_names=lambda *a, **k: pytest.fail("merged"))
    asked = []
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: asked.append(kw["default"]))
    ui.Review.apply(review)
    assert asked == ["no"]

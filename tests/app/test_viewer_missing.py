"""Walk through a whole-file review with the viewer's actual history."""
import time
import tkinter as tk
from types import SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv, viewer_missing as ui
from core import config


def pump(widget):
    until = time.monotonic() + 6
    while widget.timer and time.monotonic() < until:
        widget.update()
        time.sleep(.01)
    assert not widget.timer
    widget.update()


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    root = tk.Tk()
    root.withdraw()
    root.app_config = config.load_config(fetch_online=False)
    v = tk.Toplevel(root)
    p = tmp_path / "می‌روم.wav"
    p.write_bytes(b"source")
    v.media_path = str(p)
    v.json_path = str(p.with_suffix(".json"))
    v._chosen_audio_track = lambda: 1
    v._app_config = lambda: root.app_config
    v._insert_reading_text = tv.TranscriptViewer._insert_reading_text
    v._cue_drafts = set()
    v._closing = v._dirty = False
    v.segments = [dict(start=2, end=5, text="می‌روم ۱۲", words=[{"word": "old"}], audio_track=1)]
    v._apply_edit = tv.TranscriptViewer._apply_edit.__get__(v)
    v._show_edit_revision = lambda rows: setattr(v, "segments", rows)
    monkeypatch.setattr(ui, "_model", lambda cfg: "local")
    monkeypatch.setattr(ui.reread, "run", lambda request, cancel: [
        dict(index=None, start=0, end=2, text="Welcome, Sara."),
        dict(index=0, start=2, end=5, text="می‌روم ۱۳"),
        dict(index=None, start=5, end=9, text="Thanks.")])
    ui.show(v)
    try:
        pump(v._reread)
        yield v
    finally:
        root.destroy()


def test_take_keep_edit_undo(viewer, monkeypatch):
    win = viewer._reread
    assert len(win.items) == 3 and len(viewer.segments) == 1
    win.take.invoke()
    pump(win)
    assert viewer.segments[0]["audio_track"] == 1 and win.items[1]["index"] == 1
    assert win.status.cget("text")
    monkeypatch.setattr(tv, "EditCueDialog", lambda *a: SimpleNamespace(result="می‌روم ۱۴"))
    win.edit_btn.invoke()
    pump(win)
    assert viewer.segments[1]["text"] == "می‌روم ۱۴" and "words" not in viewer.segments[1]
    win.keep.invoke()
    assert len(viewer.segments) == 2 and win.take.instate(["disabled"])
    assert viewer._edit_history.undo()[1]["words"]
    assert len(viewer._edit_history.undo()) == 1


@pytest.mark.parametrize("change", ["revision", "track", "file", "content", "cancel"])
def test_stale_and_cancel(viewer, change):
    win = viewer._reread
    win.take.invoke()
    if change == "revision":
        viewer.segments = viewer.segments.copy()
    elif change == "track":
        viewer._chosen_audio_track = lambda: 0
    elif change == "file":
        viewer.json_path += ".copy"
    elif change == "content":
        win.stamp = None
    else:
        win.destroy()
        viewer.update()
        assert viewer._reread is None
        ui.show(viewer)
        pump(viewer._reread)
        assert len(viewer._reread.items) == 3
    if change != "cancel":
        pump(win)
        assert win.take.instate(["disabled"])
    assert len(viewer.segments) == 1


def test_offline_missing_model(monkeypatch):
    monkeypatch.setattr(ui.rr, "choices", lambda cfg: [])
    assert ui._model({}) == ""


def test_numeric_and_name_changes():
    assert not ui.warning("می‌روم ۱۲", "می‌روم ۱۲")
    assert ui.warning("Ali ۱۲", "Ali ۱۳") == ui._("Check numbers")
    assert ui.warning("Ali ۱۲", "Sara ۱۲") == ui._("Check names")
    assert ui.warning("東京", "大阪") == ui._("Check names")


def test_take_save_reopen(viewer, monkeypatch):
    import json
    from pathlib import Path
    v = viewer
    path = Path(v.json_path)
    path.write_text(json.dumps(v.segments), encoding="utf-8")
    v._disk_stamp = tv._file_stamp(v.json_path)
    v._confirm_legacy_exports = False
    v._mark_unsaved = lambda: None
    exported = []
    v._queue_exports = exported.append
    monkeypatch.setattr(tv, "notify", lambda *args: None)
    win = v._reread
    win.take.invoke()
    pump(win)
    win.take.invoke()
    pump(win)
    v._dirty = True
    tv.TranscriptViewer._save_changes(v)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == json.loads(exported[0])
    assert [r["text"] for r in data] == ["Welcome, Sara.", "می‌روم ۱۳"]
    assert "words" not in data[1]
    assert Path(v.media_path).read_bytes() == b"source"


def test_cancel_while_reading(viewer, monkeypatch):
    from threading import Event
    viewer._reread.destroy()
    started, stopped = Event(), Event()

    def scan(*args):
        started.set()
        if args[-1].wait(3):
            stopped.set()
        return None, False, []

    monkeypatch.setattr(ui, "_check", scan)
    ui.show(viewer)
    assert started.wait(1)
    viewer._reread.close_btn.invoke()
    assert stopped.wait(1)
    assert len(viewer.segments) == 1


def test_reject_wrong_track_before_child(monkeypatch):
    from threading import Event
    monkeypatch.setattr(ui.rr, "_recording", lambda _: (1,))
    monkeypatch.setattr(ui.reread, "run", lambda *a: pytest.fail("wrong track reached decoder"))
    with pytest.raises(ValueError):
        ui._check("test.wav", 1, [dict(start=0, end=1, audio_track=0)], {}, None, "", None, Event())


def test_bad_suggestion_keeps_other_reviews(monkeypatch):
    from threading import Event

    revision = [dict(start=2, end=5, text="old")]
    gap = dict(index=None, start=0, end=2, text="")
    change = dict(index=0, start=2, end=5, text="می‌روم ۱۲", language="fa")
    monkeypatch.setattr(ui.rr, "_recording", lambda _: (1,))
    monkeypatch.setattr(ui, "_model", lambda cfg: "local")

    def check(reply):
        monkeypatch.setattr(ui.reread, "run", lambda *a: reply)
        return ui._check("test.wav", 0, revision, {}, None, "", None, Event())[2]

    for bad in (None, {}, dict(change, text=[]), dict(change, text="\ud800"), dict(change, index=False),
                dict(change, index=-1), dict(change, index=1), dict(change, end=4),
                dict(gap, start=float("nan")), dict(gap, end=0), dict(change, language=[]),
                dict(gap, start=1, end=3, text="wrong"), dict(gap, text="   ")):
        assert check([gap, bad, change]) == [gap, change]
    assert check([]) == []
    for broken in ([None], {}):
        with pytest.raises(ValueError):
            check(broken)


def test_restore_navigation_on_conflicting_insert():
    from unittest.mock import Mock
    review = Mock(at=0, stamp=1, revision=[dict(start=2, end=5)], track=0,
                  items=[dict(index=None, start=1, end=3, text="wrong")])
    ui.Review.apply_checked(review, 1)
    review.render.assert_called_once()
    review.viewer._apply_edit.assert_not_called()


def test_source_changed_before_check(tmp_path, monkeypatch):
    from threading import Event
    from app.dialogs import share_page
    media = tmp_path / "clip.wav"
    media.write_bytes(b"first")
    source = share_page.export_source(str(media), sample=False)
    media.write_bytes(b"different recording")
    monkeypatch.setattr(ui.reread, "run", lambda *a: pytest.fail("replacement reached decoder"))
    with pytest.raises(OSError):
        ui._check(str(media), 0, [], {}, None, "", source, Event())


def test_empty_history_track_and_language(monkeypatch):
    from threading import Event
    sent = []
    history = SimpleNamespace(matched_run_options=lambda *a: {"audio_track": 2, "languages": ["ja", "en"], "clip_start": 4, "clip_end": 9})
    monkeypatch.setattr(ui.rr, "_recording", lambda _: (1,))
    monkeypatch.setattr(ui, "_model", lambda cfg: "")
    monkeypatch.setattr(ui.reread, "run", lambda request, cancel: sent.append(request) or [])
    ui._check("clip.wav", None, [], {}, history, "clip.json", None, Event())
    assert sent[0]["track"] == 2 and sent[0]["languages"] == ["ja", "en"]
    assert sent[0]["begin"] == 4 and sent[0]["limit"] == 9
    ui._check("clip.wav", None, [dict(start=1, end=3, text="Bonjour")], {}, None, "other.json", None, Event())
    assert sent[1]["track"] is None and not sent[1]["rows"][0]["language"]


def test_edit_save_survives_close(viewer, monkeypatch):
    win = viewer._reread
    monkeypatch.setattr(tv, "EditCueDialog", lambda *a: SimpleNamespace(result="نویسه"))
    win.edit_btn.invoke()
    win.close_btn.invoke()
    pump(win)
    assert viewer.segments[0]["text"] == "نویسه"


def test_wait_for_recovery(viewer):
    from threading import Event
    win = viewer._reread
    store = SimpleNamespace(idle=Event(), failed=False)
    viewer._recovery = SimpleNamespace(_snapshot=lambda: None, store=store)
    win.take.invoke()
    deadline = time.monotonic()+2
    while len(viewer.segments) == 1 and time.monotonic() < deadline:
        win.update()
    assert win.at == 0
    store.failed = True
    store.idle.set()
    pump(win)
    assert len(viewer.segments) == 2 and "Save" in win.status.cget("text")


def test_changed_during_history(tmp_path, monkeypatch):
    from threading import Event
    media = tmp_path / "m.wav"
    media.write_bytes(b"first")
    def lookup(*args):
        media.write_bytes(b"replacement")
        return {}
    monkeypatch.setattr(ui, "_model", lambda cfg: "")
    monkeypatch.setattr(ui.reread, "run", lambda *a: [])
    with pytest.raises(ValueError):
        ui._check(str(media), 0, [], {}, SimpleNamespace(matched_run_options=lookup), "m.json", None, Event())


def test_same_script_pair(monkeypatch):
    from threading import Event
    history = SimpleNamespace(matched_run_options=lambda *a: {"languages": ["en", "fr"]})
    sent = []
    monkeypatch.setattr(ui.rr, "_recording", lambda _: (1,))
    monkeypatch.setattr(ui, "_model", lambda cfg: "")
    monkeypatch.setattr(ui.reread, "run", lambda request, cancel: sent.append(request) or [])
    ui._check("x.wav", 0, [dict(start=0, end=3, text="Bonjour")], {}, history, "x.json", None, Event())
    assert not sent[0]["rows"][0]["language"]


def test_edit_unchanged_language(viewer, monkeypatch):
    win = viewer._reread
    win.keep.invoke()
    win.items[1]["language"] = "fa"
    monkeypatch.setattr(tv, "EditCueDialog", lambda v, text: SimpleNamespace(result=text))
    win.edit_btn.invoke()
    pump(win)
    assert viewer.segments[0]["language"] == "fa"


def test_infer_only_between_distinct_known_scripts(monkeypatch):
    from threading import Event
    sent = []
    monkeypatch.setattr(ui.rr, "_recording", lambda _: (1,))
    monkeypatch.setattr(ui, "_model", lambda cfg: "")
    monkeypatch.setattr(ui.reread, "run", lambda request, cancel: sent.append(request) or [])
    for pair, expected in [(["ar", "fa"], None), (["en", "fa"], "en")]:
        history = SimpleNamespace(matched_run_options=lambda *a: {"languages": pair})
        ui._check("test.wav", 0, [dict(start=0, end=3, text="English")], {}, history, "", None, Event())
        assert sent[-1]["rows"][0]["language"] == expected

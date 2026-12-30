"""Picture cues keep their identity across filters, edits and fresh-copy saves."""
from io import BytesIO
import threading
import tkinter as tk

from PIL import Image
import pytest


@pytest.fixture
def review(monkeypatch, tmp_path):
    import gc
    from app.dialogs import picture_review, transcript_viewer as tv
    from core.media_audio import repair_identity
    from core.picture_subtitles import Result

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    gc.collect()  # Finalize earlier Tk variables here, before starting the draft reader.
    root = tk.Tk()
    png = BytesIO()
    Image.new("L", (320, 40), "white").save(png, format="PNG")
    rows = [dict(start=i // 2 * 4, end=i // 2 * 4 + 3, text=word, doubtful=i != 1,
                 x=8, y=i * 95, width=640, height=360, w=320, h=40, png=png.getvalue(),
                 forced=i == 0) for i, word in enumerate(("?", "one", "two"))]
    path = tmp_path / "draft.srt"
    path.write_bytes(b"untouched")
    source = tmp_path / "film.mkv"
    source.write_bytes(b"original")
    result = Result(source, repair_identity(source), rows, [path])
    try:
        viewer = picture_review.open_review(root, result)
        root.update()
        assert isinstance(viewer, tv.TranscriptViewer)
        yield viewer, viewer._pictures, result
    finally:
        root.destroy()


def test_filtered_edit_saves_all_with_same_time_and_distinct_positions(review, monkeypatch):
    from core import picture_subtitles

    v, p, result = review
    calls = []

    def publish(source, rows):
        calls.append((source, rows, threading.current_thread()))
        return [source.source.with_suffix(".srt"), source.source.with_suffix(".ass")]

    monkeypatch.setattr(picture_subtitles, "publish", publish)
    assert v.filtered_indices == [0, 1, 2]
    assert p.photo and v.tree.focus() == "0"
    v._star.invoke()
    v.update()
    assert v.filtered_indices == [0, 2]
    p.box.insert("end", " sign")
    p.x.set("17")
    p.step(1)
    v.update()
    assert p.box.get("1.0", "end-1c") == "two"
    p.box.insert("end", "\nagain")
    v._save_changes()
    assert not v._dirty and len(calls) == 1
    source, rows, worker = calls[0]
    assert source is result and worker is not threading.current_thread()
    assert [row["text"] for row in rows] == ["? sign", "one", "two\nagain"]
    assert [row["x"] for row in rows] == [17, 8, 8]
    assert result.rows[0]["text"] == "?" and result.paths[0].read_bytes() == b"untouched"


def test_failed_save_and_cancel_exit_keep_drafts(review, monkeypatch):
    from app.dialogs import transcript_viewer as tv
    from core import picture_subtitles

    v, p, _ = review
    errors = []
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda *a, **kw: None)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: errors.append(a))
    monkeypatch.setattr(picture_subtitles, "publish", lambda *a: (_ for _ in ()).throw(OSError()))
    p.box.insert("end", " draft")
    v.update()
    assert v in tv.dirty_viewers() and not tv.confirm_unsaved_before_exit()
    v._on_close()
    assert v.winfo_exists()
    v._save_changes()
    assert errors and v._dirty and p.box.get("1.0", "end-1c") == "? draft"


def test_edits_while_writing_remain_unsaved(review, monkeypatch):
    from core import picture_subtitles

    v, p, result = review
    monkeypatch.setattr(picture_subtitles, "publish", lambda *_: result.paths)
    p.box.insert("end", " old")
    v.after(0, lambda: p.box.insert("end", " new"))
    v._save_changes()
    assert v._dirty and v.segments[0]["text"] == "? old new"


def test_invalid_position_in_hidden_row_can_be_fixed_and_saved_on_exit(review, monkeypatch):
    from app.dialogs import transcript_viewer as tv

    v, p, result = review
    errors = []
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: errors.append(a))
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda *a, **kw: True)
    p.x.set("999")
    v.search_var.set("missing")
    assert v.filtered_indices == []
    v._save_changes()
    assert errors and v._dirty and p.index == 0 and p.x.get() == "999"
    p.x.set("120")
    p.box.insert("end", " corrected")
    v._on_close()
    assert not v.winfo_exists()
    folder = result.source.parent
    assert result.paths[0].read_bytes() == b"untouched"
    srt, = [path for path in folder.glob("*.srt") if path != result.paths[0]]
    ass, = folder.glob("*.ass")
    assert "? corrected" in srt.read_text("utf-8")
    assert r"\pos(280,20)" in ass.read_text("utf-8")


def test_draft_and_new_target(review, monkeypatch):
    from app.dialogs import viewer_recovery
    from core import picture_subtitles
    v, p, result = review
    p.box.insert("end", " edited")
    p.x.set("27")
    v.update()
    p.snapshot()
    assert p.store.idle.wait(4)
    monkeypatch.setattr(viewer_recovery, "pid_alive", lambda _: False)
    from app.dialogs.picture_review import recovery_store
    store = recovery_store(result)
    data = store.read()
    assert data and data[0][0]["text"] == "? edited" and str(data[0][0]["x"]) == "27"
    assert recovery_store(picture_subtitles.Result(result.source, result.identity, result.rows, track=9)).read() is None
    v._save_changes()
    assert v.json_path.endswith("film.srt") and "film.srt" in v.title()
    assert p.store.idle.wait(4)
    assert store.read() is None


def test_reopen_crash_copy(review, monkeypatch):
    from app.dialogs import transcript_viewer as tv
    v, p, _result = review
    assert p.ready.wait(5)
    v.after_cancel(p.timer)
    p.found = ([dict(text="corrected", x=30, y=60) for _i in v.segments], None)
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *args, **kw: True)
    p.tick()
    assert v._dirty and p.box.get("1.0", "end-1c") == "corrected"
    assert p.x.get() == "30" and p.y.get() == "60"
    assert p.store.idle.wait(5)

import json
import time
import tkinter as tk
import pytest

from app.dialogs import transcript_viewer as tv


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    root = tk.Tk()
    path = tmp_path / "گفت‌وگو.json"
    path.write_text(json.dumps([{"text":"one", "start":0, "end":1},
                                {"text":"第二", "start":1, "end":2}]), encoding="utf-8")
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    item = tv.TranscriptViewer(root, str(path))
    item._show_cue_list()
    root.update()
    try:
        yield item
    finally:
        root.destroy()


def test_large_revision(viewer):
    viewer.segments = [{"text": "Interview line", "start": i, "end": i+1} for i in range(4000)]
    viewer._populate_listbox()
    viewer._correct_by_ear(10)
    viewer.update_idletasks()
    t = time.monotonic()
    viewer._ear.box.delete("1.0", "end")
    viewer._ear.box.insert("1.0", "Corrected line")
    viewer._ear.step(1)
    assert not viewer._fix_strip._busy  # let Tk show the next row before scanning 4,000 lines
    print("Enter ms", round((time.monotonic()-t)*1000))
    viewer.update_idletasks()
    print("4000 lines ms", round((time.monotonic()-t)*1000))
    assert viewer.segments[10]["text"] == "Corrected line"
    viewer._ensure_quality()
    assert viewer._qc_snapshot[1][10]["text"] == "Corrected line"


def test_enter_keeps_one_line(viewer):
    other = viewer.segments[1]
    viewer._correct_by_ear()
    ear = viewer._ear
    ear.box.insert("end", " more")
    ear.step(1)
    assert viewer.segments[0]["text"] == "one more"
    assert viewer.segments[1] is other and ear.index == 1
    viewer._undo_edit()
    assert viewer.segments[0]["text"] == "one"


def test_recovery_is_separate_and_bound_to_saved_bytes(tmp_path, monkeypatch):
    from app.dialogs.viewer_recovery import Recovery
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    source = tmp_path / "سخن.json"
    source.write_bytes(b"[]")
    stamp = tv._file_stamp(str(source))
    changes = [{"text": "می‌روم"}]
    first = Recovery(str(source), stamp)
    first.submit(changes, (0, "می‌روم!"))
    assert first.idle.wait(5)
    assert source.read_bytes() == b"[]"
    second = Recovery(str(source), stamp)
    monkeypatch.setattr("app.dialogs.viewer_recovery.pid_alive", lambda pid: False)
    assert second.read() == (changes, (0, "می‌روم!"))
    source.write_bytes(b"[ ]")
    assert Recovery(str(source), tv._file_stamp(str(source))).read() is None
    first.submit(None, None)
    assert first.idle.wait(5)
    assert second.read() is None


@pytest.mark.parametrize("text", ["می‌روم", "hello", "汉字", "ภาษาไทย", "مرحبا", "Việt Nam"])
def test_composition_and_row_equivalence(viewer, text, monkeypatch):
    from app.dialogs import viewer_ear
    viewer.segments[0]["words"] = [{"word":"one","probability":.2}]
    viewer._populate_listbox()
    viewer._correct_by_ear(0)
    ear = viewer._ear
    ear.box.delete("1.0", "end")
    ear.box.insert("1.0", text)
    monkeypatch.setattr(viewer_ear, "composing", lambda box: True)
    event = tk.Event()
    event.char = "\r"
    ear.enter(event, 1)
    assert not viewer._dirty and ear.index == 0
    monkeypatch.setattr(viewer_ear, "composing", lambda box: False)
    ear.enter(event, 1)
    assert viewer.segments[0]["text"] == text
    assert "words" not in viewer.segments[0]
    def snapshot():
        return ([viewer.tree.item(i) for i in viewer.tree.get_children()],
                viewer.filtered_indices[:], viewer._flagged_indices[:], viewer._qc_issues[:])
    actual = snapshot()
    viewer._populate_listbox()
    assert actual == snapshot()


def test_draft_never_moves_to_another_line(viewer, monkeypatch):
    from app.dialogs import viewer_ear
    monkeypatch.setattr(viewer_ear, "notify", lambda *a: None)
    viewer._correct_by_ear()
    viewer._ear.box.insert("end", " typed")
    viewer._show_edit_revision(viewer.segments[1:])
    viewer._ear.step(1)
    assert viewer.segments[0]["text"] == "第二"
    assert viewer._ear.has_changes()


def test_line_end_and_overlap():
    from app.dialogs.viewer_ear import bounds
    assert bounds([{"start": 0, "end": 1}, {"start": 1}], 0) == (0, 1.05)
    assert bounds([{"start": 0, "end": 1}, {"start": .7}], 0) == (0, 1.15)
    assert bounds([{"start": -1, "end": 1}], 0) is None


def test_draft_survives_undo_and_bulk_conflict(viewer, monkeypatch):
    viewer._apply_cue_text(0, "another", "Edit")
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", " typed")
    monkeypatch.setattr(tv, "notify", lambda *a: None)
    viewer._undo_edit()
    assert viewer._ear.draft() == (0, "another typed")
    assert viewer.segments[0]["text"] == "another"
    viewer._apply_edit(viewer.segments[1:], "Delete")
    assert viewer._ear.draft() == (0, "another typed")
    assert len(viewer.segments) == 2


def test_recovered_typing_is_not_saved_on_open(viewer, monkeypatch):
    from app.dialogs import viewer_recovery
    watch = viewer._recovery
    assert watch.ready.wait(4)
    viewer.after_cancel(watch.timer)
    watch.found = ([dict(viewer.segments[0], text="kept"), viewer.segments[1]], (1, "第二章"))
    monkeypatch.setattr(viewer_recovery.messagebox, "askyesno", lambda *a, **kw: True)
    watch.tick()
    assert viewer._dirty and viewer._ear.draft() == (1, "第二章")
    assert tv._file_stamp(viewer.json_path) == viewer._disk_stamp
    assert viewer.segments[0]["text"] == "kept"


def test_keyboard_replay_and_filters(viewer, monkeypatch):
    from unittest.mock import Mock
    viewer.segments.insert(1, {"text": "hidden", "start": .5, "end": .7})
    viewer.segments[0]["marked"] = viewer.segments[-1]["marked"] = True
    viewer._marked_only.set(True)
    viewer._populate_listbox()
    seek = Mock()
    monkeypatch.setattr(viewer, "_seek_to", seek)
    viewer.vlc_player = Mock()
    viewer.vlc_player.is_playing.return_value = False
    viewer.vlc_player.get_time.return_value = 0
    monkeypatch.setattr(viewer, "_toggle_play", Mock())
    viewer._correct_by_ear()
    ear = viewer._ear
    ear.box.focus_force()
    viewer.update()
    ear.box.event_generate("<Return>")
    viewer.update()
    assert ear.index == 2 and not viewer._dirty
    ear.box.event_generate("<Tab>")
    seek.assert_called_with(.85)
    ear.box.event_generate("<Shift-Return>")
    assert ear.index == 0
    ear.box.event_generate("<Escape>")
    assert viewer._ear is None


def test_recovery_skips_live_session_and_retires_restored_copy(viewer, monkeypatch):
    from app.dialogs import viewer_recovery as recovery
    store = recovery.Recovery(viewer.json_path, viewer._disk_stamp)
    store.submit(viewer.segments, (0, "draft"))
    assert store.idle.wait(4)
    watch = viewer._recovery
    assert watch.ready.wait(4)
    assert watch.store.read() is None
    monkeypatch.setattr(recovery, "pid_alive", lambda pid: False)
    watch.found = watch.store.read()
    monkeypatch.setattr(recovery.messagebox, "askyesno", lambda *a, **kw: True)
    viewer.after_cancel(watch.timer)
    watch.tick()
    assert watch.store.idle.wait(5)
    assert viewer._ear.draft() == (0, "draft")
    assert watch.store.path.exists() and not store.path.exists()


def test_ear_pauses_at_end_without_pending_timer(viewer, monkeypatch):
    from unittest.mock import Mock
    viewer.vlc_player = Mock()
    viewer.vlc_player.is_playing.return_value = False
    viewer.vlc_player.get_time.return_value = 0
    monkeypatch.setattr(viewer, "_toggle_play", Mock())
    viewer._correct_by_ear(0)
    ear = viewer._ear
    viewer.vlc_player.is_playing.return_value = True
    viewer.vlc_player.get_time.return_value = 1050
    ear.after_cancel(ear.timer)
    ear.check()
    assert ear.timer is None and viewer._toggle_play.call_count == 2

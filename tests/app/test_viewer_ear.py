import json
import os
import sys
from pathlib import Path
from threading import current_thread, main_thread
import time
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import Mock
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


def test_keys_after_closing_ear(viewer, monkeypatch):
    errors = []
    monkeypatch.setattr(viewer.master, "report_callback_exception", lambda *args: errors.append(args))
    viewer.bind("<Key>", lambda event: None, add="+")
    before = viewer.bind("<Key>")
    for draft in ("hello", "می‌روم"):
        viewer._correct_by_ear(0, draft)
        viewer.update()
        # The sibling box can go first while a layout callback is still pending.
        viewer._ear.box.destroy()
        viewer._ear.view.follow()
        viewer._ear.finish()
        viewer.tree.focus_force()
        viewer.update()
        viewer.tree.event_generate("<KeyPress-Down>", state=0x40008)
        viewer.update()
        assert not errors
        assert viewer.bind("<Key>") == before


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


def test_adjacent_edit_rebinds_only_the_cleaned_edge(viewer):
    viewer.segments[1]["split_boundary"] = {"edge": "e第", "separator": ""}
    viewer._correct_by_ear(1)
    ear = viewer._ear
    ear.box.insert("end", "章")
    viewer._apply_cue_text(0, "第三", "Edit")
    assert viewer.segments[0]["text"] == "第三"
    assert "split_boundary" not in viewer.segments[1]
    assert ear.draft() == (1, "第二章")
    ear.step(-1)
    assert viewer.segments[1]["text"] == "第二章"


def test_moved_draft_keeps_its_line_number(viewer):
    viewer._correct_by_ear(1)
    ear = viewer._ear
    ear.box.insert("end", "章")
    viewer._apply_edit(viewer.segments[1:], "Delete first")
    assert ear.draft() == (0, "第二章")
    assert ear.counter.cget("text") == "1 / 1"


@pytest.mark.parametrize("answer", [True, False, None])
def test_choose_before_opening_another_editor(viewer, monkeypatch, answer):
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", " دو")
    editor = Mock()
    editor.return_value.result = None
    monkeypatch.setattr(tv, "EditCueDialog", editor)
    ask = Mock(return_value=answer)
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", ask)
    viewer._edit_cue_text(0)
    ask.assert_called_once()
    if answer is None:
        editor.assert_not_called()
        assert viewer._ear.draft() == (0, "one دو")
    else:
        editor.assert_called_once_with(viewer, "one دو" if answer else "one")


def test_only_accepted_text_is_offered(viewer, monkeypatch):
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", " typed")
    monkeypatch.setattr(tv, "notify", Mock())
    monkeypatch.setattr(viewer._fix_strip, "offer", Mock())
    assert not viewer._commit_cue_text(0, "rejected")
    viewer._fix_strip.offer.assert_not_called()
    viewer._ear.step(1)
    viewer._fix_strip.offer.assert_called_once_with(0, "one", "one typed")


@pytest.mark.parametrize("decision", ["clean", "keep", "drop", "cancel"])
def test_filtered_jump_resolves_ear_before_audio(viewer, monkeypatch, decision):
    viewer._correct_by_ear(0)
    viewer.update()
    if decision != "clean":
        viewer._ear.box.insert("end", " گفت‌وگو")
    ask = Mock(return_value={"keep": True, "drop": False}.get(decision))
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", ask)
    monkeypatch.setattr(viewer, "_seek_to", Mock())
    viewer.search_var.set("第二")
    viewer._refilter()
    viewer.tree.focus("1")
    viewer.tree.selection_set("1")
    viewer.update()
    if decision == "cancel":
        viewer._seek_to.assert_not_called()
        assert viewer._ear.draft() == (0, "one گفت‌وگو")
        assert viewer.tree.selection() != ("1",)
    else:
        viewer._seek_to.assert_called_with(1)
        viewer._correct_by_ear()
        assert viewer._ear.index == 1
        assert viewer.segments[0]["text"] == ("one گفت‌وگو" if decision == "keep" else "one")
    assert ask.call_count == int(decision != "clean")


def test_command_switches_to_requested_line_without_select_event(viewer):
    viewer._correct_by_ear(0)
    viewer._correct_by_ear(1)
    assert viewer._ear.index == 1


@pytest.mark.parametrize("route", ["chapter", "popup", "skip", "read", "slider", "restart"])
def test_cancel_jump_keeps_ear_and_audio_together(viewer, monkeypatch, route):
    viewer._correct_by_ear(1 if route == "restart" else 0)
    viewer._ear.box.insert("end", " می‌روم")
    viewer.update()
    ask = Mock(return_value=None)
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", ask)
    monkeypatch.setattr(viewer, "_seek_to", Mock())
    if route == "chapter":
        viewer.chapters = [{"start": 1}]
        viewer._chapters_tree = Mock()
        viewer._chapters_tree.focus.return_value = "0"
        viewer._on_chapter_select(None)
    elif route == "popup":
        viewer._row_menu = Mock()
        monkeypatch.setattr(viewer.tree, "identify_row", lambda y: "1")
        viewer._on_segment_right_click(Mock())
        viewer._row_menu.tk_popup.assert_not_called()
    elif route in ("skip", "slider", "restart"):
        viewer.vlc_player = Mock()
        viewer._vlc_bind_pending = False
        monkeypatch.setattr(viewer, "_playhead_ms", lambda: 250)
        monkeypatch.setattr(viewer, "_length_ms", lambda: 2000)
        if route == "skip":
            viewer._skip(1250)
        elif route == "slider":
            viewer.seek_var.set(tv._fraction_to_slider(.75))
            viewer._on_seek_release(None)
        else:
            viewer._restart()
    else:
        viewer._reading_enabled.set(True)
        viewer._toggle_reading()
        assert not viewer._reading_enabled.get()
    ask.assert_called_once()
    viewer._seek_to.assert_not_called()
    assert viewer._ear.draft() == ((1, "第二 می‌روم") if route == "restart" else (0, "one می‌روم"))


def test_seek_inside_ear_line_does_not_interrupt_typing(viewer, monkeypatch):
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", " Việt")
    ask = Mock(return_value=None)
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", ask)
    viewer.vlc_player = Mock()
    monkeypatch.setattr(viewer, "_playhead_ms", lambda: 250)
    monkeypatch.setattr(viewer, "_length_ms", lambda: 2000)
    monkeypatch.setattr(viewer, "_seek_to", Mock())
    viewer._skip(500)
    ask.assert_not_called()
    viewer._seek_to.assert_called_once_with(.75)
    assert viewer._ear.draft() == (0, "one Việt")


def test_rejected_commit_never_advances(viewer, monkeypatch):
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", " مرحبا")
    monkeypatch.setattr(viewer, "_commit_cue_text", lambda *a: False)
    viewer._ear.step(1)
    assert viewer._ear.draft() == (0, "one مرحبا")


def test_save_cannot_retire_pending_typing(viewer, monkeypatch):
    viewer._apply_cue_text(0, "edited", "Edit")
    viewer._correct_by_ear(1)
    viewer._ear.box.insert("end", "章")
    monkeypatch.setattr(tv, "notify", Mock())
    watch = viewer._recovery
    viewer.after_cancel(watch.timer)
    watch.tick()
    assert watch.store.idle.wait(5)
    viewer._save_changes()
    assert watch.store.idle.wait(5)
    assert json.loads(watch.store.path.read_bytes())["typing"] == [1, "第二章"]
    assert viewer._dirty
    viewer._ear.step(1)
    viewer._save_changes()
    assert json.loads(Path(viewer.json_path).read_bytes())[1]["text"] == "第二章"


def _finish_check(viewer, watch):
    watch.tick()
    deadline = time.monotonic() + 5
    while watch.checking:
        assert time.monotonic() < deadline
        viewer.update()
        time.sleep(.005)


def _stage_recovery(viewer, monkeypatch, lines, typing=None):
    store = tv.viewer_recovery.Recovery(viewer.json_path, viewer._disk_stamp)
    store.submit(lines, typing)
    assert store.idle.wait(5)
    monkeypatch.setattr(tv.viewer_recovery, "pid_alive", lambda pid: False)
    watch = viewer._recovery
    watch.found = watch.store.read()
    assert watch.found == (lines, typing)


@pytest.mark.parametrize("when", ["before", "during", "edit", "decline_after_edit"])
def test_stale_recovery_never_replaces_another_revision(viewer, monkeypatch, when):
    watch = viewer._recovery
    assert watch.ready.wait(4)
    viewer.after_cancel(watch.timer)
    _stage_recovery(viewer, monkeypatch, [{"text": "obsolete"}])
    source = Path(viewer.json_path)
    original = source.stat()
    checks = []

    def stamp(path):
        checks.append(current_thread() is not main_thread())
        return tv._file_stamp(path)

    monkeypatch.setattr(tv.viewer_recovery, "file_stamp", stamp)
    if when == "before":
        source.write_bytes(source.read_bytes().replace(b"one", b"two"))
        os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))

    def answer(*args, **kwargs):
        if when == "during":
            source.write_bytes(b"[]")
        if when in ("edit", "decline_after_edit"):
            viewer._apply_cue_text(0, "new", "Edit")
        return when != "decline_after_edit"

    ask = Mock(side_effect=answer)
    monkeypatch.setattr(tv.messagebox, "askyesno", ask)
    _finish_check(viewer, watch)
    assert ask.call_count == int(when != "before")
    assert checks == [True] * (2 if when == "during" else 1)
    assert viewer.segments[0]["text"] == ("new" if "edit" in when else "one")
    assert not watch.store.declined
    assert not watch.store.accepted


def test_recovered_typing_is_not_saved_on_open(viewer, monkeypatch):
    from app.dialogs import viewer_recovery
    watch = viewer._recovery
    assert watch.ready.wait(4)
    viewer.after_cancel(watch.timer)
    _stage_recovery(viewer, monkeypatch, [dict(viewer.segments[0], text="kept"), viewer.segments[1]], (1, "第二章"))
    monkeypatch.setattr(viewer_recovery.messagebox, "askyesno", lambda *a, **kw: True)
    _finish_check(viewer, watch)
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
    _finish_check(viewer, watch)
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
    assert ear.timer is None
    viewer._toggle_play.assert_called_once_with()
    viewer.vlc_player.set_pause.assert_called_once_with(1)


def test_ear_menu_is_available_from_reading_and_never_duplicated(viewer):
    viewer.media_path = "talk.wav"
    viewer._reading_enabled.set(True)
    viewer._toggle_reading()
    viewer._refresh_history_menu()
    viewer._refresh_history_menu()
    menu = viewer._edit_menu
    entries = [i for i in range(menu.index("end") + 1)
               if menu.type(i) == "command" and menu.entrycget(i, "label") == "Correct by ear"]
    assert len(entries) == 1
    menu.invoke(entries[0])
    assert viewer._ear.index == 0
    viewer._ear.close()
    viewer.media_path = None
    viewer._refresh_history_menu()
    assert menu.entrycget(entries[0], "state") == "disabled"


def test_compact_transport_keeps_play_speed_and_external_action(viewer):
    from tkinter import ttk

    controls = viewer.play_btn.master
    viewer.minsize(960, 640)
    viewer.geometry("960x640")
    viewer.update()
    buttons = controls.pack_slaves()
    more = next(b for b in buttons if isinstance(b, ttk.Menubutton))
    menu = viewer.nametowidget(more.cget("menu"))
    labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)]
    assert "Open in system player" in labels
    assert any("Restart" in text for text in labels)
    assert viewer._speed_box in buttons and len(buttons) == 3


@pytest.mark.parametrize("first,old,new", [(True, 330, 480), (False, 630, 480), (True, 580, None)])
def test_transcript_starts_with_room_for_its_actions(first, old, new):
    body = Mock()
    body.winfo_width.return_value = 960
    body.panes.return_value = ["text", "media"] if first else ["media", "text"]
    body.sashpos.return_value = old
    tv.TranscriptViewer._give_transcript_room(body, "text")
    assert body.sashpos.call_args.args == ((0, new) if new else (0,))


def test_narrow_viewer_uses_short_tabs_and_restores_full_labels(viewer):
    book = viewer._right_notebook
    viewer._fit_panel_titles(340)
    assert [book.tab(tab, "text") for tab in book.tabs()] == ["Media", "Chapters", "AI", "Quality"]
    viewer._fit_panel_titles(900)
    assert [book.tab(tab, "text") for tab in book.tabs()] == ["Media", "Chapters", "AI Tools", "Subtitle Quality"]


@pytest.mark.parametrize("platform,key", [("darwin", "Return"), ("win32", "Enter")])
def test_ear_buttons_have_a_separate_counter_and_native_hint(viewer, monkeypatch, platform, key):
    from tkinter import ttk
    monkeypatch.setattr("sys.platform", platform)
    viewer._correct_by_ear(0)
    ear = viewer._ear
    controls = [w for w in ear.winfo_children() if isinstance(w, ttk.Frame)
                and any(isinstance(b, ttk.Button) for b in w.winfo_children())]
    assert ear.counter.master not in controls
    assert any(isinstance(w, ttk.Label) and str(w.cget("text")).startswith(key)
               for w in ear.counter.master.winfo_children())


def test_first_mirrored_cue_list_fits_at_high_dpi(viewer):
    # Tk may keep the initial widths when the list is mapped after the reading pane.
    from app.dpi import px
    assert viewer.tree.winfo_reqwidth() <= px(300)
    assert int(viewer.tree.column("speaker", "width")) >= px(125)


def test_device_decoder_and_stopped_player_have_distinct_advice(viewer):
    viewer._sound = Mock(state="Error", length=0)
    viewer.vlc_player = viewer._sound
    viewer._vlc_note = tk.Label(viewer)
    for error, text in [("device", "Check your sound output, then press Play."),
                        ("decode", "Could not play this recording."),
                        ("worker", "The player stopped. Press Play to try again.")]:
        viewer._sound.child.error = error
        viewer._update_position()
        assert viewer._vlc_note.cget("text") == text


def test_linux_vlc_close_keeps_canvas_until_stalled_output_releases(viewer, monkeypatch):
    import threading

    monkeypatch.setattr("sys.platform", "linux")
    unblock = threading.Event()
    entered = threading.Event()
    calls = []
    player = viewer.vlc_player = Mock()
    viewer.vlc_instance = Mock()
    viewer.media_path = "گفت‌وگو.wav"

    def stop():
        calls.append(("stop", threading.current_thread() is threading.main_thread()))
        entered.set()
        unblock.wait(2)

    player.stop.side_effect = stop
    player.release.side_effect = lambda: calls.append(("player", False))
    viewer.vlc_instance.release.side_effect = lambda: calls.append(("instance", False))
    try:
        viewer._on_close()
        assert entered.wait(2)
        viewer.master.update()
        assert calls == [("stop", False)]
        assert viewer.winfo_exists() and not viewer.winfo_ismapped()
        assert tv._OPEN_VIEWERS.get(viewer._registry_key) is not viewer
        viewer._on_close()
    finally:
        unblock.set()
    end = time.monotonic() + 3
    while viewer.winfo_exists() and time.monotonic() < end:
        viewer.master.update()
        time.sleep(.01)
    assert not viewer.winfo_exists()
    assert calls == [("stop", False), ("player", False), ("instance", False)]


@pytest.mark.parametrize("mode", ["all", "current"])
@pytest.mark.parametrize("word,replacement", [("LLMs", "LLM"), ("می‌روم", "می‌رویم"), ("中文", "中文本")])
def test_rejected_replacement_neither_persists_nor_claims_success(viewer, monkeypatch, mode, word, replacement):
    viewer.segments[0]["text"] = word
    viewer.segments[1]["text"] = word
    viewer._populate_listbox()
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", "!")
    monkeypatch.setattr(viewer, "_keep_open_for_cue_draft", lambda: True)
    report = Mock()
    monkeypatch.setattr(tv.messagebox, "showinfo", report)
    dialog = tv.FindReplaceDialog(viewer)
    dialog.find_var.set(word)
    dialog.replace_var.set(replacement)
    dialog.remember_var = tk.BooleanVar(viewer, True)
    remember = Mock(return_value=(True, "kept"))
    monkeypatch.setattr(dialog, "_remember", remember)
    dialog.last_match_idx = dialog.last_match_pos = 0
    replace = dialog.replace_all if mode == "all" else dialog.replace_current
    replace()
    assert [s["text"] for s in viewer.segments] == [word, word]
    assert not viewer._dirty and viewer._ear.has_changes()
    report.assert_not_called()
    remember.assert_not_called()
    viewer._ear.box.delete("end-2c", "end-1c")
    replace()
    assert viewer.segments[0]["text"] == replacement and viewer._dirty
    assert viewer.segments[1]["text"] == (replacement if mode == "all" else word)
    remember.assert_called_once()
    assert report.call_count == (mode == "all")
    viewer._undo_edit()
    assert [s["text"] for s in viewer.segments] == [word, word]


def test_rejected_timestamp_keeps_the_proposed_time(viewer, monkeypatch):
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", "!")
    monkeypatch.setattr(viewer, "_keep_open_for_cue_draft", lambda: True)
    dialog = tv.EditTimestampDialog(viewer, 0)
    dialog.start_var.set("0.2")
    dialog._save()
    assert dialog.winfo_exists() and dialog.start_var.get() == "0.2"
    assert viewer.segments[0]["start"] == 0
    viewer._ear.box.delete("end-2c", "end-1c")
    dialog._save()
    assert not dialog.winfo_exists() and viewer.segments[0]["start"] == .2


@pytest.mark.parametrize("bulk", ["breaks", "fillers"])
def test_rejected_bulk_action_does_not_report_success(viewer, monkeypatch, bulk):
    viewer.language = "en"
    viewer.segments[0]["text"] = "um hello there"
    viewer._correct_by_ear(0)
    viewer._ear.box.insert("end", "!")
    monkeypatch.setattr(viewer, "_keep_open_for_cue_draft", lambda: True)
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr(tv.subtitle_qc, "apply_line_breaks", lambda rows, issues: (
        [dict(rows[0], text="um hello\nthere"), rows[1]], 1))
    notice = Mock()
    monkeypatch.setattr(tv, "notify", notice)
    apply = viewer._apply_all_line_breaks if bulk == "breaks" else viewer._remove_fillers
    apply()
    assert not viewer._dirty
    notice.assert_not_called()
    viewer._ear.box.delete("end-2c", "end-1c")
    apply()
    assert viewer._dirty
    notice.assert_called_once()


def test_save_offers_sibling_in_separate_viewer(viewer, monkeypatch):
    from app.dialogs import viewer_recovery as vr
    monkeypatch.setattr(vr, "pid_alive", lambda pid: False)
    monkeypatch.setattr(vr.messagebox, "askyesno", lambda *a, **k: True)
    original = viewer.segments
    sibling = vr.Recovery(viewer.json_path, viewer._disk_stamp, original)
    sibling.submit([original[0], dict(original[1], text="می‌روم")], (1, "می‌مانم"))
    assert sibling.idle.wait(5)
    viewer._commit_cue_text(0, "ใหม่")
    viewer._save_changes()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        viewer.update()
        copies = [v for v in viewer.master.winfo_children() if isinstance(v, tv.TranscriptViewer) and v != viewer]
        if copies and copies[0]._ear:
            break
        time.sleep(.02)
    copy, = copies
    assert copy.json_path != viewer.json_path
    assert copy.segments[0] == original[0]
    assert copy.segments[1]["text"] == "می‌روم"
    assert copy._ear.draft() == (1, "می‌مانم")
    assert viewer.segments[0]["text"] == "ใหม่" and not viewer._dirty
    assert copy._recovery.store.idle.wait(5) and sibling.path.exists()
    assert copy._ear.commit()
    copy._ear.finish()
    watch = copy._recovery
    copy._save_changes()
    assert watch.store.idle.wait(5) and not sibling.path.exists()
    assert json.loads(Path(copy.json_path).read_bytes())[1]["text"] == "می‌مانم"
    assert json.loads(Path(viewer.json_path).read_bytes())[0]["text"] == "ใหม่"


def test_save_without_writable_draft_folder(viewer, monkeypatch):
    store = viewer._recovery.store
    mkdir = Path.mkdir

    def denied(path, *args, **kwargs):
        if path == store.folder:
            raise PermissionError
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", denied)
    monkeypatch.setattr(tv, "show_error", Mock())
    viewer._commit_cue_text(0, "می‌روم")
    store.submit(viewer.segments, None)
    assert store.idle.wait(5) and store.failed
    viewer._save_changes()
    assert not viewer._dirty
    assert json.loads(Path(viewer.json_path).read_bytes())[0]["text"] == "می‌روم"


@pytest.fixture
def replay(viewer, monkeypatch):
    from app.dialogs import viewer_ear
    viewer._correct_by_ear(1, "می‌شنوم")
    ear = viewer._ear
    player = viewer.vlc_player = Mock()
    player.set_pause.side_effect = lambda value: setattr(player.is_playing, "return_value", not value)
    player.is_playing.return_value = False
    player.get_time.return_value = 0
    monkeypatch.setattr(viewer, "_toggle_play", Mock(side_effect=lambda: setattr(
        player.is_playing, "return_value", not player.is_playing())))
    pending = {}
    monkeypatch.setattr(ear, "after", lambda ms, fn: pending.setdefault(fn, fn))
    monkeypatch.setattr(ear, "after_cancel", pending.pop)
    clock = Mock(return_value=0)
    monkeypatch.setattr(viewer_ear, "monotonic", clock)

    def tick(ms):
        player.get_time.return_value = ms
        assert len(pending) == 1
        pending.popitem()[1]()

    assert not ear.repeat.get()
    ear.repeat.set(True)
    viewer._toggle_play.assert_not_called()
    return ear, player, tick, clock


def test_repeat_cycles(replay):
    ear, player, tick, clock = replay
    ear.replay()
    for _ in range(2):
        tick(2150)  # old position cannot acknowledge a seek
        tick(900)
        tick(2150)
    assert [c.args for c in player.set_time.call_args_list] == [(850,)] * 3
    clock.return_value = 1.01
    tick(2150)
    assert not player.is_playing() and ear.timer is None
    assert player.set_time.call_count == 3


@pytest.mark.parametrize("stop", ["pause", "replace", "close", "error", "lost", "disabled", "invalid"])
def test_repeat_stops(viewer, replay, monkeypatch, stop):
    ear, player, tick, clock = replay
    ear.replay()
    tick(900)
    old = ear.timer
    if stop == "pause":
        ear.toggle()
        monkeypatch.setattr(viewer, "_player_state", lambda: "Paused")
        ear.toggle()
        resumed = ear.timer
        old()
        assert resumed is not None and ear.timer is resumed
        ear.toggle()
    elif stop == "close":
        ear.finish()
        old()
    else:
        if stop == "replace":
            viewer.segments[1] = dict(ear.anchor)
        elif stop == "lost":
            viewer.vlc_player = None
        elif stop == "disabled":
            ear.repeat.set(False)
        elif stop == "invalid":
            ear.anchor["end"] = 0
        else:
            monkeypatch.setattr(viewer, "_player_state", lambda: "Error")
        tick(2150)
    assert ear.timer is None and player.set_time.call_count == 1


@pytest.mark.skipif(sys.platform == "darwin", reason="Windows Alt state")
def test_alt_seek_with_caps_and_num_lock(viewer, replay):
    ear, player, _, _ = replay
    box = ear.box
    box.focus_force()
    viewer.update()
    # Windows reports Alt, Num Lock and Caps Lock together as 0x2000a.
    for state in (0x2000B, 0x2000E):  # Shift, then Control (AltGr)
        box.event_generate("<KeyPress-J>", state=state)
    player.set_time.assert_not_called()
    for key in ("J", "L"):
        box.event_generate(f"<KeyPress-{key}>", state=0x2000A)
    assert [c.args for c in player.set_time.call_args_list] == [(850,), (2150,)]


def test_alt_seek_with_a_persian_layout(replay):
    """The keys keep their place; a layout with Latin letters keeps its own names."""
    ear, player, _, _ = replay

    def press(name, code, state=0x20000):
        return ear.skip_by_place(SimpleNamespace(keysym=name, keycode=code, state=state))

    assert [press("Arabic_teh", 74), press("Arabic_meem", 76)] == ["break", "break"]
    assert [c.args for c in player.set_time.call_args_list] == [(850,), (2150,)]
    for name, code, state in (("j", 74, 0x20000), ("n", 76, 0x20000), ("Arabic_noon", 75, 0x20000),
                              ("Down", 40, 0x60000), ("Arabic_teh", 74, 0x20004)):
        assert press(name, code, state) is None
    assert player.set_time.call_count == 2


def test_seek_in_draft(viewer, replay):
    ear, player, tick, clock = replay
    box = ear.box
    box.focus_force()
    viewer.update()
    box.tag_add("sel", "1.1", "1.3")
    before = ear.draft(), box.index("insert"), box.tag_ranges("sel")
    mod = "Command-Option" if sys.platform == "darwin" else "Alt"
    box.event_generate("<<StartComposition>>")
    box.event_generate(f"<{mod}-j>")
    box.event_generate("<<EndComposition>>")
    box.event_generate("<Control-Alt-l>")
    player.set_time.assert_not_called()
    box.event_generate(f"<{mod}-j>")
    box.event_generate(f"<{mod}-l>")
    assert [c.args for c in player.set_time.call_args_list] == [(850,), (2150,)]
    assert before == (ear.draft(), box.index("insert"), box.tag_ranges("sel"))
    assert viewer.focus_get() == box and not player.is_playing()
    assert not viewer.tree.bind(f"<{mod}-j>")


def test_forward_at_end_repeats_only_after_playback(replay):
    ear, player, tick, clock = replay
    ear.replay()
    tick(900)
    ear.skip(5)
    tick(2150)
    assert [c.args for c in player.set_time.call_args_list] == [(850,), (2150,), (850,)]
    tick(900)
    player.set_time.side_effect = OSError
    tick(2150)
    assert not player.is_playing() and ear.timer is None


def test_frozen_in_range(replay):
    ear, player, tick, clock = replay
    ear.replay()
    tick(900)
    clock.return_value = .8
    tick(900)
    clock.return_value = 1.1
    tick(900)
    assert not player.is_playing() and ear.timer is None


@pytest.mark.parametrize("state", ["Opening", "Buffering", "Paused"])
def test_preparation_is_not_manual_pause(viewer, replay, monkeypatch, state):
    ear, player, tick, clock = replay
    monkeypatch.setattr(viewer, "_audio_track_pending", state == "Paused", raising=False)
    ear.replay()
    monkeypatch.setattr(viewer, "_player_state", lambda: state)
    player.is_playing.return_value = False
    clock.return_value = 1.4
    tick(850)
    assert ear.timer and player.set_time.call_count == 1
    viewer._audio_track_pending = False
    player.is_playing.return_value = True
    monkeypatch.setattr(viewer, "_player_state", lambda: "Playing")
    tick(900)
    tick(2150)
    assert player.set_time.call_count == 2


@pytest.mark.parametrize("action", ["stop", "toggle", "restart", "continue", "main", "resume"])
def test_ear_stop_during_track_selection(action, monkeypatch):
    from types import SimpleNamespace
    from app.dialogs.media_audio import play_transcript_audio
    from app.dialogs.viewer_ear import Ear

    player = Mock()
    player.get_state.return_value = "Stopped"
    player.play.side_effect = lambda: setattr(player.get_state, "return_value", "Paused")
    player.is_playing.return_value = False
    player.audio_get_track_description.return_value = [(9, "English"), (46, "فارسی")]
    player.audio_get_track.side_effect = [9, 46]
    player.audio_set_track.return_value = 0
    callbacks = []
    view = SimpleNamespace(vlc_player=player, _closing=False, _playback_audio_track=1, play_btn=Mock(),
                           vlc_mod=SimpleNamespace(State=SimpleNamespace(Paused="Paused")),
                           _load_at_start_time=Mock(), _player_state=player.get_state,
                           after=lambda ms, fn: callbacks.append(fn))
    view._toggle_play = lambda: play_transcript_audio(view)
    ear = SimpleNamespace(viewer=view, cancel_timer=Mock(), box=Mock(), current=lambda: True,
                          watch=Mock())
    ear.stop = lambda: Ear.stop(ear)
    view._toggle_play()
    player.audio_set_track.assert_called_once_with(46)
    if action in ("main", "resume"):
        view._vlc_bind_pending = False
        view.play_btn = Mock()
        monkeypatch.setattr(tv, "readable_symbols", lambda v, text: text)
        tv.TranscriptViewer._toggle_play(view)
        if action == "resume":
            tv.TranscriptViewer._toggle_play(view)
    elif action == "toggle":
        Ear.toggle(ear)
    elif action != "continue":
        ear.stop()
        if action == "restart":
            view._toggle_play()
    callbacks.pop()()
    assert not view._audio_track_pending
    assert player.set_pause.call_count == int(action in ("restart", "continue", "resume"))

@pytest.mark.parametrize("pending", [False, True])
def test_compare_and_main_take_turns(monkeypatch, pending):
    from types import SimpleNamespace
    from app.dialogs.viewer_reread import Compare

    monkeypatch.setattr(tv, "readable_symbols", lambda v, text: text)
    player, sound = Mock(), Mock()
    player.is_playing.return_value = not pending
    player.set_pause.side_effect = lambda value: setattr(player.is_playing, "return_value", False)
    sound.is_playing.return_value = False
    sound.play.side_effect = lambda: setattr(sound.is_playing, "return_value", True)
    v = SimpleNamespace(vlc_player=player, _vlc_bind_pending=False, _audio_track_pending=pending,
                        _playback_audio_track=1 if pending else None, play_btn=Mock(),
                        _load_at_start_time=Mock())
    v._toggle_play = lambda: tv.TranscriptViewer._toggle_play(v)
    reader = v._reread = SimpleNamespace(viewer=v, sound=sound, part=Mock(start=1),
                                        listen_timer=None, listen=Mock(), after_cancel=Mock())
    reader.pause = lambda: Compare.pause(reader)
    Compare.play(reader)
    assert not tv.playback_requested(v)
    sound.play.assert_called_once()
    reader.listen_timer = "timer"
    v._toggle_play()
    sound.pause.assert_called_once()
    reader.after_cancel.assert_called_once_with("timer")

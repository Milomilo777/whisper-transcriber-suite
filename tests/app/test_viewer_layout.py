"""Real widgets for the viewer's menus, audio layout and script direction."""
import json
import tkinter as tk
from tkinter import ttk

import pytest

from app import rtl_layout
from app.theme import fonts
from app.dialogs import transcript_viewer as tv


@pytest.fixture
def create(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    root = tk.Tk()
    root.app_config = {"viewer_reading_view": False}
    path = tmp_path / "درس‌ یک.json"

    def open_window(text="English", rtl=False):
        monkeypatch.setattr(rtl_layout, "active", lambda: rtl)
        path.write_text(json.dumps([dict(start=0, end=3, text=text)]), encoding="utf-8")
        window = tv.TranscriptViewer(root, str(path))
        window.geometry("960x640")
        window.update()
        return window

    yield open_window
    root.destroy()


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


@pytest.mark.parametrize("supported", [False, True])
def test_file_commands_survive_both_menu_refreshes(create, monkeypatch, supported):
    monkeypatch.setattr(tv.subtitle_edit, "is_supported", lambda: supported)
    monkeypatch.setattr(tv.distribution, "is_store_build", lambda: False)
    calls = []
    for method in ("_open_json_folder", "_open_in_subtitle_edit", "_remove_fillers", "_save_shareable_page"):
        monkeypatch.setattr(tv.TranscriptViewer, method, lambda self, m=method: calls.append(m))
    v = create()
    v.minsize(960, 640)  # narrower than at launch, where these commands have buttons of their own
    v.geometry("960x640")
    v.update()
    buttons = {str(b["text"]): b for b in widgets(v) if isinstance(b, (ttk.Button, ttk.Menubutton))}
    share = buttons[tv.translate(tv.share_page.BUTTON_TEXT)]
    row = buttons["Save"].master.pack_slaves()
    assert row[row.index(buttons["Save"]) + 1] == share
    for name in ("Remove fillers", tv.reveal_label("Open folder")):
        assert name not in buttons or not buttons[name].winfo_ismapped()
    share.invoke()
    menu = v.nametowidget(buttons["Export"]["menu"])
    for _ in range(2):
        v._refresh_history_menu()
        menu.tk.call(menu["postcommand"])
    v._edit_menu.invoke("Remove fillers")
    last = menu.index("end")
    assert menu.entrycget(last, "label") == tv.reveal_label("Open folder")
    assert (menu.entrycget(last - 1, "label") == tv.translate(tv.subtitle_edit_ui.BUTTON_TEXT)
            if supported else menu.type(last - 1) == "separator")
    if supported:
        menu.invoke(last - 1)
    menu.invoke(last)
    assert calls == ["_save_shareable_page", "_remove_fillers"] + (
        ["_open_in_subtitle_edit"] if supported else []) + ["_open_json_folder"]


def test_audio_caption_uses_the_picture_area_and_restores_it(create):
    v = create("گفت‌وگو " * 200)
    v._set_active_segment(0)
    v.update()
    old = v._words_lbl.master.winfo_height()
    v._caption.set_audio_only(True)
    v.update()
    assert not v.video_canvas.winfo_ismapped()
    assert v._words_lbl.master.winfo_height() > old
    assert str(v._words_lbl["font"]) == fonts.font(v, "title")
    assert v._caption._bar.winfo_ismapped()
    assert all(b.winfo_ismapped() for b in v._skip_btns)
    v._caption.set_audio_only(False)
    v.update()
    assert v.video_canvas.winfo_ismapped() and v._words_lbl.master.winfo_height() == old


def test_late_audio_result_cannot_hide_new_video(create, monkeypatch):
    import threading
    import time

    v = create()
    gate = threading.Event()
    old = threading.Event()

    def inspect(path):
        assert threading.current_thread() != threading.main_thread()
        if path == "first.mp4":
            gate.wait(3)
            old.set()
            return True
        return False

    monkeypatch.setattr(tv.viewer_sound, "audio_only", inspect)
    v.media_path = "first.mp4"
    v._fit_recording()
    v.media_path = "second.mp4"
    v._fit_recording()
    gate.set()
    assert old.wait(3)
    time.sleep(.15)
    v.update()
    assert v.video_canvas.winfo_ismapped()
    v._sound = object()
    v._fit_recording()
    v._sound = None
    v.update()
    assert not v.video_canvas.winfo_ismapped()


@pytest.mark.parametrize("text,rtl,anchor", [("English", True, "w"), ("می‌روم", False, "e"),
                                              ("中文", False, "w"), ("عربي", True, "e")])
def test_caption_and_column_follow_speech(create, text, rtl, anchor):
    v = create(text, rtl)
    v._set_active_segment(0)
    assert str(v._words_lbl["anchor"]) == anchor
    assert str(v._words_lbl["justify"]) == ("left" if anchor == "w" else "right")
    assert str(v.tree.column("text", "anchor")) == anchor
    assert str(v.tree.column("time", "anchor")) == ("e" if rtl else "w")


def test_mixed_filter_and_karaoke_switch_direction(create):
    v = create("First", True)
    second = "می‌روم"
    v.segments.append(dict(start=4, end=5, text=second, words=[dict(start=4, end=5, word=second)]))
    v._populate_listbox()
    v.update()
    assert v.tree.set("1", "text").startswith(" ")
    v._update_karaoke(4.5)
    assert str(v._words_lbl["anchor"]) == "e"
    v._update_karaoke(.5)
    assert str(v._words_lbl["anchor"]) == "w"
    v.search_var.set(second)
    v.update()
    assert str(v.tree.column("text", "anchor")) == "e"
    assert v.segments[1]["text"] == second


def test_quality_explanation_in_help_and_room_for_findings(create, monkeypatch):
    tips = []
    original = tv.help_icon

    def help_icon(parent, text, **kw):
        tips.append(text)
        return original(parent, text, **kw)

    monkeypatch.setattr(tv, "help_icon", help_icon)
    v = create("A very long subtitle. " * 20, True)
    tab = v._qc_tree.master.master
    v._right_notebook.select(tab)
    v.update()
    assert not any(isinstance(w, ttk.Label) and "Review findings" in w["text"] for w in widgets(tab))
    assert any("Review findings" in str(t()) and "characters/s" in str(t()) for t in tips if callable(t))
    assert v._qc_tree.winfo_height() > tab.winfo_height() // 3
    assert v._qc_tree.get_children()


@pytest.mark.parametrize("rtl", [True, False])
def test_quality_keeps_cue_and_severity_in_view_on_first_display(create, monkeypatch, rtl):
    monkeypatch.setattr(tv, "px", lambda n: round(n * 1.5))
    v = create("می‌روم " * 40 if rtl else "A long line. " * 20, rtl)
    v.minsize(960, 640)
    v.geometry("960x640")
    v.update()
    tree = v._qc_tree
    v._right_notebook.select(tree.master.master)
    v.update()
    assert tree.get_children()
    assert tree.xview() == (0.0, 1.0)
    for name in ("cue", "level", "finding"):
        x, _, width, _ = tree.bbox("0", name)
        assert width >= tree.column(name, "minwidth")
        assert 0 <= x < x + width <= tree.winfo_width()
    # A later manual resize may deliberately need the horizontal scroll bar.
    tree.column("finding", stretch=False, width=800)
    v.update()
    assert tree.xview()[1] < 1.0


@pytest.mark.parametrize("rtl", [False, True])
def test_table_gives_empty_preview_space_to_cues(create, rtl):
    v = create("متن‌ نمونه" if rtl else "Line one", rtl)
    v.segments.extend(dict(start=i, end=i+1, text=str(i)) for i in range(3, 100))
    v._populate_listbox()
    v._reading_enabled.set(True)
    v._toggle_reading()
    v.update()
    available = v._reading_text.winfo_height()
    v._show_cue_list()
    v.update()
    assert not v.tree.selection()
    assert v.tree.winfo_height() == available
    assert not v._line_text.winfo_ismapped()
    v.tree.selection_set("0")
    v.update()
    assert v._line_text.winfo_ismapped()
    height = v.tree.winfo_height()
    assert available > height
    v.tree.selection_set("1")
    v.update()
    assert v.tree.winfo_height() == height
    v.search_var.set("unfindable")
    v.update()
    assert v.tree.winfo_height() == available


def test_bottom_row_stays_under_pointer_until_preview_can_open(create, monkeypatch):
    v = create()
    v.segments.extend(dict(start=i, end=i+1, text=str(i)) for i in range(3, 100))
    v._populate_listbox()
    v.update()
    tree = v.tree
    y = tree.winfo_height() - 30
    row = tree.identify_row(y)
    assert row
    delayed = []
    after = v.after

    def schedule(ms, callback, *args):
        if ms == 550:
            delayed.append(callback)
            return "held"
        return after(ms, callback, *args)

    monkeypatch.setattr(v, "after", schedule)
    tree.event_generate("<ButtonPress-1>", x=30, y=y)
    tree.event_generate("<ButtonRelease-1>", x=30, y=y)
    v.update()
    assert tree.selection() == (row,)
    assert tree.identify_row(y) == row
    assert not v._line_text.winfo_ismapped()
    assert len(delayed) == 1
    delayed[0]()
    v.update()
    assert v._line_text.winfo_ismapped()
    assert tree.bbox(row)
    tree.selection_remove(row)
    v.update()
    assert not v._line_text.winfo_ismapped()


@pytest.mark.parametrize("spoken", ["First line", "گفت‌وگو", "中文"])
def test_plain_double_click_edits_even_with_a_player(create, monkeypatch, spoken):
    from types import SimpleNamespace
    v = create(spoken)
    calls = []
    v.vlc_player = SimpleNamespace(is_playing=lambda: False)
    monkeypatch.setattr(v, "_toggle_play", lambda: calls.append("play"))
    monkeypatch.setattr(v, "_correct_line_at", lambda i: calls.append(("edit", i)) or "break")
    monkeypatch.setattr(v, "_seek_to", lambda *_: None)
    v._reading_enabled.set(True)
    v._toggle_reading()
    v.update()
    box = v._reading_text
    x, y, w, h = box.bbox("1.0")
    point = dict(x=x + w // 2, y=y + h // 2)
    try:
        for state, action in [(0, ("edit", 0)), (8 if tv.shortcuts.is_mac() else 4, "play")]:
            calls.clear()
            box.event_generate("<Motion>", **point)
            for when in (1000, 1100):
                box.event_generate("<Button-1>", **point, time=when + state * 1000, state=state)
            assert calls == [action]
        assert "Double-click to edit" in v._reading_hint["text"]
        assert ("Cmd+" if tv.shortcuts.is_mac() else "Ctrl+") in v._reading_hint["text"]
    finally:
        v.vlc_player = None


@pytest.mark.parametrize("rtl", [True, False])
def test_common_buttons_follow_available_width(create, monkeypatch, rtl):
    calls = []
    for name in ("_remove_fillers", "_open_json_folder", "_restart", "_open_in_system_player"):
        monkeypatch.setattr(tv.TranscriptViewer, name, lambda self, n=name: calls.append(n))
    v = create("درس‌ یک" if rtl else "Chinese 中文", rtl)
    if v.winfo_screenwidth() < 1330:
        pytest.skip("the screen is narrower than the widths under test")
    v.minsize(960, 640)
    labels = ["Remove fillers", tv.reveal_label("Open folder"), tv.readable_symbols(v, "⏮ Restart"),
              "Open in system player"]
    for width, wide in ((1180, True), (960, False), (1330, True)):
        v.geometry(f"{width}x680")
        v.update()
        shown = {str(b["text"]): b for b in widgets(v) if isinstance(b, (ttk.Button, ttk.Menubutton))
                 and b.winfo_ismapped()}
        assert all((label in shown) == wide for label in labels), shown.keys()
        assert "Edit" in shown and "Export" in shown
        if wide:
            calls.clear()
            for label in labels:
                assert shown[label].winfo_width() >= shown[label].winfo_reqwidth()
                shown[label].invoke()
            assert calls == ["_remove_fillers", "_open_json_folder", "_restart", "_open_in_system_player"]
        else:
            assert "More" in shown


@pytest.mark.parametrize("language,rtl", [("fa", True), ("ar", True), ("en", False)])
def test_correct_by_ear_mirrors_late_controls_once(create, language, rtl):
    v = create({"fa": "می‌روم", "ar": "العربية", "en": "English"}[language], rtl)
    v._correct_by_ear(0)
    v.update()
    ear = v._ear
    for _ in range(2):
        buttons = {str(b["text"]): b for b in widgets(ear) if isinstance(b, ttk.Button)}
        assert (buttons["Next"].winfo_x() > buttons["Close"].winfo_x()) == rtl
        assert ear.counter.pack_info()["side"] == ("left" if rtl else "right")
        assert ear.box.get("1.0", "end-1c") == v.segments[0]["text"]
        rtl_layout.mirror_window(v)
        v.update()


@pytest.mark.parametrize("playable", [False, True])
def test_edit_guide(create, monkeypatch, playable, tmp_path):
    from unittest.mock import MagicMock
    from core.convert import parse_to_segments

    v = create(parse_to_segments("site/example/color.srt")[0]["text"], True)
    v.geometry("700x500")
    v._reading_enabled.set(playable)
    v._toggle_reading()
    if playable:
        v.media_path = "sample.mp3"
        v.vlc_player = MagicMock()
    v._show_correct_hint()
    v.update()
    draft = tv.EditTimestampDialog(v, 0)
    draft.start_var.set("0.2")
    v.update()
    button = next(w for w in widgets(v) if isinstance(w, ttk.Button) and w["text"] == "How to edit")
    button.focus_force()
    v.update()
    if playable:
        v.vlc_player.reset_mock()
    write = tv._write_text_atomically
    monkeypatch.setattr(tv, "_write_text_atomically", MagicMock())
    button.event_generate("<space>")
    v.update()
    panel = next(w for w in v.winfo_children() if isinstance(w, tk.Toplevel) and w.title() == "How to edit")
    box = next(w for w in widgets(panel) if isinstance(w, tk.Text))
    body = box.get("1.0", "end")
    assert v._reading_hint["text"] in body and tv.shortcuts.accel_text("s") in body
    assert all(s in body for s in ("Edit timestamp", "Change speaker", "Save", "Export"))
    pause, back = ("⌘Return", "Shift+Return") if tv.shortcuts.is_mac() else ("Ctrl+Space", "Shift+Enter")
    for term in ("Correct by ear", "Play again", "Tab", "Pause", pause, back):
        assert (term in body) == playable
    if playable:
        assert "Reading view" in body and "Correct by ear" in body.split("Use these keys while typing.")[1]
    panel.geometry("250x120")
    panel.update()
    assert box.yview()[1] < 1 and box["wrap"] == "word"
    panel.focus_get().event_generate("<Escape>")
    v.update()
    assert not panel.winfo_exists() and v.focus_get() == button
    assert draft.start_var.get() == "0.2" and not v._dirty
    tv._write_text_atomically.assert_not_called()
    if playable:
        assert not v.vlc_player.method_calls
        v.vlc_player = None
    monkeypatch.setattr(tv, "_write_text_atomically", write)
    draft._save()
    v._save_changes()
    v._finish_exports()
    target = tmp_path / "نسخه.txt"
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **kw: str(target))
    v._export_paragraphs("txt")
    v._load_segments()
    assert v.segments[0]["start"] == .2 and v.segments[0]["text"] in target.read_text("utf8")

@pytest.mark.parametrize("rtl", [False, True])
def test_findings_reach_both_edges(create, rtl, monkeypatch):
    from tkinter import font

    v = create("A long line. " * 20, rtl)
    tree = v._qc_tree
    text = ("می‌روم " if rtl else "Long finding ") * 24
    monkeypatch.setattr(tv, "_quality_message", lambda issue: text)
    v._render_quality()
    v._right_notebook.select(tree.master.master)
    v.update()
    face = font.Font(root=tree, font=ttk.Style(tree).lookup("Treeview", "font") or "TkDefaultFont")
    assert tree.set("0", "finding") == text
    assert tree.column("finding", "minwidth") >= face.measure(text)
    assert tree.xview()[int(rtl)] == float(rtl)
    tree.xview_moveto(float(not rtl))
    v.update()
    assert tree.xview()[int(not rtl)] == float(not rtl)
    monkeypatch.setattr(tv, "_quality_message", lambda issue: "OK")
    v._render_quality()
    v.update()
    assert tree.xview() == (0.0, 1.0)


def test_quality_remap_keeps_manual_width(create):
    v = create("A long line. " * 20)
    tree = v._qc_tree
    v._right_notebook.select(tree.master.master)
    v.update()
    tree.column("finding", width=900, stretch=False)
    v._right_notebook.select(0)
    v.update()
    v._right_notebook.select(tree.master.master)
    v.update()
    assert tree.column("finding", "width") == 900


def test_wrap_by_pixel_width():
    class Face:
        def measure(self, text):
            return sum(10 if ch == "W" else 1 for ch in text)

    assert tv._fit_finding("WWW W iiiiiiiiii", Face(), 30) == ("WWW\nW iiiiiiiiii", 30)
    assert tv._fit_finding("WWW", Face(), 30) == ("WWW", 30)
    assert tv._fit_finding("WWW WWW", Face(), 30) == ("WWW\nWWW", 30)

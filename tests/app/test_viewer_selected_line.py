"""Real viewer window: the selected line in full, and AI buttons that follow the settings."""
from __future__ import annotations

import json
import sys
import time
import tkinter as tk
from types import SimpleNamespace

import pytest

from app import i18n, rtl_shaping
from app.dialogs import transcript_viewer as tv
from app.widgets.reading_text import RTL_TAG

LONG = "word " * 120 + "end"
CUES = [
    {"start": 0.0, "end": 9.0, "text": LONG},
    {"start": 9.0, "end": 12.0, "text": "سلام دنیا، حال شما چطور است؟"},
    {"start": 12.0, "end": 15.0, "text": "short"},
]


@pytest.fixture
def ordered_by_tk(monkeypatch):
    """A system whose Tk orders right-to-left text itself (Linux: test_shaped_rows.py)."""
    for module in (i18n, rtl_shaping, tv):
        monkeypatch.setattr(module, "SHAPED_PLATFORMS", frozenset())


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    if sys.platform != "darwin":  # Tk there never ends an update() of a window that is hidden with its owner
        root.withdraw()
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no player in this test"))
    root.app_config = {}  # type: ignore[attr-defined]
    root.opened = []  # type: ignore[attr-defined]

    def open_advanced_dialog(section=""):
        root.opened.append(section)  # type: ignore[attr-defined]
        root.app_config["ai_enabled"] = True  # type: ignore[attr-defined]

    root.open_advanced_dialog = open_advanced_dialog  # type: ignore[attr-defined]
    path = tmp_path / "talk.json"
    path.write_text(json.dumps(CUES), encoding="utf-8")
    window = tv.TranscriptViewer(root, str(path))
    yield window
    window._dirty = False
    window._on_close()
    root.destroy()


def _select(viewer, item):
    viewer.tree.focus(item)
    viewer.tree.selection_set(item)
    viewer.update()
    return viewer._line_text.get("1.0", "end-1c")


def test_the_whole_line_is_shown_and_the_list_does_not_move(viewer):
    viewer.update()
    height = viewer.tree.winfo_height()
    assert _select(viewer, "0") == LONG
    assert viewer.tree.winfo_height() == height
    assert _select(viewer, "2") == "short" and viewer.tree.winfo_height() == height
    assert str(viewer._line_text.cget("state")) == "disabled"


def test_a_right_to_left_line_stands_at_the_right(ordered_by_tk, viewer):
    assert _select(viewer, "1") == tv.embed_rtl(tv.display(CUES[1]["text"], logical=True))
    assert viewer._line_text.tag_cget(RTL_TAG, "justify") == "right" and RTL_TAG in viewer._line_text.tag_names("1.3")
    _select(viewer, "2")
    assert RTL_TAG not in viewer._line_text.tag_names("1.3")


def test_an_edit_and_an_empty_search_reach_the_line(viewer):
    _select(viewer, "2")
    viewer._apply_edit([*viewer.segments[:2], {**viewer.segments[2], "text": "changed"}], "edit")
    viewer.update()
    assert viewer._line_text.get("1.0", "end-1c") == "changed" and viewer.title().startswith("* ")
    viewer.search_var.set("nothing like this")
    viewer.update()
    assert viewer._line_text.get("1.0", "end-1c") == ""


def test_the_line_hides_in_the_reading_view(viewer):
    viewer._reading_enabled.set(True)
    viewer._toggle_reading()
    assert viewer._line_text.winfo_manager() == ""
    viewer._reading_enabled.set(False)
    viewer._toggle_reading()
    assert viewer._line_text.winfo_manager() == "grid"


def test_a_double_click_in_the_reading_view_shows_the_line_in_the_list(viewer):
    """The text there cannot be edited: the way to a correction must not be a dead end."""
    viewer._reading_enabled.set(True)
    viewer._toggle_reading()
    tag = f"paragraph_{len(viewer._reading_paragraphs) - 1}"
    assert viewer.tk.call(viewer._reading_text, "tag", "bind", tag, "<Double-Button-1>")
    assert "Double-click" in viewer._reading_hint.cget("text") and viewer._reading_hint.winfo_manager() == "grid"
    last = len(viewer.segments) - 1
    viewer._show_line_at(last)
    assert viewer.tree.winfo_manager() == "grid" and not viewer._reading_enabled.get()
    assert "Double-click" not in viewer._reading_hint.cget("text")  # that plays in the list
    assert viewer.tree.selection() == (str(last),)
    assert viewer.master.app_config.get("viewer_reading_view", True)  # the choice stays


def test_the_list_says_how_to_correct_a_line_and_gives_way_to_a_flag_reason(viewer, monkeypatch):
    """A search result opens in the list, where nothing said how to correct it."""
    viewer._show_cue_list()
    viewer.master.deiconify()  # the viewer is hidden with its owner
    viewer.deiconify()
    viewer.update()
    height = viewer.tree.winfo_height()
    hint = viewer._reading_hint
    assert hint.cget("text") == "Right-click a line to correct it." and hint.winfo_manager() == "grid"
    monkeypatch.setattr(tv, "_cue_flags", lambda *_: SimpleNamespace(explanation=lambda _n: "Line 1: check it"))
    viewer._show_flag_reason("0")
    viewer.update()
    assert hint.winfo_manager() == "" and viewer.tree.winfo_height() == height
    viewer._show_flag_reason("")
    viewer.update()
    assert hint.winfo_manager() == "grid" and viewer.tree.winfo_height() == height


def test_a_double_click_in_the_reading_view_opens_the_editor_for_the_line(viewer, monkeypatch):
    edited = []
    monkeypatch.setattr(viewer, "_edit_cue_text", edited.append)
    viewer._reading_enabled.set(True)
    viewer._toggle_reading()
    assert viewer._correct_line_at(1) == "break" and edited == []
    viewer.update_idletasks()  # macOS runs idle work while it draws: a dialog there would never end
    assert edited == []
    deadline = time.monotonic() + 10
    while not edited and time.monotonic() < deadline:
        viewer.update()
        time.sleep(0.01)
    assert edited == [1] and viewer.tree.selection() == ("1",)


def test_a_long_row_ends_with_an_ellipsis_and_follows_the_width(viewer):
    viewer._show_cue_list()
    viewer.master.deiconify()
    viewer.deiconify()
    viewer.update()
    shown = viewer.tree.set("0", "text")
    assert shown.endswith("…") and LONG.startswith(shown[:-1]) and len(shown) < len(LONG)
    assert viewer._cell_font.measure(shown) <= int(viewer.tree.column("text", "width"))
    assert viewer.tree.set("2", "text") == "short"
    viewer.tree.column("text", width=80, stretch=False)
    viewer._recut_cells()
    assert len(viewer.tree.set("0", "text")) < len(shown) and viewer.tree.set("0", "text").endswith("…")
    assert viewer.segments[0]["text"] == LONG


def test_ai_buttons_wait_for_the_setting(viewer):
    buttons = [getattr(viewer, f"_ai_{name}_btn") for name in ("summarise", "actionitems", "ask", "translate", "bilingual")]
    assert all(b.instate(["disabled"]) for b in buttons) and viewer._ai_settings_btn.winfo_manager()
    viewer._ai_settings_btn.invoke()
    assert viewer.master.opened == ["AI Tools"]
    assert not any(b.instate(["disabled"]) for b in buttons)
    assert viewer._ai_settings_btn.winfo_manager() == ""
    viewer._set_ai_buttons_busy(True)
    viewer._sync_ai_panel()  # focus came back while a task runs
    assert all(b.instate(["disabled"]) for b in buttons)
    viewer.master.app_config["ai_enabled"] = False
    viewer._set_ai_buttons_busy(False)
    viewer._sync_ai_panel()
    assert all(b.instate(["disabled"]) for b in buttons) and viewer._ai_settings_btn.winfo_manager()


def test_the_limits_are_behind_the_hover_icon(viewer):
    limits = viewer._qc_limits_var.get()
    assert "characters/s" in limits
    shown = []

    def walk(widget):
        for child in widget.winfo_children():
            if "text" in child.keys():
                shown.append(str(child.cget("text")))
            walk(child)

    walk(viewer)
    assert limits not in shown and viewer._qc_summary_var.get().startswith("Error: ")


def test_an_edit_does_not_move_playback_but_a_double_click_does(viewer, monkeypatch):
    seeks = []
    monkeypatch.setattr(viewer, "_seek_to", seeks.append)
    _select(viewer, "2")
    assert seeks == [12.0]
    viewer._apply_edit([*viewer.segments[:2], {**viewer.segments[2], "text": "changed"}], "edit")
    viewer.update()
    assert viewer.tree.selection() == ("2",) and seeks == [12.0]
    viewer.tree.event_generate("<Button-1>", x=1, y=1)
    viewer._on_segment_double_click(None)
    viewer.update()
    assert seeks == [12.0, 12.0]


def test_copying_a_shown_line_gives_the_transcript_text(ordered_by_tk, viewer, monkeypatch):
    text = "امروز با Anna Maria Smith درباره پروژه 3.5 GB صحبت کردیم و تمام شد"
    viewer._apply_edit([{**viewer.segments[0], "text": text}, *viewer.segments[1:]], "edit")
    assert _select(viewer, "0") != text
    copied = []
    monkeypatch.setattr(viewer, "_copy_to_clipboard", copied.append)
    viewer._line_text.event_generate("<<Copy>>")
    assert copied == []  # nothing is selected
    viewer._line_text.tag_add("sel", "1.0", "end-1c")
    viewer._line_text.event_generate("<<Copy>>")
    assert copied == [text]


def test_copying_some_latin_words_gives_ordinary_spaces(ordered_by_tk, viewer, monkeypatch):
    real = "امروز با Anna Maria Smith درباره 25\u00a0km راه صحبت کردیم و تمام شد"
    viewer._apply_edit([{**viewer.segments[0], "text": real}, *viewer.segments[1:]], "edit")
    shown = _select(viewer, "0")
    copied = []
    monkeypatch.setattr(viewer, "_copy_to_clipboard", copied.append)
    box = viewer._line_text
    at = shown.index("Anna")
    box.tag_add("sel", f"1.{at}", f"1.{at + len('Anna Maria Smith')}")
    box.event_generate("<<Copy>>")
    box.tag_add("sel", "1.0", "end")
    box.event_generate("<<Copy>>")
    box.event_generate("<<Cut>>")
    assert copied == ["Anna Maria Smith", real, real]  # the transcript's own U+00A0 stays


def test_copying_from_the_reading_view_gives_the_transcript_text(ordered_by_tk, viewer, monkeypatch):
    real = "امروز با Anna Maria Smith درباره 25\u00a0km راه صحبت کردیم 🙂 و تمام شد"
    viewer._apply_edit([{**viewer.segments[0], "text": real}, viewer.segments[2]], "edit")
    viewer._reading_enabled.set(True)
    viewer._toggle_reading()
    copied = []
    monkeypatch.setattr(viewer, "_copy_to_clipboard", copied.append)
    assert tv.embed_rtl("سلام")[0] in viewer._reading_text.get("1.0", "end")  # marked on screen
    viewer._reading_text.tag_add("sel", "1.0", "end")
    viewer._reading_text.event_generate("<<Copy>>")
    assert copied == ["".join(p.display_text() + "\n\n" for p in viewer._reading_paragraphs)]
    assert "Anna Maria Smith" in copied[0] and "🙂" in copied[0]


def test_a_notice_stands_between_the_text_and_the_buttons(viewer):
    from app.widgets.notice import host_for, notify

    viewer.update()
    notify(viewer, "Saved")
    viewer.update()
    strip = host_for(viewer).frame
    button = next(w for w in viewer._reading_text.master.winfo_children() if w.winfo_class() == "TFrame"
                  and any("Reading view" in str(c.cget("text")) for c in w.winfo_children() if "text" in c.keys()))
    assert viewer._flag_reason.winfo_rooty() + viewer._flag_reason.winfo_height() <= strip.winfo_rooty()
    assert strip.winfo_rooty() + strip.winfo_height() <= button.winfo_rooty()


def test_quality_lists_errors_first_and_no_missing_gaps(viewer):
    viewer._apply_edit([
        {"start": 0.0, "end": 3.0, "text": "One line without a gap after it"},
        {"start": 3.0, "end": 3.2, "text": "Too short"},
        {"start": 3.1, "end": 5.0, "text": "Overlaps"},
    ], "x")
    codes = [issue.code for issue in viewer._qc_issues]
    assert "gap_too_small" not in codes and codes[0] == "overlap" and len(codes) > 1
    assert viewer._qc_summary_var.get() == f"Error: 1 · Warning: {len(codes) - 1}"


@pytest.mark.parametrize("fmt", ["srt", "vtt"])
def test_export_writes_subtitles_like_the_transcription_does(viewer, tmp_path, monkeypatch, fmt):
    from core.writers import get_writer

    cues = [{"start": 0.0, "end": 2.0, "speaker": "\u0627\u0644\u0641", "text": "\u0633\u0644\u0627\u0645\n\u062f\u0646\u06cc\u0627 -->"},
            {"start": 2.0, "end": 4.0, "speaker": "B", "text": "Unsaved edit"}]
    viewer._apply_edit(cues, "x")
    target = tmp_path / f"out.{fmt}"
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **_k: str(target))
    menus = [w for w in viewer._reading_text.master.winfo_children() for w in w.winfo_children()
             if w.winfo_class() == "TMenubutton"]
    menu = viewer.nametowidget(menus[0].cget("menu"))
    menu.invoke(next(i for i in range(menu.index("end")) if menu.type(i) == "command"
                     and menu.entrycget(i, "label").endswith("." + fmt)))
    deadline = time.monotonic() + 20
    while viewer._file_jobs and time.monotonic() < deadline:
        viewer.update()
        time.sleep(0.01)
    assert target.read_bytes().decode("utf-8") == get_writer(fmt)(cues, "")


def test_replacing_the_last_match_opens_no_box(viewer, monkeypatch):
    boxes = []
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: boxes.append(a))
    viewer._apply_edit([{"start": 0, "end": 2, "text": "the film"}], "x")
    viewer._open_find_replace()
    dialog = viewer._find_dialog
    dialog.find_var.set("film")
    dialog.replace_var.set("movie")
    dialog.replace_current()
    assert viewer.segments[0]["text"] == "the movie" and boxes == []
    dialog.replace_current()  # now there is really nothing
    assert len(boxes) == 1


def test_save_is_quiet_about_chapters_and_names_bilingual_subtitles_first(viewer, monkeypatch):
    base = viewer.json_path[:-len(".json")]
    open(base + ".chapters.json", "w").close()
    said = []
    monkeypatch.setattr(tv, "notify", lambda _w, text, kind="info": said.append((text, kind)))
    for number in (1, 2):
        viewer._apply_edit([{"start": 0, "end": 2, "text": f"edit {number}"}], "x")
        viewer._save_changes()
        viewer._finish_exports(20)
        open(base + ".bilingual.fa.srt", "w").close()
    texts = [text for text, _kind in said]
    assert not any("chapters" in text for text in texts)
    assert texts[0].startswith("Saved 1 segment")
    assert "talk.bilingual.fa.srt" in texts[1] and said[1][1] == "warning"
    assert texts[2].startswith("Saved 1 segment")


def test_subtitles_exported_after_a_save_count_as_saved(viewer, monkeypatch):
    target = viewer.json_path[:-len(".json")] + ".srt"
    viewer._apply_edit([{"start": 0, "end": 2, "text": "edited"}], "x")
    viewer._save_changes()
    viewer._finish_exports(20)
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **_k: target)
    viewer._export_document("srt")
    deadline = time.monotonic() + 20
    while viewer._file_jobs and time.monotonic() < deadline:
        viewer.update()
        time.sleep(0.01)
    assert viewer._saved_exports[target] == viewer._synced_siblings[target]


def _read(viewer):
    viewer._reading_enabled.set(True)
    viewer._toggle_reading()


def test_a_double_click_finds_the_clicked_line_of_its_paragraph(viewer, monkeypatch):
    cues = [{"start": i, "end": i + 1, "text": text} for i, text in enumerate(
        ["First part,", "second part,", "third part."])]
    viewer._apply_edit(cues, "edit")
    _read(viewer)
    assert [p.lines for p in viewer._reading_paragraphs] == [((0, 0), (12, 1), (25, 2))]
    for column, line in ((0, 0), (11, 0), (12, 1), (24, 1), (25, 2), (34, 2)):
        monkeypatch.setattr(viewer._reading_text, "character_at", lambda *_a, n=column: f"1.{n}")
        assert viewer._line_under(SimpleNamespace(x=0, y=0), 0) == line


def test_a_double_click_shows_a_line_the_search_or_the_star_hides(viewer):
    viewer.search_var.set("nothing like this")
    _read(viewer)
    viewer._show_line_at(1)
    assert viewer.search_var.get() == "" and viewer.tree.selection() == ("1",)
    viewer._marked_only.set(True)
    viewer._refilter()
    _read(viewer)
    viewer._show_line_at(1)
    assert not viewer._marked_only.get() and viewer.tree.selection() == ("1",)


def test_the_star_leaves_the_reading_view(viewer):
    viewer._toggle_mark([1])
    _read(viewer)
    viewer._star.invoke()
    assert not viewer._reading_enabled.get() and viewer.filtered_indices == [1]
    _read(viewer)  # shows every line, so the filter is off again
    assert not viewer._marked_only.get() and viewer.filtered_indices == [0, 1, 2]


def test_the_star_waits_for_a_marked_line(viewer):
    assert viewer._star.instate(["disabled"])
    viewer._toggle_mark([2])
    viewer._star.invoke()
    assert viewer._marked_only.get() and viewer.filtered_indices == [2]
    viewer._toggle_mark([2])  # the last mark goes: an empty list would explain nothing
    assert viewer._star.instate(["disabled"]) and not viewer._marked_only.get()
    assert viewer.filtered_indices == [0, 1, 2]


def test_only_the_rows_on_the_screen_are_measured(viewer, monkeypatch):
    """Measuring every row of a long Persian recording took 6 s for each edit."""
    viewer._show_cue_list()
    viewer.master.deiconify()  # the viewer is hidden with its owner, and Tk 8.6 tells no
    viewer.deiconify()  # scrolling of a list that is not on the screen
    viewer.update()
    cut = []
    monkeypatch.setattr(viewer, "_row_for_cell", lambda text: cut.append(text) or text)
    viewer._apply_edit([{"start": i, "end": i + 1, "text": f"سطر {i}"} for i in range(2000)], "edit")
    viewer.update()
    assert 0 < len(cut) <= 2 * tv._MOST_ROWS_SHOWN
    del cut[:]
    viewer.tree.see("1500")
    viewer.update()
    assert "سطر 1500" in cut and len(cut) <= 2 * tv._MOST_ROWS_SHOWN


def test_recut_restores_a_whole_name_on_widening(viewer):
    viewer._show_cue_list()
    viewer.master.deiconify()
    viewer.deiconify()
    viewer.update()
    name = "Alexandra Stanford"
    viewer.segments[0]["text"] = name
    viewer.tree.column("text", width=68, stretch=False)
    viewer._populate_listbox()
    assert viewer.tree.set("0", "text").endswith("…")
    viewer.tree.column("text", width=450)
    viewer._recut_cells()
    assert viewer.tree.set("0", "text") == name

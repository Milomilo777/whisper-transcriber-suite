"""Real viewer window: the selected line in full, and AI buttons that follow the settings."""
from __future__ import annotations

import json
import tkinter as tk

import pytest

from app.dialogs import transcript_viewer as tv

LONG = "word " * 120 + "end"
CUES = [
    {"start": 0.0, "end": 9.0, "text": LONG},
    {"start": 9.0, "end": 12.0, "text": "سلام دنیا، حال شما چطور است؟"},
    {"start": 12.0, "end": 15.0, "text": "short"},
]


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    root.withdraw()
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no player in this test"))
    root.app_config = {}  # type: ignore[attr-defined]
    root.opened = []  # type: ignore[attr-defined]

    def open_advanced_dialog():
        root.opened.append(1)  # type: ignore[attr-defined]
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


def test_a_right_to_left_line_stands_at_the_right(viewer):
    assert _select(viewer, "1") == tv.embed_rtl(tv.display(CUES[1]["text"], logical=True))
    assert viewer._line_text.tag_cget("line", "justify") == "right"
    _select(viewer, "2")
    assert viewer._line_text.tag_cget("line", "justify") != "right"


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


def test_ai_buttons_wait_for_the_setting(viewer):
    buttons = [getattr(viewer, f"_ai_{name}_btn") for name in ("summarise", "actionitems", "ask", "translate", "bilingual")]
    assert all(b.instate(["disabled"]) for b in buttons) and viewer._ai_settings_btn.winfo_manager()
    viewer._ai_settings_btn.invoke()
    assert viewer.master.opened == [1]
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
    assert limits not in shown and "Findings" in viewer._qc_summary_var.get()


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


def test_copying_a_shown_line_gives_the_transcript_text(viewer, monkeypatch):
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


def test_copying_some_latin_words_gives_ordinary_spaces(viewer, monkeypatch):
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


def test_copying_from_the_reading_view_gives_the_transcript_text(viewer, monkeypatch):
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

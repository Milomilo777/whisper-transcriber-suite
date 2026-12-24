"""The transcript viewer in a right-to-left interface, on a real window."""
from __future__ import annotations

import json
import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

import pytest

from app import i18n, rtl_layout
from app.dialogs import transcript_viewer as tv
from app.widgets.notice import host_for, notify

LONG = "امروز دربارهٔ یک موضوع مهم صحبت می‌کنیم که خیلی‌ها دربارهٔ آن سؤال دارند و می‌خواهند بیشتر بدانند."


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    root.app_config = {"viewer_reading_view": False}  # type: ignore[attr-defined]
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no player in this test"))
    monkeypatch.setattr(rtl_layout, "active", lambda: True)
    path = tmp_path / "talk.json"
    path.write_text(json.dumps([{"start": 0, "end": 3, "text": LONG}]), encoding="utf-8")
    window = tv.TranscriptViewer(root, str(path))
    window.update()
    yield window
    window._dirty = False
    window._on_close()
    root.destroy()


def test_it_is_turned_round_before_it_is_shown(viewer) -> None:
    assert rtl_layout.mirror_window(viewer) == 0
    assert int(viewer.tree.grid_info()["column"]) == 1


def test_the_reading_view_takes_the_place_of_the_list(viewer) -> None:
    """It stood in the scrollbar's column, one letter wide."""
    width = viewer.tree.winfo_width()
    viewer._reading_enabled.set(True)
    viewer._toggle_reading()
    viewer.update()
    assert viewer._reading_text.winfo_width() == width > 200


def test_a_long_line_is_cut_at_its_own_end(viewer) -> None:
    def cell() -> str:
        return i18n.plain(viewer.tree.set("0", "text"))

    viewer.tree.column("text", width=200, stretch=False)
    viewer._recut_cells()
    short = cell()
    assert short.endswith("…") and LONG.startswith(short[:-1])
    viewer.tree.column("text", width=400)
    viewer._recut_cells()
    assert len(cell()) > len(short)
    assert viewer.segments[0]["text"] == LONG


def test_the_player_runs_from_left_to_right(viewer) -> None:
    places = [button.winfo_x() for button in viewer._skip_btns]
    assert places == sorted(places) and len(set(places)) == 4  # -10 s, -5 s, +5 s, +10 s, as the position bar
    assert viewer.play_btn.winfo_x() < viewer._speed_box.winfo_x()
    assert viewer.seek_scale.winfo_x() == 0


def test_the_player_stays_where_it_is_when_the_caption_grows(viewer) -> None:
    viewer.update()
    label = viewer._words_lbl
    label.configure(text="one")
    row = label.winfo_reqheight()
    longer = next(text for n in range(1, 200) if label.configure(text=(text := "word " * n)) is None
                  and label.winfo_reqheight() > row)
    places = set()
    for text in ("", "one", longer):
        label.configure(text=text)
        viewer.update()
        places.add((viewer._transport.winfo_rooty(), viewer.play_btn.winfo_rooty()))
    assert len(places) == 1 and viewer._transport.winfo_ismapped()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows draws a long row in pieces")
def test_a_row_of_the_caption_is_drawn_in_one_piece(viewer) -> None:
    viewer.geometry("1900x700")
    viewer.update()
    label = viewer._words_lbl
    font = tkfont.Font(root=label, font=ttk.Style(label).lookup("TLabel", "font") or "TkDefaultFont")
    assert 200 < int(str(label.cget("wraplength"))) <= i18n.longest_row(font.measure)


def test_a_notice_is_turned_round_too(viewer) -> None:
    notify(viewer, "x")
    host = host_for(viewer)
    assert host.close_button.pack_info()["side"] == "left" and str(host.label.cget("anchor")) == "e"


def test_a_numbered_speaker_stays_one_name(monkeypatch) -> None:
    monkeypatch.setattr(tv, "SHAPED_PLATFORMS", frozenset())  # a system whose Tk orders the text itself
    monkeypatch.setattr("app.i18n.SHAPED_PLATFORMS", frozenset())
    from app.i18n import NBSP, logical_part

    text = f"Speaker 1: {LONG}"
    shown = tv._in_reading_order(text, LONG)
    assert f"Speaker{NBSP}1: " in shown
    assert logical_part(shown, text, 0, len(shown)) == text  # copied as it is


def test_the_list_is_in_its_place_after_opening_as_running_text(viewer, tmp_path) -> None:
    viewer.master.app_config["viewer_reading_view"] = True
    path = tmp_path / "other.json"
    path.write_text(json.dumps([{"start": 0, "end": 3, "text": LONG}]), encoding="utf-8")
    window = tv.TranscriptViewer(viewer.master, str(path))
    window.update()
    assert int(window._reading_text.grid_info()["column"]) == 1
    window._reading_enabled.set(False)
    window._toggle_reading()
    assert int(window.tree.grid_info()["column"]) == 1
    window._on_close()

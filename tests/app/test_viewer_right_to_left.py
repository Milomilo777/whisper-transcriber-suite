"""The transcript viewer in a right-to-left interface, on a real window."""
from __future__ import annotations

import json
import tkinter as tk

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


def test_a_notice_is_turned_round_too(viewer) -> None:
    notify(viewer, "x")
    host = host_for(viewer)
    assert host.close_button.pack_info()["side"] == "left" and str(host.label.cget("anchor")) == "e"


def test_a_numbered_speaker_stays_one_name() -> None:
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

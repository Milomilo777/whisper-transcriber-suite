"""A Mac mouse with one button: Control-click opens the menu of a right click (real Tk events)."""
from __future__ import annotations

import json
import sys
from typing import Any

import pytest

tk = pytest.importorskip("tkinter")
from tkinter import ttk  # noqa: E402

from app.app import App  # noqa: E402
from app.dialogs import transcript_viewer as tv  # noqa: E402
from app.widgets import console, platform, tabs  # noqa: E402
from tests.app.test_i18n_wave_4 import _StubApp, _patch_main_tabs  # noqa: E402


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    r.geometry("1200x800")
    yield r
    r.destroy()


@pytest.fixture(params=[True, False], ids=["mac", "other"])
def mac(request, monkeypatch) -> bool:
    if not request.param and sys.platform == "darwin":
        pytest.skip("Tk's own Control-click differs on a Mac")
    monkeypatch.setattr(platform, "is_darwin", lambda: request.param)
    return request.param


def _control_click(tree: Any, row: str) -> tuple[str, ...]:
    """Select every row, Control-click ``row`` as a person does, and return the selection after it."""
    tree.selection_set(tree.get_children())
    tree.update()
    x, y, width, height = tree.bbox(row)
    at = {"x": x + 20, "y": y + height // 2, "rootx": 300, "rooty": 300}
    tree.event_generate("<Motion>", **at)
    tree.event_generate("<Control-ButtonPress-1>", **at)
    tree.event_generate("<Control-ButtonRelease-1>", **at)
    tree.update()
    return tree.selection()


@pytest.mark.parametrize("name", ["menu_row", "download_menu_row"])
def test_in_the_queue_and_the_downloads(root, mac, monkeypatch, name) -> None:
    _patch_main_tabs(monkeypatch, diarization="ready", sample=False)
    app: Any = _StubApp(root)
    menus: list[list[str]] = []
    app._bulk_task_menu = app._bulk_download_menu = lambda tasks, _event: menus.append(tasks)
    setattr(app, name, lambda event: getattr(App, name)(app, event))
    frame = ttk.Frame(root)
    (tabs.build_queue_tab if name == "menu_row" else tabs.build_download_tab)(app, frame)
    frame.pack(fill="both", expand=True)
    root.update()
    tree, rows = (app.tree, app.row_map) if name == "menu_row" else (app.download_tree, app.download_row_map)
    for n in range(3):
        rows[tree.insert("", "end", iid=f"r{n}", values=("گفتگو", "b", "c"))] = f"task {n}"
    selected = _control_click(tree, "r1")
    if mac:
        assert menus == [["task 0", "task 1", "task 2"]] and len(selected) == 3
    else:  # there Control-click takes the row out of the selection, as always
        assert not menus and selected == ("r0", "r2")


def test_in_the_transcript(root, mac, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no player in this test"))
    root.app_config = {"viewer_reading_view": False}
    path = tmp_path / "talk.json"
    path.write_text(json.dumps([{"start": n, "end": n + 1, "text": f"line {n}"} for n in range(3)]), encoding="utf-8")
    menus: list[Any] = []
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda menu, *_a: menus.append(menu))
    window = tv.TranscriptViewer(root, str(path))
    try:
        window.update()
        assert len(_control_click(window.tree, "1")) == (3 if mac else 2)
        assert menus == ([window._row_menu] if mac else [])
    finally:
        window._dirty = False
        window._on_close()


def test_in_the_log(root, mac, monkeypatch) -> None:
    menus: list[Any] = []
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda menu, *_a: menus.append(menu.entrycget("end", "label")))
    box = console.build_console(root)
    App._install_text_context_menu(root)  # its Cut / Copy / Paste menu must not open as well
    root.update()
    box.event_generate("<Control-Button-1>", x=5, y=5)
    assert menus == (["Clear"] if mac else [])

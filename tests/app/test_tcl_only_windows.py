"""Windows that Tk makes without Python (its file dialog and message box on Linux, the list of a
combobox): tkinter answers a question about the focus, the grab or the pointer with KeyError."""
from __future__ import annotations

import json
import tkinter as tk

import pytest

from app.dialogs import problem_report
from app.dialogs import transcript_viewer as tv
from app.widgets import caption_window, wheel

RAW = ".__tk_filedialog"


@pytest.fixture
def root():
    try:
        window = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    window.geometry("400x300+40+40")
    window.tk.call("toplevel", RAW)
    window.tk.call("wm", "geometry", RAW, "300x200+500+40")
    window.tk.call("entry", f"{RAW}.name")
    window.tk.call("pack", f"{RAW}.name")
    window.update()
    yield window
    window.destroy()


@pytest.fixture
def keyboard_in_raw(root):
    root.tk.call("focus", "-force", f"{RAW}.name")
    root.update()
    with pytest.raises(KeyError):
        root.focus_displayof()
    return root


@pytest.fixture
def transcript(tmp_path) -> str:
    path = tmp_path / "talk.json"
    path.write_text(json.dumps([{"start": 0.0, "end": 1.0, "text": "Hello"}]), encoding="utf-8")
    return str(path)


def _close(viewer: tv.TranscriptViewer) -> None:
    viewer._dirty = False
    viewer._on_close()


def test_a_viewer_opened_from_a_file_dialog_gets_the_keyboard(keyboard_in_raw, transcript) -> None:
    root = keyboard_in_raw
    viewer = tv.open_viewer(root, transcript)
    assert viewer is not None
    try:
        root.tk.call("wm", "withdraw", RAW)  # as the dialog does; the focus goes back where it was
        root.focus_force()
        root.update()
        assert root.focus_get().winfo_toplevel() is viewer
        root.tk.call("wm", "deiconify", RAW)
        root.tk.call("focus", "-force", f"{RAW}.name")
        root.update()
        assert viewer._history_shortcut(pytest.fail) is None
        assert tv.open_viewer(root, transcript) is viewer  # the file is open: the same window comes forward
        root.update()
        assert root.focus_get().winfo_toplevel() is viewer
    finally:
        _close(viewer)


def test_the_keyboard_is_not_taken_back_from_another_program(keyboard_in_raw, monkeypatch) -> None:
    window = tk.Toplevel(keyboard_in_raw)
    taken: list[bool] = []
    monkeypatch.setattr(window, "winfo_viewable", lambda: True)
    monkeypatch.setattr(window, "focus_set", lambda: taken.append(True))
    tv._focus_on_open(window, window)
    monkeypatch.setattr(window, "focus_displayof", lambda: None)
    keyboard_in_raw.update()
    assert not taken


def test_the_pointer_over_such_a_window_is_outside_a_widget(root, monkeypatch) -> None:
    # What winfo_containing does with the path Tk gives it; another program's window may cover this one.
    monkeypatch.setattr(tk.Misc, "winfo_containing", lambda self, *_a, **_k: self.nametowidget(RAW))
    with pytest.raises(KeyError):
        root.winfo_containing(0, 0)
    assert wheel.pointer_inside(root) is False


def test_a_report_window_opens_while_such_a_window_has_the_grab(root) -> None:
    root.tk.call("grab", "set", RAW)
    dialog = tk.Toplevel(root)
    problem_report._take_grab(root, dialog)
    dialog.destroy()


def test_setup_windows_open_and_close_while_such_a_window_has_the_grab(root, monkeypatch) -> None:
    from app.dialogs.hub_setup import HubSetupDialog
    from app.widgets.hardware_wizard import HardwareWizard
    from core.config import DEFAULT_CONFIG

    monkeypatch.setattr(HardwareWizard, "_start_worker", lambda _self, _worker: True)  # no hardware is asked
    done: list[str | None] = []
    for make, close in (
        (lambda: HubSetupDialog(root, dict(DEFAULT_CONFIG), save=lambda _config: None, on_done=done.append),
         lambda window: window._close(None)),
        (lambda: HardwareWizard(root), lambda window: window._on_close()),
    ):
        root.tk.call("grab", "set", RAW)
        window = make()
        window._master_had_grab = True
        root.tk.call("grab", "set", RAW)
        close(window)
        assert not window.winfo_exists()
    assert done == [None]


def test_closing_the_captions_gives_the_keyboard_back(keyboard_in_raw, monkeypatch) -> None:
    forced: list[tk.Misc] = []
    monkeypatch.setattr(tk.Misc, "focus_force", lambda self: forced.append(self))
    captions = caption_window.CaptionWindow.__new__(caption_window.CaptionWindow)
    captions.window = tk.Toplevel(keyboard_in_raw)
    captions._give_back()
    keyboard_in_raw.after(20, keyboard_in_raw.quit)
    keyboard_in_raw.mainloop()
    assert len(forced) == 1


@pytest.mark.parametrize("command", ["tk_getOpenFile", "tk_chooseDirectory"])
def test_the_names_in_a_file_dialog_are_readable_on_the_dark_theme(tmp_path, command) -> None:
    """The list of Tk 8.6.12 is always white and took the text colour of the palette: white as well."""
    sv_ttk = pytest.importorskip("sv_ttk")
    from app.theme import theme_colours, tokens

    try:
        window = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    if window.tk.call("tk", "windowingsystem") != "x11":
        window.destroy()
        pytest.skip("the system's own dialog")
    (tmp_path / "a folder").mkdir()
    (tmp_path / "a film.mp4").touch()
    theme, seen = tokens.current_theme(), []

    def look() -> None:
        call, todo = window.tk.call, ["."]
        while todo:
            path = todo.pop()
            todo.extend(window.tk.splitlist(call("winfo", "children", path)))
            if call("winfo", "class", path) == "Canvas" and ".icons." in str(path):
                back = window.winfo_rgb(call(path, "cget", "-background"))
                seen.extend((window.winfo_rgb(call(path, "itemcget", item, "-fill")), back)
                            for item in window.tk.splitlist(call(path, "find", "all"))
                            if call(path, "type", item) == "text")
        window.destroy()

    try:
        window.update()  # Tk drops the theme's event for a window that does not exist yet
        sv_ttk.set_theme("dark", window)
        theme_colours.apply(window, "dark")
        window.update()
        assert sum(window.winfo_rgb(window.option_get("foreground", "Foreground"))) > 3 * 0xC000
        window.after(800, look)
        with pytest.raises(tk.TclError):  # the dialog ends with its window
            window.tk.call(command, "-initialdir", str(tmp_path))
    finally:
        tokens.set_theme(theme)
    assert seen and all(abs(sum(text) - sum(back)) > 3 * 0x8000 for text, back in seen)

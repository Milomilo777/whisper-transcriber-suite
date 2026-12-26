"""The selected row of a list stands out on both themes (app/theme/theme_colours.py), and no heading
asks for the family "TkDefaultFont", which Tk draws in Arial (app/theme/fonts.py)."""
from __future__ import annotations

import re
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

from app.theme import theme_colours, tokens

APP = Path(__file__).resolve().parents[2] / "app"


def _luminance(colour: str) -> float:
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_the_selected_row_differs_from_the_others(theme):
    sv_ttk = pytest.importorskip("sv_ttk")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        sv_ttk.set_theme(theme, root)
        before = _contrast(str(ttk.Style(root).lookup("Treeview", "background", ["selected"])),
                           str(ttk.Style(root).lookup("Treeview", "background")))
        theme_colours.fix_selected_row(root, theme)
        style = ttk.Style(root)
        row, selected = (str(style.lookup("Treeview", "background", state)) for state in ([], ["selected"]))
        assert selected == tokens.themed(tokens.ROW_SELECTED, theme)
        assert _contrast(selected, row) > before
        assert _contrast(str(style.lookup("Treeview", "foreground", ["selected"])), selected) >= 4.5
        # A list with a row height of its own takes the colour over.
        assert str(style.lookup("Rows48.Treeview", "background", ["selected"])) == selected
    finally:
        root.destroy()


def test_no_widget_asks_for_the_default_font_as_a_family():
    found = [f"{path.relative_to(APP)}:{number}" for path in APP.rglob("*.py") if path.name != "fonts.py"
             for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if re.search(r'font=\("TkDefaultFont"', line)]
    assert found == []


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_file_submenu_arrows_have_contrast_on_windows(monkeypatch, platform):
    from types import SimpleNamespace

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        monkeypatch.setattr(theme_colours, "sys", SimpleNamespace(platform=platform), raising=False)
        bar = tk.Menu(root, tearoff=False)
        menu = tk.Menu(bar, tearoff=False)
        bar.add_cascade(label="File", menu=menu)
        menu.add_command(label="Browse")
        for label in ["Recent files", "oTranscribe", "پرونده‌ها", "文件"]:
            menu.add_cascade(label=label, menu=tk.Menu(menu, tearoff=False))
        menu.add_cascade(label="Custom", menu=tk.Menu(menu, tearoff=False), background="#345678")
        for dark in [True, False, True]:
            text, back = ("#fafafa", "#1c1c1c") if dark else ("#000000", "#ffffff")
            for widget in (bar, menu):
                widget.configure(background=back, foreground=text)
            theme_colours.fix_menu_ticks(root)
            assert not bar.entrycget(0, "background")
            assert not menu.entrycget(0, "background")
            assert str(menu.entrycget(5, "background")) == "#345678"
            for index in range(1, 5):
                bg = str(menu.entrycget(index, "background"))
                if platform != "win32" or not dark:
                    assert not bg
                else:
                    assert _contrast("#000000", bg or back) >= 3
                    assert _contrast(text, bg or back) >= 4.5
    finally:
        root.destroy()


@pytest.mark.parametrize("window_exists", [False, True])
@pytest.mark.parametrize("start", ["light", "dark"])
def test_menu_ticks_are_visible_on_both_themes(start, window_exists):
    """Help > Usage statistics is where the statistics are switched off: its tick must be seen.

    Same order as the app: theme, menu bar, and only then the events of the theme change."""
    sv_ttk = pytest.importorskip("sv_ttk")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")

    def check(theme):
        for menu in (bar, entries, tk.Menu(root, tearoff=False)):
            colours = [root.winfo_rgb(str(menu.cget(o))) for o in ("selectcolor", "background")]
            tick, back = ("#%02x%02x%02x" % tuple(v >> 8 for v in c) for c in colours)
            assert _contrast(tick, back) >= 4.5, (theme, str(menu), tick, back)

    try:
        root.withdraw()
        if window_exists:  # else Tk drops the first theme event
            root.update()
        sv_ttk.set_theme(start, root)
        theme_colours.fix_menu_ticks(root)
        bar = tk.Menu(root)
        entries = tk.Menu(bar, tearoff=False)
        entries.add_checkbutton(label="Usage statistics")
        bar.add_cascade(label="Help", menu=entries)
        root.configure(menu=bar)
        root.update()
        check(start)
        for theme in ("light", "dark", "light"):
            sv_ttk.set_theme(theme, root)
            theme_colours.fix_menu_ticks(root)
            root.update()
            check(theme)
        assert str(root.tk.call("bind", "Menu", "<<ThemeChanged>>")).count("-selectcolor") == 1
    finally:
        root.destroy()


def test_menu_ticks_survive_the_error_in_the_menu_handler_of_the_theme():
    """On Linux sv_ttk colours each menu and then asks the menu's toplevel for its menu bar. A dropdown is
    its own toplevel and has no such option, so the handler ends there with an error."""
    sv_ttk = pytest.importorskip("sv_ttk")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    try:
        root.withdraw()
        sv_ttk.set_theme("light", root)
        root.tk.eval("""proc config_menus {w} {
            $w configure -background #e7e7e7 -selectcolor #ffffff
            $w cget -menu
        }""")
        theme_colours.fix_menu_ticks(root)
        menu = tk.Menu(root, tearoff=False)
        # What Tk does for the event; on Windows a menu gets none.
        root.tk.eval(str(root.tk.call("bind", "Menu", "<<ThemeChanged>>")).replace("%W", str(menu)))
        assert str(menu.cget("background")) == "#e7e7e7"  # the handler ran
        assert str(menu.cget("selectcolor")) == str(menu.cget("foreground")) != "#ffffff"
    finally:
        root.destroy()

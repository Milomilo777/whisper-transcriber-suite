"""The ticks of the real menu bar are visible right after the start, and after a theme switch.

Only Tk 9 (the Microsoft Store build) lets the palette overwrite a colour the program has set;
on Tk 8.6 this also passes without the repaint in ``fix_menu_ticks``."""
from __future__ import annotations

import tkinter as tk
from unittest.mock import patch

import pytest

from tests.app.test_selected_row_colour import _contrast


def _menus(menu: tk.Misc) -> list[tk.Menu]:
    return [child for child in menu.winfo_children() if isinstance(child, tk.Menu)]


@pytest.mark.parametrize("start", ["light", "dark"])
def test_ticks_are_visible_from_the_start(tmp_path, start):
    try:
        root = tk.Tk()
        root.destroy()
    except tk.TclError:
        pytest.skip("No display available for Tkinter tests")
    from app.app import App
    from core.config import DEFAULT_CONFIG

    with patch("core.config.user_config_dir", return_value=tmp_path / "c"), \
         patch("core.config.user_data_dir", return_value=tmp_path / "d"), \
         patch("core.config.user_cache_dir", return_value=tmp_path / "k"), \
         patch("core.stats.post_stats_async", return_value=False), \
         patch("app.app.load_config", return_value={**DEFAULT_CONFIG, "theme": start}), \
         patch("app.app.save_config"):
        app = App()
        try:
            other = "dark" if start == "light" else "light"
            for theme in (start, other, start):
                if theme != str(app.theme_var.get()):
                    app.theme_var.set(theme)
                    app.apply_theme()
                app.update()
                # Any later change of a ttk style sends this too; sv_ttk then sets its palette.
                app.event_generate("<<ThemeChanged>>")
                app.update()
                bar = app.nametowidget(str(app.cget("menu")))
                menus = _menus(bar)
                assert len(menus) >= 3
                for menu in menus:
                    tick, back = ("#%02x%02x%02x" % tuple(v >> 8 for v in app.winfo_rgb(str(menu.cget(option))))
                                  for option in ("selectcolor", "background"))
                    assert _contrast(tick, back) >= 4.5, (theme, str(menu), tick, back)
        finally:
            app.destroy()

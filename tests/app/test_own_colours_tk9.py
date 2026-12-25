"""A widget keeps the colour the program gave it when the theme changes (Tk 9 repainted it)."""
from __future__ import annotations

import pytest

tk = pytest.importorskip("tkinter")

import sv_ttk  # noqa: E402

from app.theme import theme_colours  # noqa: E402


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    r.withdraw()
    yield r
    r.destroy()


def test_a_new_theme_changes_plain_widgets_only(root):
    theme_colours.keep_own_colours(root)
    theme_colours.keep_own_colours(root)  # a second call must not wrap the wrapper
    link = tk.Label(root, text="link", foreground="#5599ff")
    plain = tk.Label(root, text="plain")
    seen = []
    for theme in ("dark", "light", "dark", "light"):
        sv_ttk.set_theme(theme, root)
        root.update()
        seen.append((str(link.cget("foreground")), str(plain.cget("foreground")), str(link.cget("background"))))
    assert [colours[0] for colours in seen] == ["#5599ff"] * 4
    assert seen[1] == seen[3]
    assert seen[1][1] != seen[2][1]
    assert seen[1][2] != seen[2][2]

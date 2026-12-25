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


def test_the_app_keeps_them_from_its_first_theme_on(root, tmp_path, monkeypatch):
    from app import app as app_module
    from core.config import DEFAULT_CONFIG

    for name in ("user_config_dir", "user_data_dir", "user_cache_dir"):
        monkeypatch.setattr(f"core.config.{name}", lambda name=name: tmp_path / name)
    monkeypatch.setattr("core.stats.post_stats_async", lambda *_args, **_options: False)
    monkeypatch.setattr(app_module, "load_config", lambda *_args, **_options: dict(DEFAULT_CONFIG))
    monkeypatch.setattr(app_module, "save_config", lambda *_args, **_options: None)
    order: list = []
    real = sv_ttk.set_theme
    monkeypatch.setattr(app_module.theme_colours, "keep_own_colours", lambda _root: order.append("keep"))
    monkeypatch.setattr(app_module.sv_ttk, "set_theme", lambda *args: order.append("theme") or real(*args))
    app_module.App().destroy()
    assert order[:2] == ["keep", "theme"]

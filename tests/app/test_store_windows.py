"""The Download and video-site tabs of a Store build that has no link downloader. Needs Tk."""
from __future__ import annotations

import tkinter as tk
import types
from tkinter import ttk

import pytest

from app.widgets import smtv_tab, tabs
from core import distribution
from tests.app.test_i18n_wave_4 import _StubApp


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {exc}")
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture
def store(monkeypatch):
    marker = {"schema": 1, "variant": "microsoft-store", "runtime_guards": True, "download_policy": "omit"}
    monkeypatch.setattr(distribution, "_store_metadata", lambda: marker)


def _download_tab(root) -> _StubApp:
    app = _StubApp(root)
    app.app_config = {"download_subtitles_enabled": True, "download_rate_limit_kib": 64}
    app.nb = ttk.Notebook(root)
    app.t8 = ttk.Frame(app.nb)
    app.nb.add(app.t8, text="Videos")
    tabs.build_download_tab(app, ttk.Frame(root))  # type: ignore[arg-type]
    return app


def _entry_of(root: tk.Misc, variable: tk.Variable) -> ttk.Entry:
    todo = list(root.winfo_children())
    while todo:
        widget = todo.pop()
        if isinstance(widget, ttk.Entry) and str(widget.cget("textvariable")) == str(variable):
            return widget
        todo.extend(widget.winfo_children())
    raise AssertionError("no such entry")


def test_store_download_tab_offers_only_what_can_work(root, store):
    app = _download_tab(root)
    assert str(_entry_of(root, app.download_url_var).cget("state")) == "readonly"
    assert "Videos" in app.format_status_var.get()
    assert not app.download_subtitles_var.get() and not app.download_rate_limit_var.get()
    assert not app.download_cookies_combo.master.winfo_manager()
    assert not app.subtitle_lang_combo.master.winfo_manager()
    assert not app.download_start_scale.master.winfo_manager()
    assert app.download_quality_row.winfo_manager()


def test_direct_download_tab_keeps_every_option(root, monkeypatch):
    monkeypatch.setattr(distribution, "_store_metadata", lambda: None)
    app = _download_tab(root)
    assert str(_entry_of(root, app.download_url_var).cget("state")) == "normal"
    assert app.download_subtitles_var.get() and app.download_rate_limit_var.get() == "64"
    assert app.download_cookies_combo.master.winfo_manager()
    assert app.download_start_scale.master.winfo_manager()


def _layout(widget: tk.Misc) -> list[tuple]:
    """Kind, text and grid place of every widget below ``widget``, in order of creation."""
    found = []
    for child in widget.winfo_children():
        text = str(child.cget("text")) if "text" in child.keys() else ""
        if isinstance(child, tk.Canvas):
            text = "|".join(child.itemcget(i, "text") for i in child.find_all() if child.type(i) == "text")
        place = {k: str(v) for k, v in child.grid_info().items() if k != "in"}
        found.append((child.winfo_class(), text, place))
        found.extend(_layout(child))
    return found


def test_the_video_tab_is_the_same_in_both_editions(root, monkeypatch, request):
    """No line about the sites' owners or any other extra: the Store tab is the direct edition's."""
    layouts = {}
    for edition in ("direct", "store"):
        if edition == "store":
            request.getfixturevalue("store")
        else:
            monkeypatch.setattr(distribution, "_store_metadata", lambda: None)
        assert distribution.is_store_build() is (edition == "store")
        app = types.SimpleNamespace(post_to_main=lambda fn: None, log=lambda text: None)
        frame = ttk.Frame(root)
        smtv_tab.build_smtv_tab(app, frame)  # type: ignore[arg-type]
        layouts[edition] = _layout(frame)
    texts = " ".join(text for _kind, text, _place in layouts["store"])
    assert "Browse programs" in texts  # the walk reads the labels
    assert "affiliat" not in texts.lower() and "third-party" not in texts.lower()
    assert layouts["store"] == layouts["direct"]

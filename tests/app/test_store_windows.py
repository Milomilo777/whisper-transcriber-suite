"""Windows of the Store edition: the first-start statistics notice, and the Download and video-site
tabs of a build that has no link downloader. Needs Tk."""
from __future__ import annotations

import tkinter as tk
import types
from tkinter import ttk

import pytest

from app.dialogs import statistics_notice as sn
from app.widgets import smtv_tab, tabs
from core import distribution
from core.integrations import smtv_books, smtv_browse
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


def _notice(root, monkeypatch):
    monkeypatch.setattr(sn.StatisticsNotice, "grab_set", lambda *_: None)
    answers: list[bool | None] = []
    return sn.StatisticsNotice(root, "https://example.invalid/privacy", on_done=answers.append), answers


def _texts(widget: tk.Misc) -> str:
    out = []
    for child in widget.winfo_children():
        if isinstance(child, (ttk.Label, ttk.Checkbutton, ttk.Button)):
            out.append(str(child.cget("text")))
        out.append(_texts(child))
    return "\n".join(out)


def test_the_notice_shows_an_on_switch_what_is_sent_and_the_policy(root, monkeypatch):
    window, answers = _notice(root, monkeypatch)
    opened: list[str] = []
    monkeypatch.setattr(sn.webbrowser, "open", opened.append)
    assert window.switch_var.get() is True and window.switch.instate(["selected"])
    text = _texts(window)
    for part in ("usage statistics", "install id", "word count", "Privacy policy", "not sent"):
        assert part in text
    window.policy_link.event_generate("<Button-1>")
    window._open_policy(None)
    assert set(opened) == {"https://example.invalid/privacy"}
    assert answers == []  # reading the policy is no answer
    window.destroy()


@pytest.mark.parametrize("keep", [True, False])
def test_continue_returns_the_switch(root, monkeypatch, keep):
    window, answers = _notice(root, monkeypatch)
    if not keep:
        window.switch.invoke()
    window.continue_button.invoke()
    assert answers == [keep] and not window.winfo_exists()


def test_closing_the_notice_is_no_answer(root, monkeypatch):
    window, answers = _notice(root, monkeypatch)
    root.tk.call(*root.tk.splitlist(window.protocol("WM_DELETE_WINDOW")))
    assert answers == [None] and not window.winfo_exists()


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


@pytest.mark.parametrize("edition", ["store", "direct"])
def test_only_the_store_tab_names_the_source_of_its_content(root, monkeypatch, request, edition):
    if edition == "store":
        request.getfixturevalue("store")
    else:
        monkeypatch.setattr(distribution, "_store_metadata", lambda: None)
    app = types.SimpleNamespace(post_to_main=lambda fn: None, log=lambda text: None)
    frame = ttk.Frame(root)
    smtv_tab.build_smtv_tab(app, frame)  # type: ignore[arg-type]
    note = app.smtv_state.source_note
    if edition == "direct":
        assert note is None
        return
    text = str(note.cget("text"))
    assert "Third-party content" in text and "not affiliated" in text
    for host in (smtv_browse.SITE.removeprefix("https://"), *smtv_books.ALLOWED_HOSTS):
        assert host in text  # every site the tab reads
    assert note.winfo_manager() == "grid"

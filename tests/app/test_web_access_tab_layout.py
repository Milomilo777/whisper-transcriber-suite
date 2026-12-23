"""The Web / LAN access tab: what a phone needs first, the technical fields behind More options."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import pytest

from app.widgets import tabs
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


def _build(root: tk.Tk, config: dict | None = None):
    app = _StubApp(root)
    app.app_config = dict(config or {})
    page = ttk.Frame(root)
    tabs.build_server_tab(app, page)  # type: ignore[arg-type]
    page.pack()
    root.update_idletasks()
    return app, page


def _entries(widget: tk.Misc) -> dict[str, tk.Misc]:
    found = {}
    for child in widget.winfo_children():
        for option in ("variable", "textvariable"):
            if option in child.keys() and str(child.cget(option)):
                found[str(child.cget(option))] = child
        found.update(_entries(child))
    return found


def test_only_the_technical_fields_wait_under_more_options(root):
    app, page = _build(root)
    fields = _entries(page)
    body = str(app.server_more_options.body)
    hidden = (app.server_port_var, app.server_https_enabled_var, app.server_webhook_url_var,
              app.server_webhook_secret_var)
    for var in hidden:
        assert str(fields[str(var)]).startswith(body)
    for var in (app.server_share_lan_var, app.server_token_var):
        assert not str(fields[str(var)]).startswith(body)
    assert not app.server_more_options.is_open


def test_sharing_stands_first_and_before_the_start_button(root):
    app, page = _build(root)
    share = _entries(page)[str(app.server_share_lan_var)]
    rows = share.master.pack_slaves()
    assert rows.index(share) == 1  # under the title
    assert rows.index(share) < rows.index(app.server_toggle_btn.master)


def test_nothing_is_shared_unless_the_person_ticks_it(root):
    app, _page = _build(root)
    assert app.server_share_lan_var.get() is False
    assert app.server_https_enabled_var.get() is False
    assert app.server_token_var.get() == ""


@pytest.mark.parametrize("config", [
    {"server_port": 9000}, {"server_https_enabled": True},
    {"server_webhook_url": "https://example.org/hook"}, {"server_webhook_secret": "abc"},
])
def test_a_technical_setting_in_use_is_shown(root, config):
    app, _page = _build(root, config)
    assert app.server_more_options.is_open
    assert "server_more_options_open" not in app.app_config

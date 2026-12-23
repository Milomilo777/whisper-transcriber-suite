"""Phone access: the server reads its settings once, at its start; they are grey while it runs."""
from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import core.server
from app import app as app_module
from tests.app.test_web_access_tab_layout import _build, _entries, root  # noqa: F401

App = app_module.App


@pytest.fixture
def server(root, monkeypatch):  # noqa: F811
    app, page = _build(root)
    fields = _entries(page)
    app._server_busy = False
    app._server_handle = None
    app.app_config["server_port"] = 8765
    app.post_to_main = Mock()
    app.log = Mock()
    monkeypatch.setattr(app_module, "save_config", lambda _c: None)
    monkeypatch.setattr(app_module.messagebox, "showerror", Mock())
    monkeypatch.setattr(threading, "Thread", lambda target, **_k: SimpleNamespace(start=target))
    for name in ("_on_server_started", "_on_server_stopped", "_on_server_failed", "_hide_phone_link"):
        setattr(app, name, lambda *a, _n=name: getattr(App, _n)(app, *a))

    def states() -> set[bool]:
        return {bool(fields[str(var)].instate(["disabled"])) for var in (  # type: ignore[attr-defined]
            app.server_share_lan_var, app.server_token_var, app.server_port_var, app.server_https_enabled_var,
            app.server_webhook_url_var, app.server_webhook_secret_var)}
    return app, states


def _handle(**kw):
    return SimpleNamespace(is_running=lambda: True, urls=lambda: ["http://127.0.0.1:8765/"], port=8765,
                           start=lambda *a, **k: None, **kw)


def _run_posted(app) -> None:
    for call in app.post_to_main.call_args_list:
        call.args[0]()
    app.post_to_main.reset_mock()


def test_grey_from_the_start_until_it_stopped(server, monkeypatch):
    app, states = server
    monkeypatch.setattr(core.server, "ServerHandle", lambda **_k: _handle(stop=lambda: None))
    assert states() == {False}
    App._start_server_async(app)
    assert states() == {True}  # "Starting..."
    _run_posted(app)
    assert states() == {True}
    App._stop_server_async(app)
    assert states() == {True}
    _run_posted(app)
    assert states() == {False}


def test_free_again_after_a_failed_start(server, monkeypatch):
    app, states = server
    monkeypatch.setattr(core.server, "ServerHandle", Mock(side_effect=OSError("port in use")))
    App._start_server_async(app)
    assert states() == {True}
    _run_posted(app)
    assert states() == {False}

    def no_thread(**_k):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading, "Thread", no_thread)
    App._start_server_async(app)
    assert states() == {False}


def test_grey_after_a_stop_that_failed(server, monkeypatch):
    app, states = server
    handle = _handle(stop=Mock(side_effect=OSError("busy")), abandon_stop=lambda: None)
    monkeypatch.setattr(core.server, "ServerHandle", lambda **_k: handle)
    App._start_server_async(app)
    _run_posted(app)
    App._stop_server_async(app)
    _run_posted(app)
    assert states() == {True}
    monkeypatch.setattr(threading, "Thread", Mock(side_effect=RuntimeError("no thread")))
    App._stop_server_async(app)
    assert states() == {True}

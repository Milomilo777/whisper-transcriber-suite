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


def test_audio_needs_password_and_shared_audio_needs_https(server):
    app, _ = server
    audio = app.server_speech_check
    keep = app.server_keep_check
    assert str(audio).startswith(str(app.server_more_options.body))
    assert not audio.instate(["selected"]) and not keep.instate(["selected"])
    app.server_token_var.set("  ")
    assert audio.instate(["disabled"]) and keep.instate(["disabled"])
    app.server_token_var.set("example")
    assert audio.instate(["!disabled"]) and keep.instate(["disabled"])
    audio.invoke()
    keep.invoke()
    assert keep.instate(["selected"])
    app.server_share_lan_var.set(True)
    assert audio.instate(["disabled", "!selected"]) and keep.instate(["disabled", "!selected"])
    app.server_https_enabled_var.set(True)
    assert audio.instate(["!disabled", "!selected"])
    audio.invoke()
    app.server_token_var.set("")
    assert audio.instate(["disabled", "!selected"])


def test_stop_receiving_revokes_audio_without_stopping_web_access(server, monkeypatch):
    app, _ = server
    configure = Mock()
    handle = _handle(stop=Mock(), configure_speech=configure, speech_active=Mock(return_value=False),
                     speech_recording=lambda: False)
    monkeypatch.setattr(core.server, "ServerHandle", lambda **_k: handle)
    app.after = Mock(return_value="poll")
    app.after_cancel = Mock()
    app.server_token_var.set("example")
    audio = app.server_speech_check
    keep = app.server_keep_check
    stop = app.server_speech_stop
    audio.invoke()
    assert stop.instate(["disabled"])
    App._start_server_async(app)
    configure.assert_called_once_with(True, False)
    assert audio.instate(["disabled"]) and keep.instate(["disabled"])
    _run_posted(app)
    app._server_busy = True  # The user has not answered the stop prompt yet.
    poll = app.after.call_args.args[1]
    app.after.reset_mock()
    poll()
    assert app.after.called and stop.instate(["disabled"])
    app._server_busy = False  # Declined to stop web access.
    app.after.call_args.args[1]()
    keep.invoke()
    configure.assert_called_with(True, True)
    handle.speech_active.return_value = True
    app.after.call_args.args[1]()
    assert keep.instate(["disabled"]) and stop.instate(["!disabled"])
    stop.invoke()
    app.after_cancel.assert_called_with("poll")
    configure.assert_called_with(False, False)
    assert audio.instate(["!selected"]) and keep.instate(["!selected", "disabled"])
    assert stop.instate(["disabled"])
    handle.stop.assert_not_called()
    handle.speech_active.return_value = False
    audio.invoke()
    configure.assert_called_with(True, False)
    keep.invoke()
    App._stop_server_async(app)
    _run_posted(app)
    assert audio.instate(["!selected"]) and keep.instate(["!selected"])


def test_recording_indicator_follows_agreement_then_restores_permission(server):
    app, _ = server
    handle = app._server_handle = _handle(
        configure_speech=Mock(), speech_active=Mock(return_value=False), speech_recording=Mock(return_value=False))
    keep = app.server_keep_check
    hint = keep.master.master.pack_slaves()[1]
    assert hint.cget("text")
    app.server_token_var.set("example")
    assert not hint.cget("text")
    app.server_speech_check.invoke()
    keep.invoke()
    assert keep.instate(["selected", "!disabled"])
    handle.speech_active.return_value = True
    app.refresh_server_speech()
    assert keep.instate(["!selected", "disabled"])
    receiving = hint.cget("text")
    handle.speech_active.return_value = False
    app.refresh_server_speech()
    assert keep.instate(["selected", "!disabled"])
    handle.speech_active.return_value = handle.speech_recording.return_value = True
    app.refresh_server_speech()
    assert keep.instate(["selected", "disabled"])
    assert hint.cget("text") and hint.cget("text") != receiving
    assert handle.configure_speech.call_count == 2
    app.server_speech_stop.invoke()
    assert not hint.cget("text") and not app.server_keep_var.get()

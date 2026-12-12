"""A failed ``threading.Thread.start()`` must not wedge the UI it armed.

``RuntimeError: can't start new thread`` (thread/handle exhaustion) raises
INTO the caller — ``safe_thread`` only logs exceptions of the target, not of
``start()`` itself. The server start/stop paths, the Deno installer and the
optional-dependency installer each arm a flag and a disabled button (or an
unclosable progress window) BEFORE spawning their worker thread; a failed
start left the Server tab's only toggle disabled forever, killed the
"YouTube helper" feature for the session and orphaned the install window
whose only close path was its own worker. Same guard as tabs.py:918 and
live_tab.py:510 apply to their own thread starts.
"""
from __future__ import annotations

import tkinter as tk
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app import app as app_module
from app.app import App
from core.config import DEFAULT_CONFIG


def _cant_start(monkeypatch) -> None:
    def _raise(self: object) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr("threading.Thread.start", _raise)


class _Btn:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.state_flags: list[str] = []

    def config(self, **kw: object) -> None:
        self.calls.append(kw)

    def state(self, flags: list[str]) -> None:
        self.state_flags.extend(flags)


class _Var:
    def __init__(self, value: object = "") -> None:
        self.value = value

    def get(self) -> object:
        return self.value

    def set(self, value: object) -> None:
        self.value = value


def test_server_start_thread_failure_releases_the_toggle(monkeypatch) -> None:
    _cant_start(monkeypatch)
    logs: list[str] = []
    toggle, open_btn = _Btn(), _Btn()
    fake = SimpleNamespace(
        app_config={"server_max_upload_mb": 512},
        server_port_var=_Var("8765"), server_share_lan_var=_Var(False),
        server_token_var=_Var(""), server_https_enabled_var=_Var(False),
        server_webhook_url_var=_Var(""), server_webhook_secret_var=_Var(""),
        server_toggle_btn=toggle, server_open_btn=open_btn,
        server_status_var=_Var(""), server_url_var=_Var(""),
        log=logs.append,
    )

    App._start_server_async(fake)  # type: ignore[arg-type]

    assert fake._server_busy is False  # type: ignore[attr-defined]
    assert any(c.get("state") == "normal" for c in toggle.calls)
    assert logs, "the failure must be reported in the console"


def test_server_stop_thread_failure_restores_the_running_toggle(monkeypatch) -> None:
    _cant_start(monkeypatch)
    logs: list[str] = []
    toggle, open_btn = _Btn(), _Btn()
    reopened = []
    handle = SimpleNamespace(is_running=lambda: True, abandon_stop=lambda: reopened.append(True))
    fake = SimpleNamespace(
        _server_handle=handle, _server_busy=False,
        server_toggle_btn=toggle, server_open_btn=open_btn,
        server_status_var=_Var(""), server_url_var=_Var(""),
        log=logs.append,
    )

    App._stop_server_async(fake)  # type: ignore[arg-type]

    assert reopened == [True]
    assert fake._server_busy is False  # type: ignore[attr-defined]
    assert any(c.get("state") == "normal" for c in toggle.calls)
    # The stop never happened: the button keeps its Stop label.
    assert any(c.get("text") == "Stop web access" for c in toggle.calls)
    assert logs


def test_running_web_access_survives_an_inner_stop_failure(monkeypatch) -> None:
    def fail():
        raise RuntimeError("no shutdown thread")

    handle = SimpleNamespace(is_running=lambda: True, stop=fail)
    toggle = _Btn()
    fake = SimpleNamespace(
        _server_handle=handle, _server_busy=False, server_toggle_btn=toggle, server_open_btn=_Btn(),
        server_status_var=_Var(""), log=lambda message: None, post_to_main=lambda fn: fn(),
    )
    monkeypatch.setattr("threading.Thread", lambda target, **kw: SimpleNamespace(start=target))
    App._stop_server_async(fake)
    assert fake._server_handle is handle and not fake._server_busy
    assert toggle.calls[-1] == {"text": "Stop web access", "state": "normal"}


def test_deno_install_thread_failure_releases_the_button(monkeypatch) -> None:
    _cant_start(monkeypatch)
    logs: list[str] = []
    button = _Btn()
    fake = SimpleNamespace(
        _js_runtime_installing=False,
        ensure_online=lambda _what: True,
        js_runtime_button=button,
        format_status_var=_Var(""),
        log=logs.append,
    )

    App.install_js_runtime(fake)  # type: ignore[arg-type]

    assert fake._js_runtime_installing is False  # type: ignore[attr-defined]
    assert "!disabled" in button.state_flags
    assert logs


def test_optional_install_thread_failure_closes_its_window(monkeypatch, tmp_path):
    try:
        probe = tk.Tk()
        probe.destroy()
    except tk.TclError:
        pytest.skip("No display available for Tkinter tests")
    (tmp_path / "c").mkdir()
    (tmp_path / "d").mkdir()
    (tmp_path / "k").mkdir()
    with patch("core.config.user_config_dir", return_value=tmp_path / "c"), \
         patch("core.config.user_data_dir", return_value=tmp_path / "d"), \
         patch("core.config.user_cache_dir", return_value=tmp_path / "k"), \
         patch("core.stats.post_stats_async", return_value=False), \
         patch("app.app.load_config", return_value=dict(DEFAULT_CONFIG)), \
         patch("app.app.save_config"):
        app = App()

    destroyed: list[str] = []
    original_destroy = tk.Toplevel.destroy

    def _recording_destroy(self: tk.Toplevel) -> None:
        destroyed.append(str(self))
        original_destroy(self)

    try:
        monkeypatch.setattr(tk.Toplevel, "destroy", _recording_destroy)
        monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
        import core.optional_deps as optional_deps

        monkeypatch.setattr(optional_deps, "is_available", lambda _f: False)
        monkeypatch.setattr(optional_deps, "can_install", lambda: True)
        _cant_start(monkeypatch)

        ok = app._offer_optional_install("alignment", "Word-timestamp alignment", "1 MB")

        assert ok is False
        assert destroyed, "the install window must be closed, not orphaned"
    finally:
        try:
            app.destroy()
        except Exception:
            pass

"""Closed profile folders must identify the blocked location without a traceback."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import config


@pytest.mark.parametrize("denied", [True, False])
def test_cache_marker_access(tmp_path, monkeypatch, caplog, denied):
    cache = tmp_path / "app_config_cache.json"
    cache.write_text('{"key": 1}', encoding="utf-8")
    if denied:
        marker = Mock()
        marker.stat.side_effect = marker.exists.side_effect = PermissionError()
        monkeypatch.setattr(config, "_online_revoked_marker", lambda path: marker)
    assert config.fetch_online_config("", cache_path=cache) == ({} if denied else {"key": 1})
    assert caplog.messages == ([f"You do not have permission to access {tmp_path}."] if denied else [])


@pytest.mark.parametrize("denied", [True, False])
def test_input_check_access(tmp_path, monkeypatch, caplog, denied):
    from app import app

    caplog.clear()
    folder = tmp_path / "data\u200c\u0641\u0627"
    error = PermissionError(13, "denied", str(folder / "partials" / "job.json")) if denied else ValueError()
    monkeypatch.setattr(app, "user_data_dir", lambda: folder, raising=False)
    show = Mock()
    monkeypatch.setattr(app, "show_error", show)
    monkeypatch.setattr(app.threading, "Thread", lambda target, **kw: SimpleNamespace(start=target))
    callbacks = []
    ui = SimpleNamespace(_closing=False, post_to_main=callbacks.append)
    app.App._run_input_check(ui, Mock(side_effect=error), Mock())
    callbacks.pop()()
    message = f"You do not have permission to access {folder}." if denied else "Could not check the files or folders."
    show.assert_called_once_with(ui, "Error", message)
    assert caplog.messages == ([message] if denied else [])


def test_marker_present_or_unverifiable(tmp_path, monkeypatch):
    cache = tmp_path / "cache.json"
    cache.write_text('{"key": 1}', encoding="utf-8")
    config._online_revoked_marker(cache).touch()
    assert config.fetch_online_config("", cache_path=cache) == {}
    marker = Mock()
    marker.stat.side_effect = OSError()
    monkeypatch.setattr(config, "_online_revoked_marker", lambda path: marker)
    assert config.fetch_online_config("", cache_path=cache) == {}

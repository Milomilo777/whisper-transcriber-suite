import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from core import config


def test_launch_waits_for_choice(monkeypatch):
    pending, seen = [], []
    app = SimpleNamespace(_start_ran=False, _quick_start_open=False, _closing=False,
                          after=lambda delay, callback: pending.append(callback), model="old")
    app.open_paths = lambda paths, **kw: ui.App.open_paths(app, paths, **kw)
    monkeypatch.setattr(ui, "batch_choices", lambda host: seen.append(host.model))
    monkeypatch.setattr(ui.App, "_accept_paths", lambda *args: None)
    app.open_paths(["می‌روم.wav", "中文.wav"])
    assert not seen
    app._start_ran = app._quick_start_open = True
    pending.pop()()
    assert not seen
    app.model, app._quick_start_open = "small", False
    pending.pop()()
    assert seen == ["small"] and not pending


def profile(tmp_path, monkeypatch, **values):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: str(path))
    monkeypatch.setattr(config, "migrate_legacy_app_data", lambda: None)
    path.write_text(json.dumps(dict(work_offline=True, initial_prompt="می‌روم 中文", **values)))
    return path


@pytest.mark.parametrize("geom", ["1050x720--90+80", "1050x720+" + "1"*4400 + "+1",
                                  "maximised+" + "1"*4400 + "+0", 42], ids=["dash", "long", "max", "number"])
def test_bad_position(tmp_path, monkeypatch, geom):
    path = profile(tmp_path, monkeypatch, window_geometry=geom)
    raw = path.read_bytes()
    cfg = config.load_config(fetch_online=False)
    assert cfg["window_geometry"] == "" and cfg["initial_prompt"] == "می‌روم 中文"
    assert path.read_bytes() == next(tmp_path.glob("config.json.damaged-*")).read_bytes() == raw


def test_failed_backup_can_retry(tmp_path, monkeypatch):
    path = profile(tmp_path, monkeypatch, window_geometry="1050x720--90+80")
    with monkeypatch.context() as patch:
        patch.setattr(config.os, "fsync", Mock(side_effect=OSError("full")))
        assert config.load_config(fetch_online=False)["window_geometry"] == ""
    assert not list(tmp_path.glob("config.json.damaged-*"))
    config.load_config(fetch_online=False)
    assert next(tmp_path.glob("config.json.damaged-*")).read_bytes() == path.read_bytes()


@pytest.mark.parametrize("broken", ["missing", "truncated"])
def test_write_needs_original_copy(tmp_path, monkeypatch, broken):
    path = profile(tmp_path, monkeypatch, window_geometry="1050x720--90+80")
    raw = path.read_bytes()
    if broken == "missing":
        monkeypatch.setattr(config, "_copy_legacy_settings", Mock(side_effect=OSError("full")))
    else:
        config.load_config(fetch_online=False)
        next(tmp_path.glob("config.json.damaged-*")).write_bytes(raw[:1])
    with pytest.raises(config.ConfigSaveError):
        config.update_config(lambda data: data.update(batch_size=5))
    assert path.read_bytes() == raw

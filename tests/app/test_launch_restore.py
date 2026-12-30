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
    monkeypatch.setattr(ui, "batch_choices", lambda host, **kw: seen.append(host.model))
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


@pytest.mark.parametrize("key", ["theme", "download_folder"])
def test_bad_unicode(tmp_path, monkeypatch, key):
    path = profile(tmp_path, monkeypatch, window_geometry="1050x720+-90+80", **{key: "x\ud83d"})
    raw = path.read_bytes()
    cfg = config.load_config(fetch_online=False)
    assert cfg[key] == config.DEFAULT_CONFIG[key] and cfg["window_geometry"] == "1050x720+-90+80"
    assert path.read_bytes() == next(tmp_path.glob("config.json.damaged-*")).read_bytes() == raw


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_undock(monkeypatch, platform):
    monkeypatch.setattr(ui.sys, "platform", platform)
    host = SimpleNamespace(winfo_vrootx=lambda: -1280, winfo_vrooty=lambda: 0,
                           winfo_vrootwidth=lambda: 2560, winfo_vrootheight=lambda: 1024,
                           geometry=Mock(), _apply_default_geometry=Mock())
    ui.App._apply_saved_geometry(host, "1050x720+3300+142")
    ui.App._apply_saved_geometry(host, "1050x720+-1200+142")
    host._apply_default_geometry.assert_called_once()
    host.geometry.assert_called_once_with("1050x720+-1200+142")


@pytest.mark.parametrize("paused", [True, False])
def test_restore_offline(tmp_path, paused):
    from tests.app.test_download_restart import add, request, window, HistoryDB

    with HistoryDB(tmp_path / "history.db") as db:
        old = window(db)
        task = request(tmp_path)
        if paused:
            task.status, task.paused = "paused", True
        add(old, task)
        db.mark_interrupted_on_launch()
        app = window(db)
        app.ensure_online.return_value = False
        app.download_service.restore_queue(db.interrupted_downloads(), True)
        assert app.ensure_online.call_count == int(not paused)
        assert [t.status for t in app.download_queue] == (["paused"] if paused else [])


@pytest.mark.parametrize("value", [2, -1, 0.5, 1, 0])
def test_numeric_consent(tmp_path, monkeypatch, value):
    profile(tmp_path, monkeypatch, telemetry_opt_in=value, update_check_enabled=value)
    cfg = config.load_config(fetch_online=False)
    expected = value == 1
    assert cfg["telemetry_opt_in"] is expected and cfg["update_check_enabled"] is expected
    cfg["batch_size"] = 5
    config.save_config(cfg)
    again = config.load_config(fetch_online=False)
    assert again["telemetry_opt_in"] is expected and again["update_check_enabled"] is expected


def test_bad_text_does_not_open_switches(tmp_path, monkeypatch):
    profile(tmp_path, monkeypatch, telemetry_opt_in="\ud800", update_check_enabled="\ud800",
            config_url="https://example.org/\ud800", theme="dark")
    cfg = config.load_config(fetch_online=False)
    assert not cfg["telemetry_opt_in"] and not cfg["update_check_enabled"] and not cfg["config_url"]
    assert cfg["theme"] == "dark"


def test_mixed_offline(tmp_path):
    from tests.app.test_download_restart import add, request, window, HistoryDB

    with HistoryDB(tmp_path / "history.db") as db:
        old = window(db)
        paused = request(tmp_path)
        paused.status, paused.paused = "paused", True
        add(old, paused)
        waiting = request(tmp_path)
        waiting.url += "2"
        add(old, waiting)
        db.mark_interrupted_on_launch()
        app = window(db)
        app.ensure_online.return_value = False
        app.download_service.restore_queue(db.interrupted_downloads(), True)
        app.ensure_online.assert_called_once()
        assert not app.download_queue


@pytest.mark.parametrize("extra", [{}, {"\ud800": 1}], ids=["value", "key"])
def test_unrelated_save_keeps_default(tmp_path, monkeypatch, extra):
    profile(tmp_path, monkeypatch, theme="dark", download_folder="x\ud800", **extra)
    cfg = config.load_config(fetch_online=False)
    cfg["batch_size"] = 5
    config.save_config(cfg)
    again = config.load_config(fetch_online=False)
    assert again["download_folder"] == config.DEFAULT_CONFIG["download_folder"]
    assert again["theme"] == "dark" and again["batch_size"] == 5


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

"""Store edition: statistics are on from the start, and "off" (saved now or by 2.6.0) stays off."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import config, distribution, offline, stats
# Its engine list is built once, on import: not first inside a test that plays the Store edition.
from core.backends import availability  # noqa: F401

ROW = {"model": "tiny", "language": "en", "status": "finished"}


@pytest.fixture(params=["store", "direct"])
def edition(monkeypatch, tmp_path, request):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "LocalState"))
    monkeypatch.setattr(distribution, "is_store_build", lambda: request.param == "store")
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def posted(monkeypatch):
    rows: list[dict] = []
    monkeypatch.setattr(offline, "is_offline", lambda *_: False)
    monkeypatch.setattr(stats, "_post", lambda url, row, timeout: rows.append(row))
    return rows


def load():
    return config.load_config(fetch_online=False)


def saved(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def send(cfg) -> bool:
    import threading

    started = stats.post_stats_async(cfg, dict(ROW, install_id=stats.install_id_for(cfg)))
    for thread in threading.enumerate():
        if thread.name == "stats-post":
            thread.join(10)
    return started


def test_a_new_install_sends_from_the_start(edition, posted):
    assert stats._saved_consent_allows(edition)
    cfg = load()
    assert cfg["telemetry_opt_in"] is True
    assert send(cfg)
    assert len(posted) == 1 and posted[0]["install_id"] == cfg["install_id"] != ""
    assert load()["telemetry_opt_in"] is True


@pytest.mark.parametrize("value", [False, "false", 0])
def test_a_saved_off_stays_off(edition, posted, value):
    edition.write_text(json.dumps({"theme": "dark", "telemetry_opt_in": value}), encoding="utf-8")
    cfg = load()
    assert cfg["telemetry_opt_in"] is False
    cfg["theme"] = "light"
    config.save_config(cfg)
    assert saved(edition)["telemetry_opt_in"] is False
    again = load()
    assert again["telemetry_opt_in"] is False
    assert not send(again)
    assert posted == [] and not again.get("install_id")


def test_a_choice_lost_with_a_damaged_file_is_off(edition, posted):
    edition.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    edition.with_name(edition.name + ".corrupt").write_text("{", encoding="utf-8")
    cfg = load()
    assert cfg["telemetry_opt_in"] is False and not send(cfg)
    assert posted == []


def test_the_help_switch_turns_off_at_once_and_survives_a_restart(edition, posted):
    from app import app as ui

    cfg = load()
    assert send(cfg)
    state = {"on": True}
    var = SimpleNamespace(get=lambda: state["on"], set=lambda on: state.update(on=on))
    host = SimpleNamespace(app_config=cfg, telemetry_opt_in_var=var, log=Mock(), _refresh_network_log_window=Mock())
    var.set(False)
    ui.App._save_telemetry_pref(host)
    assert stats._ERASURE_DONE.wait(10)
    assert not send(cfg) and len(posted) == 1  # the row from before the click
    assert saved(edition)["telemetry_opt_in"] is False and not saved(edition)["install_id"]
    restarted = load()
    assert restarted["telemetry_opt_in"] is False and not send(restarted)
    var.set(True)
    ui.App._sync_telemetry_menu(SimpleNamespace(app_config=restarted, telemetry_opt_in_var=var))
    assert state["on"] is False  # the menu shows the saved state


def test_the_store_privacy_text_says_so(monkeypatch):
    from app import app as ui
    from app.widgets import offline_status

    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    text = json.dumps(ui.build_about_sections())
    assert "on from the start" in text and "Help" in text and "install id" in text
    assert "off by default" not in text
    assert "usage statistics" in " ".join(offline_status.network_use_lines(dict(config.DEFAULT_CONFIG)))


@pytest.mark.parametrize("payload", [{}, {"theme": "dark", "custom": "می‌روم"}])
def test_settings_without_the_choice_stay_on(edition, posted, payload):
    # Since Store 2.7.0 every edition leaves an untouched default out of the file.
    edition.write_text(json.dumps(payload), encoding="utf-8")
    assert stats._saved_consent_allows(edition) and stats.automatic_stats_allowed(payload)
    cfg = load()
    assert cfg["telemetry_opt_in"] is True and send(cfg) and len(posted) == 1
    config.save_config(cfg)
    config.update_config(lambda data: data.update(theme="light"))
    assert "telemetry_opt_in" not in saved(edition) and load()["telemetry_opt_in"] is True


@pytest.mark.parametrize("value", [False, True])
def test_a_saved_choice_wins(edition, value):
    payload = {"telemetry_opt_in": value}
    edition.write_text(json.dumps(payload), encoding="utf-8")
    assert stats.automatic_stats_allowed(payload) is value
    assert stats._saved_consent_allows(edition) is value
    assert load()["telemetry_opt_in"] is value

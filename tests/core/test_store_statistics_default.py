"""Store edition: statistics are on from the start, and "off" (saved now or by 2.6.0) stays off."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import config, distribution, offline, stats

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
def test_existing_keyless_profile_keeps_270_consent(edition, posted, payload):
    edition.write_text(json.dumps(payload), encoding="utf-8")
    expected = not distribution.is_store_build()
    assert stats._saved_consent_allows(edition) is expected
    assert stats.automatic_stats_allowed(payload) is expected
    cfg = load()
    assert cfg["telemetry_opt_in"] is expected
    assert send(cfg) is expected
    assert len(posted) == int(expected)
    config.save_config(cfg)
    assert load()["telemetry_opt_in"] is expected
    if not expected:
        cfg["telemetry_opt_in"] = True
        config.save_config(cfg)
        assert saved(edition)["telemetry_opt_in"] is True
        assert load()["telemetry_opt_in"] is True


def test_first_partial_save_distinguishes_new_from_existing(edition):
    config.update_config(lambda data: data.update(theme="dark"))
    assert load()["telemetry_opt_in"] is True
    edition.write_text("{}", encoding="utf-8")
    config.update_config(lambda data: data.update(theme="dark"))
    assert load()["telemetry_opt_in"] is (not distribution.is_store_build())


@pytest.mark.parametrize("value", [False, True])
def test_explicit_consent_needs_no_store_marker(edition, monkeypatch, value):
    payload = {"telemetry_opt_in": value}
    edition.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(distribution, "legacy_telemetry_default", Mock(side_effect=AssertionError))
    assert stats.automatic_stats_allowed(payload) is value
    assert stats._saved_consent_allows(edition) is value


def test_first_save_pins_new_store_consent_even_without_a_full_snapshot(edition):
    config.save_config({"theme": "dark"})
    assert load()["telemetry_opt_in"] is True
    if distribution.is_store_build():
        assert saved(edition)["telemetry_opt_in"] is True

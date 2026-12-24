"""Store edition: statistics start only after the first-start notice was read and answered."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import config, distribution, offline, stats
from core.config import STATISTICS_NOTICE_DUE as DUE


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "LocalState"))
    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def saved(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load():
    return config.load_config(fetch_online=False)


def test_new_profile_is_due_and_sends_nothing(store, monkeypatch):
    monkeypatch.setattr(stats, "_post", Mock(side_effect=AssertionError("nothing may be sent")))
    cfg = load()
    assert cfg[DUE] is True and cfg["telemetry_opt_in"] is False
    assert stats.install_id_for(cfg) == ""
    assert not stats.post_stats_async(cfg, {"status": "finished"})
    assert not stats.post_download_failure(cfg, "video_download_error", "network")
    assert not cfg.get("install_id")


def test_other_settings_do_not_answer_the_notice(store):
    cfg = load()
    cfg["chime_on_complete"] = False
    config.save_config(cfg)
    config.save_config(cfg)
    assert "telemetry_opt_in" not in saved(store) and DUE not in saved(store)
    assert load()[DUE] is True
    assert not stats._saved_consent_allows(store)


@pytest.mark.parametrize("first_save", [True, False])
@pytest.mark.parametrize("answer", [True, False])
def test_the_answer_is_kept(store, answer, first_save):
    cfg = load()
    if not first_save:
        config.save_config(cfg)
    cfg[DUE], cfg["telemetry_opt_in"] = False, answer
    config.save_config(cfg)
    assert saved(store)["telemetry_opt_in"] is answer and DUE not in saved(store)
    again = load()
    assert again[DUE] is False and again["telemetry_opt_in"] is answer
    assert stats._saved_consent_allows(store) is answer


@pytest.mark.parametrize("choice", [True, False])
def test_an_earlier_version_choice_stays(store, choice):
    store.write_text(json.dumps({"theme": "dark", "telemetry_opt_in": choice}), encoding="utf-8")
    cfg = load()
    assert cfg[DUE] is False and cfg["telemetry_opt_in"] is choice
    cfg["theme"] = "light"
    config.save_config(cfg)
    assert saved(store)["telemetry_opt_in"] is choice


def test_an_earlier_profile_without_a_choice_gets_the_notice(store):
    store.write_text(json.dumps({"theme": "dark", DUE: False}), encoding="utf-8")
    cfg = load()
    assert cfg[DUE] is True and cfg["telemetry_opt_in"] is False


def test_a_lost_choice_stays_off_without_asking(store):
    store.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    store.with_name(store.name + ".corrupt").write_text("{", encoding="utf-8")
    cfg = load()
    assert cfg[DUE] is False and cfg["telemetry_opt_in"] is False


def test_answer_in_another_window_is_not_undone(store):
    first, second = load(), load()
    second[DUE], second["telemetry_opt_in"] = False, True
    config.save_config(second)
    first["theme"] = "dark"
    config.save_config(first)
    assert saved(store)["telemetry_opt_in"] is True


def test_offline_mode_sends_nothing_after_yes(store, monkeypatch):
    cfg = load()
    cfg[DUE], cfg["telemetry_opt_in"] = False, True
    config.save_config(cfg)
    monkeypatch.setattr(offline, "is_offline", lambda *_: True)
    monkeypatch.setattr(stats, "_post", Mock(side_effect=AssertionError("offline")))
    assert not stats.post_stats_async(cfg, {"status": "finished"})


def test_direct_edition_has_no_notice(monkeypatch, tmp_path):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(distribution, "is_store_build", lambda: False)
    cfg = load()
    assert DUE not in cfg and cfg["telemetry_opt_in"] is True
    config.save_config(cfg)
    assert "telemetry_opt_in" not in saved(Path(config.config_path()))


# --- the window's answer and the Help switch ---------------------------------------------------

@pytest.fixture
def host(store, monkeypatch):
    from app import app as ui

    app = SimpleNamespace(app_config=load(), telemetry_opt_in_var=Mock(), log=Mock(), _quick_start_open=True,
                          _refresh_network_log_window=Mock())
    state = {"on": False}
    app.telemetry_opt_in_var.set.side_effect = lambda value: state.update(on=value)
    app.telemetry_opt_in_var.get.side_effect = lambda: state["on"]
    app._save_telemetry_pref = lambda: ui.App._save_telemetry_pref(app)
    app.answer = lambda on: ui.App._on_statistics_notice_done(app, on)
    return app


@pytest.mark.parametrize("answer", [True, False])
def test_continue_saves_the_switch(store, host, answer):
    host.answer(answer)
    assert saved(store)["telemetry_opt_in"] is answer
    assert host.app_config["telemetry_opt_in"] is answer and host.app_config[DUE] is False
    assert not host.app_config.get("install_id") and host._quick_start_open is False
    assert load()[DUE] is False


def test_closing_the_notice_answers_nothing(store, host):
    host.answer(None)
    config.save_config(host.app_config)
    assert "telemetry_opt_in" not in saved(store)
    assert host.app_config["telemetry_opt_in"] is False and load()[DUE] is True


def test_failed_save_keeps_statistics_off_and_asks_again(store, host, monkeypatch):
    from app import app as ui

    monkeypatch.setattr(ui, "save_config", Mock(side_effect=OSError("disk full")))
    host.answer(True)
    assert host.app_config["telemetry_opt_in"] is False and host.app_config[DUE] is True
    monkeypatch.undo()


def test_turning_it_off_later_deletes_the_id(store, host):
    host.answer(True)
    identity = stats.install_id_for(host.app_config)
    assert identity
    host.telemetry_opt_in_var.set(False)
    host._save_telemetry_pref()
    assert stats._ERASURE_DONE.wait(10)
    assert saved(store)["telemetry_opt_in"] is False and not saved(store)["install_id"]
    assert stats.install_id_for(host.app_config) == ""

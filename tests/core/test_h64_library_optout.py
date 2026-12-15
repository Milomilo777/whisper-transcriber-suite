"""A second app may still have the initial default in memory."""
import json

from core import config, stats


def test_first_job_in_stale_window_cannot_save_an_id_after_opt_out(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: str(path))
    path.write_text('{"theme":"dark"}', encoding="utf-8")
    first = config.load_config(fetch_online=False)
    stale = config.load_config(fetch_online=False)
    assert stale["telemetry_opt_in"] and not stale.get("install_id")
    first["telemetry_opt_in"] = False
    config.save_config(first)
    assert not json.loads(path.read_text(encoding="utf-8")).get("install_id")

    stats.install_id_for(stale)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["telemetry_opt_in"] is False
    assert not saved.get("install_id")

    stale["theme"] = "light"
    config.save_config(stale)
    again = json.loads(path.read_text(encoding="utf-8"))
    assert again["telemetry_opt_in"] is False
    assert not again.get("install_id")
    assert again["theme"] == "light"


def test_stale_id_ignored_for_legacy_off_spelling(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: str(path))
    path.write_text('{"theme":"dark"}', encoding="utf-8")
    stale = config.load_config(fetch_online=False)
    path.write_text('{"telemetry_opt_in":"off"}', encoding="utf-8")
    stats.install_id_for(stale)
    assert not json.loads(path.read_text(encoding="utf-8")).get("install_id")

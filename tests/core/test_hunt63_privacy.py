"""An unrelated settings save after corruption must not reopen network switches."""

from pathlib import Path

from core import config


def test_legacy_switches_migrate_from_latest_disk_values(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"work_offline":"off","telemetry_opt_in":"on","update_check_enabled":1}')
    first = config.load_config(fetch_online=False)
    stale = config.load_config(fetch_online=False)
    first.update(work_offline=True, telemetry_opt_in=False, update_check_enabled=False)
    config.save_config(first)
    stale["theme"] = "dark"
    config.save_config(stale)
    saved = json.loads(path.read_bytes())
    assert saved["work_offline"] is True
    assert saved["telemetry_opt_in"] is False
    assert saved["update_check_enabled"] is False
    assert saved["theme"] == "dark"


def test_old_disabled_identity_is_retired_on_first_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"telemetry_opt_in":false,"install_id":"12345678-abcd-4000-8000-000000000001"}')
    Path(str(path) + ".corrupt").write_bytes(b"{")
    first = config.load_config(fetch_online=False)
    second = config.load_config(fetch_online=False)
    assert not first["install_id"]
    first["telemetry_opt_in"] = True
    config.save_config(first)
    assert not config.load_config(fetch_online=False)["install_id"]
    first["install_id"] = "12345678-abcd-4000-8000-000000000002"
    config.save_config(first)
    second["telemetry_opt_in"] = True
    config.save_config(second)
    assert config.load_config(fetch_online=False)["install_id"] == first["install_id"]


def test_stale_window_save_after_profile_damage_keeps_privacy_closed(tmp_path, monkeypatch):
    from core import offline

    monkeypatch.setattr(offline, "_override", False)
    def switches():
        current = config.load_config(fetch_online=False)
        return current["work_offline"], current["telemetry_opt_in"], current["update_check_enabled"]

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    config.save_config(config.load_config(fetch_online=False))
    stale = config.load_config(fetch_online=False)
    other = config.load_config(fetch_online=False)
    other.update(work_offline=True, telemetry_opt_in=False, update_check_enabled=False)
    config.save_config(other)
    assert switches() == (True, False, False)
    path = Path(config.config_path())
    backup = Path(str(path) + ".bak")
    assert backup.exists()
    backup.write_bytes(b"{")
    path.write_bytes(b'{"work_offline":')
    assert switches() == (True, False, False)

    stale["hotwords"] = "meeting"
    config.save_config(stale)
    assert switches() == (True, False, False)
    assert offline.is_offline()
    assert stale["work_offline"] and not stale["telemetry_opt_in"] and not stale["update_check_enabled"]
    stale["work_offline"] = False
    config.save_config(stale)
    assert switches() == (False, False, False)


def test_copy_save_adopts_stricter_switches_and_forgets_disabled_id(tmp_path, monkeypatch):
    from core import offline

    monkeypatch.setattr(offline, "_override", False)
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    initial = config.load_config(fetch_online=False)
    initial["install_id"] = "12345678-abcd-4000-8000-000000000001"
    config.save_config(initial)
    candidate = initial.copy()
    other = config.load_config(fetch_online=False)
    other.update(work_offline=True, telemetry_opt_in=False)
    config.save_config(other)
    candidate["theme"] = "light"
    config.save_config(candidate)
    assert offline.is_offline() and candidate["work_offline"]
    assert not candidate["telemetry_opt_in"] and not candidate["install_id"]
    assert candidate._config_baseline["work_offline"]
    assert not candidate._config_baseline["telemetry_opt_in"]


def test_recovered_switches_follow_edits_and_preserve_other_windows_choices(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"theme":"dark"}')
    Path(str(path) + ".corrupt").write_bytes(b"{")
    stale = config.load_config(fetch_online=False)
    user = config.load_config(fetch_online=False)
    assert user["work_offline"] and not user["telemetry_opt_in"]
    user.update(work_offline=False, telemetry_opt_in=True)
    config.save_config(user)
    stale["hotwords"] = "meeting"
    config.save_config(stale)
    current = config.load_config(fetch_online=False)
    assert not current["work_offline"] and current["telemetry_opt_in"]
    assert not current["update_check_enabled"] and current["hotwords"] == "meeting"


def test_plain_snapshot_cannot_reopen_recovered_switches(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    stale = dict(config.load_config(fetch_online=False))
    stale["install_id"] = "previous"
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{")
    config.save_config(stale)
    config.save_config(stale)
    current = config.load_config(fetch_online=False)
    assert current["work_offline"] and not current["telemetry_opt_in"]
    assert not current["update_check_enabled"] and not current["install_id"]


def test_normalizing_legacy_privacy_values_is_not_consent_after_damage(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"work_offline":"off","telemetry_opt_in":1,"update_check_enabled":"yes"}')
    stale = config.load_config(fetch_online=False)
    assert not stale["work_offline"] and stale["telemetry_opt_in"]
    path.write_bytes(b"{")
    config.save_config(stale)
    current = config.load_config(fetch_online=False)
    assert current["work_offline"] and not current["telemetry_opt_in"]
    assert not current["update_check_enabled"]


def test_recovered_opt_out_rejects_a_late_install_id(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    stale = config.load_config(fetch_online=False)
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{")
    config.save_config(config.load_config(fetch_online=False))
    stale["install_id"] = "12345678-abcd-4000-8000-000000000001"
    config.save_config(stale)
    current = config.load_config(fetch_online=False)
    assert not current["telemetry_opt_in"] and not current["install_id"]


def test_recovery_does_not_restore_an_old_statistics_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{")
    Path(str(path) + ".bak").write_bytes(
        b'{"telemetry_opt_in":true,"install_id":"12345678-abcd-4000-8000-000000000001"}'
    )
    current = config.load_config(fetch_online=False)
    assert not current["telemetry_opt_in"] and not current["install_id"]
    current["telemetry_opt_in"] = True
    config.save_config(current)
    assert not config.load_config(fetch_online=False)["install_id"]

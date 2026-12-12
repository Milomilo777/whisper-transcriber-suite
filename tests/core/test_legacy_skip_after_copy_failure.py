"""A first-launch Skip is not a request to abandon a pending migration."""

import json

from app.dialogs.quick_start import apply_choice
from core import config
from tests.core.test_config_migration_copy import interrupted_copy, migration  # noqa: F401


def test_skip_after_recovering_disk_space_preserves_legacy_prompt(migration, monkeypatch):
    source, target, data = migration
    data["initial_prompt"] = "Long-standing terms"
    source.write_text(json.dumps(data), encoding="utf-8")
    with monkeypatch.context() as failure:
        interrupted_copy(failure, source, partial=True)
        settings = config.load_config(fetch_online=False)
        assert not target.exists()

    if not settings.get("quick_start_done"):
        apply_choice(settings, None)
        config.save_config(settings)

    reloaded = config.load_config(fetch_online=False)
    assert reloaded["initial_prompt"] == data["initial_prompt"]


def test_save_during_copy_failure_merges_legacy_preferences(migration, monkeypatch):
    source, target, data = migration
    data.update(initial_prompt="Legacy terms", work_offline=False, telemetry_opt_in=True)
    source.write_text(json.dumps(data), encoding="utf-8")
    interrupted_copy(monkeypatch, source, partial=True)
    settings = config.load_config(fetch_online=False)
    assert settings["quick_start_done"] and settings["work_offline"]
    settings["hotwords"] = "Current terms"
    config.save_config(settings)
    disk = json.loads(target.read_text(encoding="utf-8"))
    assert disk["initial_prompt"] == "Legacy terms"
    assert disk["hotwords"] == "Current terms"
    assert disk["work_offline"] and not disk["telemetry_opt_in"]

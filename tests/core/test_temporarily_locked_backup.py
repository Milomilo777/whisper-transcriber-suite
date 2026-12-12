"""A temporary read failure on the only good backup should be recoverable."""

import json
import os
from pathlib import Path

from core import config


def test_good_backup_survives_two_saves_after_read_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    primary = Path(config.config_path())
    primary.parent.mkdir(parents=True, exist_ok=True)
    backup = primary.with_suffix(".json.bak")
    backup.write_text('{"initial_prompt": "custom prompt"}', encoding="utf-8")
    os.utime(backup, (1000000000, 1000000000))
    config._remember_last_good({"work_offline": False, "telemetry_opt_in": True})
    primary.write_text("{", encoding="utf-8")
    real_read = config._read_config_file_keyed

    def busy_backup(path, *, retry_seconds):
        if Path(path) == backup:
            return "unreadable", None, None
        return real_read(path, retry_seconds=retry_seconds)

    with monkeypatch.context() as busy:
        busy.setattr(config, "_read_config_file_keyed", busy_backup)
        settings = config.load_config(fetch_online=False)
        assert settings["work_offline"] is True
        assert settings["telemetry_opt_in"] is False
        settings["hotwords"] = "first save"
        try:
            config.save_config(settings)
        except config.ConfigSaveError:
            assert json.loads(backup.read_text(encoding="utf-8"))["initial_prompt"] == "custom prompt"
            return

    settings["hotwords"] = "second save"
    config.save_config(settings)
    assert any(
        path.exists() and json.loads(path.read_text(encoding="utf-8")).get("initial_prompt") == "custom prompt"
        for path in (primary, backup)
    )

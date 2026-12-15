"""A hub migration must preserve the previous automatic updater choice."""
from core import config
from core.yt_dlp_update import update_mode


def test_reusing_old_models_keeps_automatic_updates(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "current"))
    legacy = {key: tmp_path / "old" / key for key in ("config", "data", "cache")}
    legacy["config"].mkdir(parents=True)
    (legacy["config"] / "config.json").write_text(
        '{"auto_update_yt_dlp": true}', encoding="utf-8",
    )
    old_hub = legacy["cache"] / "models"
    (old_hub / "models--Systran--faster-whisper-small").mkdir(parents=True)
    monkeypatch.setattr(config, "_legacy_app_dirs", lambda: legacy)
    monkeypatch.setattr(config, "_legacy_migration_done", False)

    loaded = config.load_config(fetch_online=False)
    assert loaded["hub_folder"] == str(old_hub)
    assert update_mode(loaded) == "auto"

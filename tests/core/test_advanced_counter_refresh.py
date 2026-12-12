"""Advanced constructs its cloud usage label even with a local engine."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.dialogs.advanced import AdvancedDialog
from core import config


def test_hidden_cloud_usage_label_handles_a_malformed_counter(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"gcloud_stt_minutes_used":"unknown","cloud_stt_minutes_used":7.5}',
                    encoding="utf-8")
    cfg = config.load_config(fetch_online=False)
    assert cfg["gcloud_stt_minutes_used"] == 0.0
    dialog = SimpleNamespace(
        app=SimpleNamespace(app_config=cfg),
        _gcloud_batch_mode=SimpleNamespace(get=lambda: False),
        _gcloud_usage_text=Mock(),
    )

    AdvancedDialog._refresh_gcloud_usage(dialog)

    dialog._gcloud_usage_text.set.assert_called_once()
    assert cfg["cloud_stt_minutes_used"] == 7.5
    path.write_text('{"cloud_stt_minutes_used":"unknown","gcloud_stt_minutes_used":2}', encoding="utf-8")
    config.sync_from_disk(cfg)
    assert cfg["cloud_stt_minutes_used"] == 7.5
    assert cfg["gcloud_stt_minutes_used"] == 2

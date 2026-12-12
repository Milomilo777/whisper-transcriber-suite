"""Changing future job options does not change the work already done."""

from types import SimpleNamespace
from unittest.mock import Mock

from app.dialogs import advanced
from core.backends import google_cloud_stt as cloud
from tests.core.test_advanced_simplified import _V


def test_switch_to_batch_keeps_estimate_for_completed_standard_work(monkeypatch):
    monkeypatch.setattr(advanced, "sync_from_disk", lambda cfg: None)
    monkeypatch.setattr(cloud, "month_marker", lambda now=None: "2026-12")
    cfg = {"gcloud_stt_batch_mode": False}
    backend = cloud.GoogleCloudSttBackend(config=cfg)
    backend._accumulate_usage(100 * 60, None)
    assert cfg["gcloud_stt_minutes_used"] == 100
    dialog = SimpleNamespace(
        app=SimpleNamespace(app_config=cfg), _gcloud_batch_mode=_V(False), _gcloud_usage_text=Mock(),
    )
    standard = f"${cloud.estimate_cost(100, False):.2f}"
    advanced.AdvancedDialog._refresh_gcloud_usage(dialog)
    assert standard in dialog._gcloud_usage_text.set.call_args.args[0]

    cfg["gcloud_stt_batch_mode"] = True
    dialog._gcloud_batch_mode.set(True)
    advanced.AdvancedDialog._refresh_gcloud_usage(dialog)
    assert standard in dialog._gcloud_usage_text.set.call_args.args[0]

    backend._batch_mode = True
    backend._accumulate_usage(50 * 60, None)
    advanced.AdvancedDialog._refresh_gcloud_usage(dialog)
    assert "$1.80" in dialog._gcloud_usage_text.set.call_args.args[0]
    monkeypatch.setattr(cloud, "month_marker", lambda now=None: "2027-01")
    backend._accumulate_usage(10 * 60, None)
    advanced.AdvancedDialog._refresh_gcloud_usage(dialog)
    assert "$0.04" in dialog._gcloud_usage_text.set.call_args.args[0]
    assert cfg["gcloud_stt_standard_minutes"] == 0


def test_legacy_usage_shows_a_range_until_the_month_turns_over():
    text = cloud.format_usage(100, "2026-12", "2026-12", 60)
    assert "$0.40" in text and "$1.60" in text

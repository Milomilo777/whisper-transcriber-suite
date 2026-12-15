"""A clock correction must not put the daily updater on hold for weeks."""
from datetime import datetime, timedelta, timezone
from queue import Queue
from types import SimpleNamespace

from app.services import download_service
from core import yt_dlp_update


def test_daily_update_recovers_after_clock_correction(monkeypatch):
    real_day = datetime(2026, 10, 6, tzinfo=timezone.utc)
    clock = real_day + timedelta(days=30)
    calls = []
    saved = {}

    def check(**kwargs):
        calls.append(clock)
        return yt_dlp_update.UpdateResult("current", completed=True)

    monkeypatch.setattr(yt_dlp_update, "now_utc", lambda: clock)
    monkeypatch.setattr(yt_dlp_update, "update_cached_copy", check)
    monkeypatch.setattr(download_service, "save_config", saved.update)
    app = SimpleNamespace(app_config={"yt_dlp_update_mode": "auto"},
                          download_events=Queue(), entry_file=__file__)
    service = download_service.DownloadService(app)
    service.maybe_update_yt_dlp(task=None)
    assert calls == [clock]
    app.app_config = dict(saved)
    clock = real_day + timedelta(days=2)
    service.maybe_update_yt_dlp(task=None)
    assert len(calls) == 2

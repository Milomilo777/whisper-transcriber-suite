"""An explicitly blank environment address silences automatic sends for this process."""
import pytest

from app import observability
from app.widgets.offline_status import network_use_lines
from core import stats


@pytest.mark.parametrize("address", ["", "   ", None, "https://example.invalid/ping"])
def test_blank_telemetry_override_keeps_usage_local(monkeypatch, address):
    pending = []
    sent = []

    class Deferred:
        def __init__(self, *, target, **kwargs):
            pending.append(target)

        def start(self):
            pass

    monkeypatch.setattr(stats.threading, "Thread", Deferred)
    monkeypatch.setattr(stats, "_saved_consent_allows", lambda path: True)
    monkeypatch.setattr(stats, "_post", lambda *args: sent.append(args))
    cfg = {"telemetry_opt_in": True, "stats_url": "https://example.invalid/run"}
    monkeypatch.setattr(observability, "_CONFIG_PROVIDER", lambda: cfg)
    monkeypatch.delenv("WHISPER_TELEMETRY_URL", raising=False)
    if address is not None:
        monkeypatch.setenv("WHISPER_TELEMETRY_URL", address)
    enabled = address is None or bool(address.strip())
    payload = stats.build_stats_payload(model="base", language="en", audio_duration=1,
                                        transcription_time=1, status="finished")
    assert stats.post_stats_async(cfg, payload) is enabled
    assert observability._telemetry_opted_in() is enabled
    assert any("usage statistics:" in line for line in network_use_lines(cfg)) is enabled
    assert len(pending) == int(enabled)
    if enabled:
        pending.pop()()
        assert [args[0] for args in sent] == [cfg["stats_url"]]
        assert stats.post_stats_async(cfg, payload)
        monkeypatch.setenv("WHISPER_TELEMETRY_URL", "")
        pending.pop()()
        assert len(sent) == 1
    assert cfg["telemetry_opt_in"] is True

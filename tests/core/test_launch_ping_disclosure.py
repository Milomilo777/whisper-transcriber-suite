"""Check privacy should mention the launch identifier even without run statistics."""
import urllib.request

from app import observability
from app.widgets.offline_status import network_use_lines
from core import _threads, config
from tests.core.test_server_webhooks import _Recorder


def test_launch_ping_discloses_its_own_install_id(tmp_path, monkeypatch):
    cfg = {"telemetry_opt_in": True, "stats_url": ""}
    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(observability, "_CONFIG_PROVIDER", lambda: cfg)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kwargs: target())
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", direct.open)

    with _Recorder() as receiver:
        monkeypatch.setenv("WHISPER_TELEMETRY_URL", receiver.url)
        for _ in range(2):
            observability.send_launch_ping_async()
        lines = network_use_lines(cfg)

    ids = [body.get("anonymised_id") for _, body in receiver.received]
    assert len(ids) == 2 and ids[0] and ids[0] == ids[1]
    assert not any("usage statistics:" in line for line in lines)
    message = next(line for line in lines if "Launch ping:" in line)
    assert "install id" in message.lower() or "installation id" in message.lower(), message
    assert "separate" in message.lower()
    assert ids[0] not in message

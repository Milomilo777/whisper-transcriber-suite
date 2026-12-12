"""Language validation must follow the model selected for the next stdio job."""
import io
import json
from unittest.mock import Mock

import pytest

from core.server import mcp_stdio


@pytest.mark.parametrize("kind", ["pair", "file", "url"])
@pytest.mark.parametrize(("previous", "selected", "refuse"), [
    ("tiny", "tiny.en", True),
    ("tiny.en", "tiny", False),
])
def test_stdio_language_check_after_model_change(tmp_path, monkeypatch, previous, selected, refuse, kind):
    from core import config, transcriber

    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "hub_folder": str(tmp_path / "models"), "transcribe_backend": "faster_whisper",
        "mcp_allowed_folders": [str(tmp_path)], "whisper_model": previous,
    }), encoding="utf-8")
    monkeypatch.setattr(config, "config_path", lambda: str(path))
    monkeypatch.setattr(config, "_legacy_config_path", lambda: str(tmp_path / "absent.json"))
    monkeypatch.setattr(config, "_LAST_GOOD", None)
    load = config.load_config
    monkeypatch.setattr(config, "load_config", lambda **kw: load(fetch_online=False))
    monkeypatch.setattr(transcriber, "config", config.load_config())
    assert transcriber.config["whisper_model"] == previous
    media = tmp_path / "talk.wav"
    media.write_bytes(b"audio")
    manager = Mock()
    manager.submit_local.return_value = "job"
    manager.submit_url.return_value = "job"

    def request(name, arguments):
        frame = {"jsonrpc": "2.0", "method": "tools/call", "id": 1,
                 "params": {"name": name, "arguments": arguments}}
        output = io.StringIO()
        mcp_stdio.serve(manager, io.StringIO(json.dumps(frame) + "\n"), output)
        return json.loads(output.getvalue())["result"]

    saved = request("set_settings", {"settings": {"whisper_model": selected}})
    assert not saved["isError"], saved
    assert config.load_config()["whisper_model"] == selected
    if kind == "url":
        result = request("transcribe_url", {"url": "https://example.com/a.mp3", "language": "fr"})
    else:
        hints = {"languages": ["en", "fr"]} if kind == "pair" else {"language": "fr"}
        result = request("transcribe_file", {"path": str(media), **hints})
    assert transcriber.config["whisper_model"] == previous
    assert result["isError"] is refuse, result["content"]
    if refuse:
        assert "English only" in result["content"][0]["text"]
        manager.submit_local.assert_not_called()
        manager.submit_url.assert_not_called()
    elif kind == "pair":
        assert manager.submit_local.call_args.kwargs["language2"] == "fr"
    else:
        (manager.submit_url if kind == "url" else manager.submit_local).assert_called_once()


@pytest.mark.parametrize("hints", [{"languages": ("en", "fr")}, {"language": "fr"}])
def test_queued_language_rechecked_before_execution(monkeypatch, hints):
    from types import SimpleNamespace
    from core import config, transcriber
    from core.server import httpd, mcp

    active = {**config.DEFAULT_CONFIG, "transcribe_backend": "faster_whisper", "whisper_model": "tiny"}
    monkeypatch.setattr(transcriber, "config", active)
    pending = {**active, "whisper_model": "tiny.en"}
    with pytest.raises(mcp._ToolError, match="English only"):
        mcp_stdio._check_queued_language(SimpleNamespace(**hints), pending)
    assert httpd.english_only_problem("fr") is None


def test_model_routing_uses_request_settings_and_restores_http(monkeypatch):
    from core import language_models, transcriber
    from core.server import httpd

    active, pending = {"whisper_model": "tiny.en"}, {"whisper_model": "tiny"}
    monkeypatch.setattr(transcriber, "config", active)
    choose = Mock(return_value=None)
    monkeypatch.setattr(language_models, "web_job_model", choose)
    with httpd.submission_engine(pending):
        httpd.job_language_model("fr")
        choose.assert_called_once_with(pending, "fr", "")
    httpd.job_language_model("fr")
    choose.assert_called_with(active, "fr", "")

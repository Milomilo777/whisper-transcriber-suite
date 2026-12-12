"""An assistant should be able to choose a language from tools/list alone."""

import re
from unittest.mock import Mock

import pytest

from core import config
from core.server import httpd, mcp


@pytest.fixture
def assistant(tmp_path, monkeypatch):
    media = tmp_path / "interview.wav"
    media.touch()
    cfg = {**config.DEFAULT_CONFIG, "mcp_language": "de", "mcp_allowed_folders": [str(tmp_path)]}
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    monkeypatch.setattr(httpd, "english_only_problem", lambda language: None)
    monkeypatch.setattr(httpd, "job_language_model", lambda language, language2="": ("", ""))
    manager = Mock()
    manager.submit_url.return_value = manager.submit_local.return_value = "job"

    def call(name, **kwargs):
        source = {"path": str(media)} if name == "transcribe_file" else {"url": "https://example.org/talk"}
        result = mcp.handle(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": {**source, **kwargs}}},
            manager, app_version="test", client_address="stdio",
        )["result"]
        if result["isError"]:
            return result["content"][0]["text"]
        if name == "transcribe_file":
            return manager.submit_local.call_args.args[3]
        return manager.submit_url.call_args.args[2]

    return call


@pytest.mark.parametrize("name", ["transcribe_file", "transcribe_url"])
def test_language_help_distinguishes_omission_from_auto_detect(assistant, name):
    actual = [assistant(name), assistant(name, language=None), assistant(name, language="")]
    assert actual == ["de", "", ""]
    tool = next(tool for tool in mcp.tool_definitions() if tool["name"] == name)
    help_text = tool["inputSchema"]["properties"]["language"]["description"].lower()
    # Bind each instruction to its outcome, even if both keywords are present.
    saved = re.search(r"\bomit\w*\b[^.;]*?\b(saved|auto)\b", help_text)
    detect = re.search(r"\bnull\b[^.;]*?\b(saved|auto)\b", help_text)
    empty = re.search(r"""(?:''|""|\bempty\b)[^.;]*?\b(saved|auto)\b""", help_text)
    advice = [match[1] if match else None for match in (saved, detect, empty)]
    assert advice == ["saved", "auto", "auto"], (actual, advice, help_text)


def test_unsupported_language_advice_really_selects_auto_detect(assistant):
    message = assistant("transcribe_url", language="bad-code")
    assert "unsupported language" in message
    assert assistant("transcribe_url", language="") == ""
    omitted = assistant("transcribe_url")
    if omitted:
        advice = message.lower()
        outcome = re.search(r"\bomit\w*\b[^.;]*?\b(saved|auto)\b", advice)
        assert outcome is None or outcome[1] == "saved", (omitted, message)
        if "auto-detect" in advice:
            assert re.search(r"""(?:null|empty|''|"")[^.;]*auto-detect""", advice), message

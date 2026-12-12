"""An assistant should be able to choose a language from tools/list alone."""

import re
from contextlib import closing
from unittest.mock import Mock

import pytest

from core import config, language_models, transcriber
from core.server import httpd, mcp
from tests.core.test_server_mcp import _Server, _StubManager, _post_rpc, _rpc, _tool_ok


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


@pytest.mark.parametrize("name", ["transcribe_file", "transcribe_url"])
def test_language_help_distinguishes_saved_from_automatic(tmp_path, monkeypatch, name):
    cfg = {**config.DEFAULT_CONFIG, "mcp_language": "fa", "mcp_allowed_folders": [str(tmp_path)]}
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    monkeypatch.setattr(transcriber, "config", {**config.DEFAULT_CONFIG, "transcribe_backend": "faster_whisper"})
    persian = language_models.LANGUAGE_MODELS["fa"]
    monkeypatch.setattr(language_models, "installed_here",
                        lambda row, cfg=None: name == "transcribe_file" and row == persian)
    media = tmp_path / "sample.wav"
    media.write_bytes(b"audio")
    links = _StubManager()
    with _Server(tmp_path) as server, closing(server.conn()) as conn:
        server.manager.stop()  # Inspect staged jobs without decoding.
        monkeypatch.setattr(server.manager, "submit_url", links.submit_url)  # No DNS or download.
        tools = _post_rpc(conn, _rpc("tools/list"))["result"]["tools"]
        tool = next(t for t in tools if t["name"] == name)
        help_text = tool["inputSchema"]["properties"]["language"]["description"].lower()
        manager = server.manager if name == "transcribe_file" else links
        jobs = []
        for i, override in enumerate(({}, {"language": None}, {"language": ""}), start=2):
            args = {"path": str(media)} if name == "transcribe_file" else {"url": "https://example.invalid/a"}
            request = _rpc("tools/call", {"name": name, "arguments": {**args, **override}}, i)
            job_id = _tool_ok(_post_rpc(conn, request))["structuredContent"]["job_id"]
            jobs.append(manager.get(job_id))

    assert [job.language for job in jobs] == ["fa", "", ""]
    if name == "transcribe_file":
        assert [job.language_model for job in jobs] == [persian.model, "", ""]
    assert re.search(r"omit\w*\b[^.;,]*\bsaved\b", help_text), help_text
    assert re.search(r"null\b[^.;]*(?:empty|''|\"\")[^.;]*auto-detect", help_text), help_text

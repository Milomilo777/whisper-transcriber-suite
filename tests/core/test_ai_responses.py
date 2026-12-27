import json
from types import SimpleNamespace

import pytest

from core import llm


@pytest.mark.parametrize("reason", ["content_filter", "tool_calls", None, "", "stop"])
@pytest.mark.parametrize("kind", ["remote", "embedded", "server"])
def test_regular_finish_only(reason, kind, monkeypatch, tmp_path):
    text = "می‌روم"
    choice = {"message": {"content": text}}
    if reason is not None:
        choice["finish_reason"] = reason
    data = {"choices": [choice]}
    if kind == "remote":
        runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("http://localhost", "test"))
        monkeypatch.setattr(runner, "_post_once", lambda *a: json.dumps(data).encode())
    elif kind == "embedded":
        runner = llm.LLMRunner(llm.LLMConfig("unused"))
        runner._llama = SimpleNamespace(create_chat_completion=lambda **kw: data)
    else:
        from .test_local_ai import _runner, _Server
        runner = _runner(_Server(lambda p: text, reason), tmp_path)
    failed = []
    result = llm.translate_segments(runner, [{"text": "你好"}], failed=failed)
    assert (result, failed) == (([text], []) if reason == "stop" else ([""], [0]))
    assert not result.shortened_count


@pytest.mark.parametrize("value", [{}, ["bad"], False, 42, None])
def test_invalid_content_is_an_error(value, monkeypatch):
    data = {"choices": [{"message": {"content": value}, "finish_reason": "stop"}]}
    remote = llm.RemoteLLMRunner(llm.RemoteLLMConfig("http://localhost", "test"))
    monkeypatch.setattr(remote, "_post_once", lambda *a: json.dumps(data).encode())
    with pytest.raises(llm.RemoteLLMError, match="unexpected response"):
        remote.ask("你好", "Why?")
    local = llm.LLMRunner(llm.LLMConfig("unused"))
    local._llama = SimpleNamespace(create_chat_completion=lambda **kw: data)
    with pytest.raises(ValueError, match="content"):
        local.translate("می‌روم")


@pytest.mark.parametrize("value", [{}, ["bad"], False, 42])
def test_invalid_stream_piece(value, monkeypatch):
    import io
    from core import local_llm_server as server
    data = {"choices": [{"delta": {"content": value}, "finish_reason": "stop"}]}
    stream = server.ChatStream(io.BytesIO(), io.BytesIO(), str)
    body = io.BytesIO(b"data: " + json.dumps(data).encode() + b"\n")
    monkeypatch.setattr(stream, "_response", lambda: body)
    with pytest.raises(server.LocalLLMError, match="content"):
        list(stream)

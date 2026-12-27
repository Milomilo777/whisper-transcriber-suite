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

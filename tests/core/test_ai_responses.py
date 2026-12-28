import json
from types import SimpleNamespace

import pytest

from core import llm


@pytest.mark.parametrize("reason", ["content_filter", "tool_calls", None, "", "eos", "stop"])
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
    # A compatible service may give no reason, or its own word, for a complete answer.
    complete = reason == "stop" or (kind == "remote" and reason in (None, "", "eos"))
    assert (result, failed) == (([text], []) if complete else ([""], [0]))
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


@pytest.mark.parametrize("code", [401, 400])
def test_refused_key_stops_calls_only_for_auth(monkeypatch, code):
    from .test_llm_robust import _script, _Resp, _http_error, _runner
    calls = _script(monkeypatch, [_Resp(), lambda r: _http_error(r, code), _Resp()])
    failed = []
    result = llm.translate_segments(_runner(), [{"text": t} for t in ("می‌روم", "你好", "Hi")], failed=failed)
    assert len(calls) == (2 if code == 401 else 3)
    assert result == ["ok", "", "" if code == 401 else "ok"]
    assert failed == ([1, 2] if code == 401 else [1])
    assert result.key_refused == (code == 401)


def test_chapter_auth_failure_uses_plain_titles(monkeypatch):
    from .test_llm_robust import _script, _http_error, _runner
    from core import chapters
    calls = _script(monkeypatch, [lambda r: _http_error(r, 401)])
    rows = [{"start": i * 60, "end": i * 60 + 20, "text": "Hello"} for i in range(3)]
    assert len(chapters.build_chapters(rows, runner=_runner(), min_chapter_seconds=5)) == 3
    assert len(calls) == 1


@pytest.mark.parametrize("chunk", [42, {"choices": ["bad"]}, {"choices": [{"delta": False}]}])
def test_invalid_stream_frame_cannot_drop_middle_text(chunk, monkeypatch):
    import io
    from core import local_llm_server as server
    stream = server.ChatStream(io.BytesIO(), io.BytesIO(), str)
    frames = [{"choices": [{"delta": {"content": "Go"}}]}, chunk,
              {"choices": [{"delta": {}, "finish_reason": "stop"}]}]
    body = io.BytesIO(b"".join(b"data: " + json.dumps(f).encode() + b"\n" for f in frames))
    monkeypatch.setattr(stream, "_response", lambda: body)
    with pytest.raises(server.LocalLLMError):
        list(stream)

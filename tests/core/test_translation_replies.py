"""One complete translation per cue, even after a rejected answer."""
import io
import json

import pytest

from core import llm, local_llm_server as server


def _remote(monkeypatch, replies):
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("http://localhost", "test"))
    sent = []

    def post(url, request):
        sent.append(json.loads(request.data))
        return json.dumps({"choices": [next(replies)]}).encode()

    monkeypatch.setattr(runner, "_post_once", post)
    return runner, sent


def _choice(text, reason="stop", index=0):
    return {"message": {"content": text}, "finish_reason": reason, "index": index}


@pytest.mark.parametrize("reason", ["max_tokens", "length"])
def test_empty_at_limit_retries_once(monkeypatch, reason):
    runner, sent = _remote(monkeypatch, iter([_choice("", reason), _choice("می‌روم")]))
    assert llm.translate_segments(runner, [{"text": "Go"}]) == ["می‌روم"]
    assert len(sent) == 2 and sent[1]["max_tokens"] > sent[0]["max_tokens"]


@pytest.mark.parametrize("bad", [
    _choice("cut", ["length"]), _choice("cut", " LENGTH "), _choice("cut", "MAX_TOKENS"),
    _choice("other", index=1), _choice("other", index=False), _choice("cut", "cancelled"),
    dict(_choice("cut"), error={"message": "failed"}),
])
def test_bad_remote_choice_does_not_replace_a_cue(monkeypatch, bad):
    runner, sent = _remote(monkeypatch, iter([bad, _choice("你好", "eos")]))
    failed = []
    assert llm.translate_segments(runner, [{"text": "می‌روم"}, {"text": "Hi"}],
                                  failed=failed) == ["", "你好"]
    assert failed == [0] and len(sent) == 2


@pytest.mark.parametrize("extra", [
    {"index": 1, "delta": {"content": "不"}},
    {"index": False, "delta": {"content": "نه"}},
    {"message": {"content": "not "}},
    {"delta": {"content": "نه"}, "finish_reason": "length"},
    {"error": "failed"},
])
def test_stream_cannot_mix_or_skip_answer_parts(monkeypatch, extra):
    stream = server.ChatStream(io.BytesIO(), io.BytesIO(), str)
    choices = [{"index": 0, "delta": {"content": "می‌روم"}}, extra, {"finish_reason": "stop"}]
    body = io.BytesIO(b"".join(b"data: " + json.dumps({"choices": [c]}).encode() + b"\n"
                               for c in choices))
    monkeypatch.setattr(stream, "_response", lambda: body)
    with pytest.raises(server.LocalLLMError):
        list(stream)


@pytest.mark.parametrize("kind", ["embedded", "server", "remote"])
def test_unrequested_alternatives_are_not_one_answer(kind, monkeypatch):
    choices = [_choice("no"), _choice("yes")]
    if kind == "server":
        stream = server.ChatStream(io.BytesIO(), io.BytesIO(), str)
        data = {"choices": [{"delta": {"content": t}} for t in ("نمی‌", "روم")]}
        body = io.BytesIO(b"data: " + json.dumps(data).encode() + b"\ndata: [DONE]\n")
        monkeypatch.setattr(stream, "_response", lambda: body)
        with pytest.raises(server.LocalLLMError):
            list(stream)
        return
    if kind == "embedded":
        runner = llm.LLMRunner(llm.LLMConfig("unused"))
        runner._llama = SimpleNamespace(create_chat_completion=lambda **kw: {"choices": [_choice("other", index=1)]})
    else:
        runner, _ = _remote(monkeypatch, iter([]))
        monkeypatch.setattr(runner, "_post_once", lambda *a: json.dumps({"choices": choices}).encode())
    assert llm.translate_segments(runner, [{"text": "你好"}]) == [""]

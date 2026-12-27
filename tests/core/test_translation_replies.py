"""One complete translation per cue, even after a rejected answer."""
import json

import pytest

from core import llm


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

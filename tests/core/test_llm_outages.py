import io
import json
from unittest.mock import MagicMock

import pytest

from core import llm


def provider(monkeypatch, failures, code, body):
    reply = MagicMock()
    reply.__enter__.return_value.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
    calls = []

    def send(req, *args, **kwargs):
        calls.append(req.data)
        if len(calls) in failures:
            if not code:
                raise TimeoutError("private")
            raise llm.urllib.error.HTTPError(req.full_url, code, "private", {}, io.BytesIO(body))
        return reply

    monkeypatch.setattr(llm.offline, "open_url", send)
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    return llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://private.invalid", "m")), calls


@pytest.mark.parametrize("code", [402, 400, 403, 429])
@pytest.mark.parametrize("key,value", [("code", "insufficient_quota"), ("type", "seat_budget_exhausted")])
def test_quota_terminal(monkeypatch, code, key, value):
    body = json.dumps({"message": "private" * 100, "error": {key: value}}).encode()
    runner, calls = provider(monkeypatch, {1}, code, body)
    with pytest.raises(llm.RemoteLLMError) as error:
        runner.translate("می‌روم")
    assert "private" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize("body", [b'insufficient_quota', b'{"error":{"code":"rate_limit_exceeded"}}',
                                  b'{"error":{"type":"insufficient_quota"}}' + b' ' * 2000 + b'x'])
def test_transient(monkeypatch, body):
    runner, calls = provider(monkeypatch, {1}, 429, body)
    assert runner.translate("普通") == "ok" and len(calls) == 2


@pytest.mark.parametrize("code", [503, None, 402])
def test_outage_scope(monkeypatch, code, caplog):
    runner, calls = provider(monkeypatch, range(2, 6 if code != 402 else 3), code, b"private")
    failed, progress = [], []
    result = llm.translate_segments(runner, [{"text": "سلام"}] * 1000, failed=failed,
                                    progress_cb=lambda i, n: progress.append(i))
    assert len(calls) == (2 if code == 402 else 5)
    assert result == ["ok"] + [""] * 999 and failed == list(range(1, 1000))
    assert progress == list(range(1, 1001)) and "private" not in caplog.text
    assert runner.translate("سلام") == "ok"


def test_single_bad_input(monkeypatch):
    runner, _ = provider(monkeypatch, {1}, 400, b"bad input")
    assert llm.translate_segments(runner, [{"text": "x"}] * 2) == ["", "ok"]

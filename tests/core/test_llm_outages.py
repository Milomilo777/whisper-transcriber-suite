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
    with pytest.raises(llm.RemoteLLMProviderStop) as error:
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
    runner, calls = provider(monkeypatch, range(2, 10 if code != 402 else 3), code, b"private")
    failed, progress = [], []
    result = llm.translate_segments(runner, [{"text": "سلام"}] * 1000, failed=failed,
                                    progress_cb=lambda i, n: progress.append(i))
    assert len(calls) == (2 if code == 402 else 9)
    assert result == ["ok"] + [""] * 999 and failed == list(range(1, 1000))
    assert progress == list(range(1, 1001)) and "private" not in caplog.text
    assert runner.translate("سلام") == "ok"


@pytest.mark.parametrize("code", [503, None])
def test_one_line_that_always_fails_does_not_end_the_pass(monkeypatch, code):
    runner, calls = provider(monkeypatch, {*range(2, 6), *range(7, 11)}, code, b"private")
    failed = []
    assert llm.translate_segments(runner, [{"text": "x"}] * 5, failed=failed) == ["ok", "", "ok", "", "ok"]
    assert failed == [1, 3] and len(calls) == 11


def test_single_bad_input(monkeypatch):
    runner, _ = provider(monkeypatch, {1}, 400, b"bad input")
    assert llm.translate_segments(runner, [{"text": "x"}] * 2) == ["", "ok"]

@pytest.mark.parametrize("tail,terminal", [(b"", True), (b',"bad":NaN', False)])
def test_exact_read_limit(monkeypatch, tail, terminal):
    raw = b'{"error":{"type":"insufficient_quota"}' + tail + b'}'
    runner, calls = provider(monkeypatch, {1}, 429, raw.ljust(2000 if terminal else 100))
    if terminal:
        with pytest.raises(llm.RemoteLLMProviderStop):
            runner.translate("x")
    else:
        assert runner.translate("x") == "ok"
    assert len(calls) == (1 if terminal else 2)


def test_chapter_outage(monkeypatch):
    from core import chapters

    runner, calls = provider(monkeypatch, range(1, 5), 503, b"private")
    rows = [{"text": "你好", "start": 0, "end": 10}]
    bounds = [chapters.ChapterBoundary(start=0, end=10, segment_start=0, segment_end=0)] * 3
    assert chapters.title_chapters_with_llm(rows, bounds, runner=runner) == chapters.title_chapters_with_llm(rows, bounds)
    assert len(calls) == 4


def test_cancel_during_backoff(monkeypatch):
    import threading

    cancel = threading.Event()
    runner, calls = provider(monkeypatch, {1}, 503, b"private")
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: cancel.set())
    assert llm.translate_segments(runner, [{"text": "x"}] * 3, cancel_event=cancel) == [""] * 3
    assert len(calls) == 1
    assert runner.translate("x") == "ok"

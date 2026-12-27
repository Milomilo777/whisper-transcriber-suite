"""The current cue must also respect Cancel before retrying."""
import threading
from types import SimpleNamespace

from core import llm


def test_cancel_during_retry_wait_prevents_the_next_attempt(monkeypatch):
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid/v1", "test"))
    cancel = threading.Event()
    calls = []

    def respond(url, request):
        calls.append(url)
        if len(calls) == 1:
            raise llm._RetryableLLMError("Try again", retry_after=1.0, rate_limited=True)
        return b'{"choices":[{"message":{"content":"Too late"}}]}'

    def cancel_during_wait(delay):
        cancel.set()
        return True

    monkeypatch.setattr(llm.offline, "is_offline", lambda *args: False)
    monkeypatch.setattr(llm, "time", SimpleNamespace(sleep=cancel_during_wait))
    monkeypatch.setattr(cancel, "wait", cancel_during_wait)
    monkeypatch.setattr(runner, "_post_once", respond)
    llm.translate_segments(runner, [{"text": "Meeting notes."}], cancel_event=cancel)
    assert cancel.is_set()
    assert len(calls) == 1


def test_cancel_after_empty_reply_prevents_budget_retry_and_does_not_poison_next_batch(monkeypatch):
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid/v1", "test"))
    cancel = threading.Event()
    calls = []

    def respond(url, request):
        calls.append(url)
        if len(calls) == 1:
            cancel.set()
            return b'{"choices":[{"message":{"content":""},"finish_reason":"length"}]}'
        return b'{"choices":[{"finish_reason":"stop","message":{"content":"New pass"}}]}'

    monkeypatch.setattr(llm.offline, "is_offline", lambda: False)
    monkeypatch.setattr(runner, "_post_once", respond)
    assert llm.translate_segments(runner, [{"text": "First"}], cancel_event=cancel) == [""]
    assert len(calls) == 1
    assert llm.translate_segments(runner, [{"text": "Second"}]) == ["New pass"]
    assert len(calls) == 2


def test_offline_during_retry_wait_preserves_the_prefix(monkeypatch):
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid/v1", "test"))
    calls = []
    switched = threading.Event()

    def respond(url, request):
        calls.append(url)
        if len(calls) == 1:
            return b'{"choices":[{"finish_reason":"stop","message":{"content":"First"}}]}'
        raise llm._RetryableLLMError("retry")

    monkeypatch.setattr(llm.offline, "is_offline", switched.is_set)
    monkeypatch.setattr(llm, "time", SimpleNamespace(sleep=lambda delay: switched.set()))
    monkeypatch.setattr(runner, "_post_once", respond)
    assert llm.translate_segments(runner, [{"text": "One"}, {"text": "Two"}]) == ["First", ""]
    assert len(calls) == 2

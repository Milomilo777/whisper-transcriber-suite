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

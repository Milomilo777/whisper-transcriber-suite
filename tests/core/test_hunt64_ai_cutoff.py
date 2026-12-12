"""A nonempty answer can still be explicitly incomplete."""
import json
from types import SimpleNamespace

import pytest

from core import llm


@pytest.mark.parametrize("provider", ["local", "remote", "remote-after-empty"])
def test_length_limited_translation_is_completed_or_flagged(provider, monkeypatch):
    prefix = "The meeting is"
    complete = "The meeting is cancelled."
    attempts = []

    def respond(**kwargs):
        attempts.append(True)
        if provider == "remote-after-empty" and len(attempts) == 1:
            text = ""
        elif len(attempts) == (2 if provider == "remote-after-empty" else 1):
            text = prefix
        else:
            text = complete
        reason = "stop" if text == complete else "length"
        return {"choices": [{"message": {"content": text}, "finish_reason": reason}]}

    if provider == "local":
        runner = llm.LLMRunner(llm.LLMConfig("unused"))
        runner._llama = SimpleNamespace(create_chat_completion=respond)
    else:
        runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid/v1", "test"))
        monkeypatch.setattr(llm.offline, "is_offline", lambda *args: False)
        monkeypatch.setattr(runner, "_post_once", lambda *args: json.dumps(respond()).encode())

    failed = []
    translations = llm.translate_segments(
        runner, [{"text": "Meeting cancelled."}], failed=failed,
    )
    assert attempts
    assert (translations, failed) in [([complete], []), ([""], [0])]
    if failed:
        assert translations.shortened_count == 1


def test_cutoff_does_not_hide_the_next_complete_cue():
    runner = llm.LLMRunner(llm.LLMConfig("unused"))
    reasons = iter(("length", "stop"))
    runner._llama = SimpleNamespace(create_chat_completion=lambda **kw: {
        "choices": [{"message": {"content": "Translation"}, "finish_reason": next(reasons)}],
    })
    failed = []
    translated = llm.translate_segments(runner, [{"text": "One"}, {"text": "Two"}], failed=failed)
    assert (translated, failed) == (["", "Translation"], [0])
    assert translated.shortened_count == 1

"""The local viewer needs the same missing-context notice as the remote viewer."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv
from core import _threads, config, llm
from tests.app.test_ai_worker_startup import viewer


def test_local_action_items_disclose_omitted_assignment(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    runner = llm.LLMRunner(llm.LLMConfig("unused"))
    prompts = []

    def respond(*, messages, **kwargs):
        prompts.append(messages[0]["content"])
        return {"choices": [{"message": {"content": "[]"}, "finish_reason": "stop"}]}

    runner._llama = SimpleNamespace(create_chat_completion=respond)
    state = viewer()
    state.language = "en"
    state._get_llm_runner = lambda: (runner, "")
    state._run_ai_task = tv.TranscriptViewer._run_ai_task.__get__(state)
    state._full_transcript_text = tv.TranscriptViewer._full_transcript_text.__get__(state)

    def extract(text):
        state.segments = [{"text": text}]
        tv.TranscriptViewer._run_action_items(state)
        result = state._ai_pending_result
        assert Path(result.saved_path).read_text(encoding="utf-8").endswith(result.text)
        assert result.text in state.results[-1][0]
        return result.text

    padding = "Background discussion. " * 500
    assignment = "Please send the contract by noon."
    trimmed = extract(padding + assignment + padding)
    assert runner.last_trimmed is True
    assert llm._TRUNCATION_MARKER in prompts[0] and assignment not in prompts[0]
    full = extract("Nothing was agreed.")
    assert runner.last_trimmed is False
    assert llm._TRUNCATION_MARKER not in prompts[1]
    assert full == "(no action items detected)"
    assert trimmed == tv._with_trim_note(SimpleNamespace(last_trimmed=True), full)


@pytest.mark.parametrize("provider", ["local", "remote"])
def test_translation_preview_retains_explicitly_incomplete_reply(monkeypatch, tmp_path, provider):
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    if provider == "local":
        runner = llm.LLMRunner(llm.LLMConfig("unused"))
        runner._llama = SimpleNamespace(create_chat_completion=lambda **kw: {
            "choices": [{"message": {"content": "Partial reply"}, "finish_reason": "length"}],
        })
    else:
        runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid/v1", "test"))
        monkeypatch.setattr(runner, "_chat_once", lambda *a, **kw: ("Partial reply", "length"))
    state = viewer()
    state._ai_target_lang_var = SimpleNamespace(get=lambda: "English")
    state._get_llm_runner = lambda: (runner, "")
    state._run_ai_task = tv.TranscriptViewer._run_ai_task.__get__(state)
    state._full_transcript_text = tv.TranscriptViewer._full_transcript_text.__get__(state)
    tv.TranscriptViewer._run_translate_preview(state)
    result = state._ai_pending_result
    assert "Shortened" in result.text and "Partial reply" in result.text
    assert result.text == state._ai_copy_text and result.text in state.results[-1][0]
    assert Path(result.saved_path).read_text(encoding="utf-8").endswith(result.text)

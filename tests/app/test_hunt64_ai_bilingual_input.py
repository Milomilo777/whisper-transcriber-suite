"""A normal reply to a partial cue cannot certify the entire translation."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv
from core import _threads, config, llm
from tests.app.test_ai_worker_startup import viewer


@pytest.mark.parametrize("also_refused", [False, True])
def test_bilingual_completion_accounts_for_cut_input_before_last_cue(tmp_path, monkeypatch, also_refused):
    state = viewer()
    clause = "Exclude the final order."
    state.segments[0]["text"] = "Order details. " * 55 + clause + " Details follow." * 55
    state.segments.append({"start": 2.0, "end": 3.0, "text": "End of orders."})
    if also_refused:
        state.segments.append({"start": 4.0, "end": 5.0, "text": "Separate request."})
    state.json_path = str(tmp_path / "talk.json")
    Path(state.json_path).write_text(json.dumps(state.segments), encoding="utf-8")
    state.media_path = ""
    state._ai_target_lang_var = SimpleNamespace(get=lambda: "French")
    state._ai_cancel_btn = SimpleNamespace(pack=lambda **kw: None, pack_forget=lambda: None)
    state._ai_progress_var = SimpleNamespace(set=lambda text: None)
    state._finish_bilingual_translate = tv.TranscriptViewer._finish_bilingual_translate.__get__(state)
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig(
        "https://example.invalid/v1", "test", max_input_tokens=512,
    ))
    state._get_llm_runner = lambda: (runner, "")
    prompts, warnings, successes = [], [], []

    def respond(url, request):
        prompts.extend(msg["content"] for msg in json.loads(request.data)["messages"])
        if "Separate request." in prompts[-1]:
            raise llm.RemoteLLMError("refused")
        return b'{"choices":[{"message":{"content":"Translated text"},"finish_reason":"stop"}]}'

    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(runner, "_post_once", respond)
    monkeypatch.setattr(llm.offline, "is_offline", lambda *args: False)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *args, **kw: True)
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **kw: successes.append(a))
    monkeypatch.setattr(tv.messagebox, "showwarning", lambda *a, **kw: warnings.append(a))

    tv.TranscriptViewer._run_bilingual_translate(state)
    assert any("End of orders." in prompt for prompt in prompts)
    assert warnings or successes
    assert any(clause in prompt for prompt in prompts) or (warnings and not successes)
    if not any(clause in prompt for prompt in prompts):
        warning = warnings[0][1]
        assert f"1/{len(state.segments)}" in warning and "Shortened" in warning
        assert ("1 segment(s) could not be translated" in warning) == also_refused
        assert "2 segment(s) could not be translated" not in warning
        srt = next(tmp_path.glob("*.srt")).read_text(encoding="utf-8")
        assert clause in srt and srt.count("Translated text") == 1


def test_local_shortened_cue_is_a_gap_even_if_last_cue_fits():
    runner = llm.LLMRunner(llm.LLMConfig("unused", n_ctx=512))
    runner._llama = SimpleNamespace(create_chat_completion=lambda **kw: {
        "choices": [{"message": {"content": "Answer"}, "finish_reason": "stop"}],
    })
    failed = []
    out = llm.translate_segments(runner, [{"text": "word " * 800}, {"text": "Next"}], failed=failed)
    assert out == ["", "Answer"] and failed == [0]
    assert runner.last_trimmed is False

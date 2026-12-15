"""A nested empty list is insufficient evidence that the reply contains no tasks."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv
from core import _threads, config, llm
from tests.app.test_ai_worker_startup import viewer


@pytest.mark.parametrize("runner_class", [llm.LLMRunner, llm.RemoteLLMRunner])
def test_nested_empty_array_does_not_erase_later_tasks(tmp_path, monkeypatch, runner_class):
    raw = '{"completed":[],"action_items":["Send the report"]}'
    runner = SimpleNamespace(_chat=lambda *args, **kwargs: raw)
    runner.action_items = runner_class.action_items.__get__(runner)
    state = viewer()
    state.language = "en"
    state._full_transcript_text = lambda: "I will send the report tomorrow."
    state._run_ai_task = tv.TranscriptViewer._run_ai_task.__get__(state)
    state._get_llm_runner = lambda: (runner, "")
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())

    tv.TranscriptViewer._run_action_items(state)

    saved = Path(state._ai_pending_result.saved_path).read_text(encoding="utf-8")
    for result in (state.results[-1][0], state._ai_copy_text, saved):
        assert "Send the report" in result
        assert "(no action items detected)" not in result


@pytest.mark.parametrize("raw", [
    'Here are the tasks: {"completed":[],"action_items":["Send it"]}',
    '```json\n{"note":"[]","action_items":["Send it"]}\n```',
    '{"completed":[],"action_items":',
])
def test_preserve_wrapped_or_incomplete_object_as_raw_reply(raw):
    with pytest.raises(llm.ActionItemsFormatError) as error:
        llm._parse_action_items(raw)
    assert error.value.reply == raw

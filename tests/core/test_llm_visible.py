import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core import llm


def fake(kind, answer, finish="stop"):
    data = {"choices": [{"message": {"content": answer, "reasoning": "private"},
                         "finish_reason": finish}]}
    if kind == "remote":
        runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig("https://example.invalid", "m"))
        runner._post_once = lambda *args: json.dumps(data).encode()
        return runner
    if kind == "legacy":
        runner = llm.LLMRunner(llm.LLMConfig(""))
        runner._llama = MagicMock()
        runner._llama.create_chat_completion.return_value = data
        runner._llama.tokenize.side_effect = lambda data, **kw: data
        return runner
    server = MagicMock()
    server.count_tokens.side_effect = len
    stream = server.open_chat.return_value.__enter__.return_value
    stream.__iter__.return_value = list(answer)
    stream.finish_reason = finish
    return llm.LocalServerRunner(SimpleNamespace(context=8192), server)


@pytest.mark.parametrize("kind", ["server", "remote", "legacy"])
def test_visible_answer(kind):
    prefix = ' <THINK mode="fast">private\r\n</think>\n<thinking>private</thinking>'
    runner = fake(kind, prefix + "می‌روم")
    assert runner.translate("hello") == runner.ask("hello", "?") == runner.summarise("hello") == "می‌روم"
    assert fake(kind, prefix + '["ok"]').action_items("hello") == ["ok"]
    with pytest.raises(ValueError):
        runner.translate("<think>literal</think>")
    with pytest.raises(llm.TranslationCutoff) as error:
        fake(kind, prefix + "部分", "length").translate("x")
    assert error.value.partial == "部分"


@pytest.mark.parametrize("answer", ["<think>private", "<thinking>private</think>", "</think>private",
                                    "<think><think>private</think></think>", "<think>private</think>",
                                    "<thin", "<think " + "x" * 100000, "notes\n<think>private</think>"])
def test_reasoning_failure(answer, caplog):
    with pytest.raises(ValueError) as error:
        fake("server", answer).action_items("x")
    assert not isinstance(error.value, llm.ActionItemsFormatError)
    assert "private" not in str(error.value) + caplog.text


@pytest.mark.parametrize("text", ["Think again", "<thinker>", "<think-aloud>", '"<think>literal</think>"',
                                  "Example: <think>literal</think>", "```\n<think>x</think>\n```"])
def test_literal(text):
    assert fake("server", text).ask("x", "?") == text


def test_bad_actions_preserve_only_answer():
    with pytest.raises(llm.ActionItemsFormatError) as error:
        fake("server", "<think>private</think>oops").action_items("x")
    assert error.value.reply == "oops"

@pytest.mark.parametrize("reply", ['["<think>private</think>call"]', '["call\\n<think>private</think>"]',
                                   "notes\n1. <think>private</think>", "notes\n• <think>private</think>",
                                   "private</think>\nvisible"])
def test_hidden_notes(reply):
    with pytest.raises(ValueError) as error:
        fake("server", reply).action_items("x")
    assert not isinstance(error.value, llm.ActionItemsFormatError)


def test_saved_chapter_and_answer(tmp_path, monkeypatch):
    from core import chapters

    runner = fake("remote", "<think>private</think>visible")
    rows = [{"text": "你好", "start": 0, "end": 10}]
    boundaries = [chapters.ChapterBoundary(start=0, end=10, segment_start=0, segment_end=1)]
    assert chapters.title_chapters_with_llm(rows, boundaries, runner=runner) == ["visible"]
    monkeypatch.setattr("core.config.user_data_dir", lambda: tmp_path)
    saved = llm.save_ai_result(runner.ask("你好", "?"), action="Ask", source_json="x")
    assert llm.ai_result_is_saved(saved)
    assert b"private" not in llm._ai_result_payload(saved)


@pytest.mark.parametrize("reply", ['["<think>private</think>",]', '- **<think>private</think>**',
                                   '- [ ] <think>private</think>', 'Example: <think>x</think> private</think>'])
def test_formatted_drafts(reply):
    with pytest.raises(ValueError) as error:
        fake("server", reply).action_items("x")
    assert not isinstance(error.value, llm.ActionItemsFormatError)


def test_quoted_close():
    text = 'He said "use </think> here"'
    assert fake("remote", text).summarise("x") == text

@pytest.mark.parametrize("kind", ["server", "remote", "legacy"])
@pytest.mark.parametrize("mark", ["\ufeff", "\u200f", "\u061c", "\u2067"])
def test_direction_mark_cannot_hide_reasoning(kind, mark):
    runner = fake(kind, mark + "<think>private</think>می‌روم")
    with pytest.raises(ValueError):
        runner.translate("hello")
    with pytest.raises(ValueError) as error:
        fake(kind, mark + "<think>private", "length").translate("hello")
    assert not isinstance(error.value, llm.TranslationCutoff)
    text = mark + "می‌روم"
    assert fake(kind, text).translate("hello") == text


@pytest.mark.parametrize("source,answer", [
    ("\ufeff<think>literal</think>", "<think>literal</think>answer"),
    ("hello", "```\ncode\n\u200f```\n<think>private</think>"),
    ("hello", "\u00ad<think>private</think>"),
])
def test_invisible_reasoning_boundaries(source, answer):
    with pytest.raises(ValueError):
        fake("server", answer).translate(source)


@pytest.mark.parametrize("kind", ["server", "remote", "legacy"])
def test_unwrapped_translation_checks_exposed_reasoning(kind):
    with pytest.raises(ValueError):
        fake(kind, '"<think>private</think>سلام"').translate("hello")
    assert fake(kind, '"می‌روم"').translate("hello") == "می‌روم"
    literal = '"<think>literal</think>"'
    assert fake(kind, literal).translate(literal) == literal


def test_format_mark_does_not_create_code_fence():
    with pytest.raises(ValueError):
        fake("server", "`\u200f``\n<think>private</think>").translate("hello")

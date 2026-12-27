"""Coverage is measured on task inputs, independently of generated bullet deduplication."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core import llm


def compact(text):
    return "".join(text.split())


def uneven(text):
    return sum(1 if c.isascii() else 3 for c in text)


LONG = "A. B\r\n" + "می‌روم ๑๒ ไทย 漢字 Việt " * 2500 + "MID" + "甲" * 50001 + "END"


@pytest.mark.parametrize("count", [len, uneven])
@pytest.mark.parametrize("limit", [17, 3000])
def test_chunk_coverage(count, limit):
    for source in ["x" * limit, "x" * (limit - 1) + ".Y", LONG]:
        parts = llm._split_text(source, count, limit)
        assert all(p.strip() and count(p) <= limit for p in parts)
        assert compact("".join(parts)) == compact(source)


@pytest.mark.parametrize("task,builder", [("summarise", "_local_summary_prompt"),
                                          ("action_items", "_action_items_prompt")])
@pytest.mark.parametrize("source", [" \r\n ", "X" * 3000, "Same.\r\n" * 2000 + LONG])
def test_local_inputs(monkeypatch, task, builder, source):
    seen = []
    original = getattr(llm, builder)

    def capture(text, *args):
        seen.append(text)
        return original(text, *args)

    monkeypatch.setattr(llm, builder, capture)
    server = MagicMock()
    server.count_tokens.side_effect = uneven
    stream = server.open_chat.return_value.__enter__.return_value
    stream.__iter__.return_value = ['["ok"]']
    stream.finish_reason = "stop"
    runner = llm.LocalServerRunner(SimpleNamespace(context=8192), server)
    getattr(runner, task)(source)
    assert not runner.last_trimmed
    assert server.open_chat.call_count == len(seen)
    assert all(p.strip() and uneven(p) <= 3000 for p in seen)
    assert compact("".join(seen)) == compact(source)
    if len(source) <= 3000:
        assert len(seen) == int(bool(source.strip()))

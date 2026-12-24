"""Quote marks that belong to the text survive the clean-up of a translation."""
from __future__ import annotations

import pytest

from core import llm


@pytest.mark.parametrize("reply", [
    '"Oui," dit-il, "non."',
    "\u201cOui,\u201d dit-il, \u201cnon.\u201d",
])
def test_two_quoted_phrases_keep_their_marks(reply):
    assert llm._strip_wrapped_quotes(reply, '"Yes," he said, "no."') == reply


def test_a_quoted_line_stays_quoted():
    assert llm._strip_wrapped_quotes('"Bonjour."', '"Hello."') == '"Bonjour."'
    assert llm._strip_wrapped_quotes('"Bonjour."', "\u00abHello.\u00bb") == '"Bonjour."'


@pytest.mark.parametrize("reply", ['"D\'accord."', "'It's here.'", "\u201cBonjour.\u201d"])
def test_quotes_a_model_added_are_still_removed(reply):
    assert llm._strip_wrapped_quotes(reply, "All right.") == reply[1:-1]


def test_the_runner_passes_the_source(monkeypatch):
    runner = llm.RemoteLLMRunner(llm.RemoteLLMConfig(base_url="https://api.openai.com/v1", model="m"))
    monkeypatch.setattr(runner, "_chat", lambda *a, **k: '"Bonjour."')
    assert runner.translate('"Hello."', target_language="French") == '"Bonjour."'

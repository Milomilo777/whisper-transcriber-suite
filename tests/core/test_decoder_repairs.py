"""Decoder boundary regressions."""
import pytest

from core import loop_guard


@pytest.mark.parametrize("answer", ["Six.", "می‌روم", "لا", "你好", "ไม่", "vâng"])
def test_timed_answer(answer):
    question = dict(start=0, end=2, text="A " + answer + " B?")
    reply = dict(start=2.1, end=2.24, text=answer,
                 words=[dict(word=answer, start=2.1, end=2.24, probability=.99)])
    kept = loop_guard.collapse_micro_cues([question, reply])
    assert len(kept) == 2 and kept[1]["text"] == answer
    assert not kept[1].get("suspect") or answer in ("می‌روم", "vâng")


def test_uncertain_echo():
    answer = dict(start=0, end=.2, text="Six.")
    other = dict(start=.3, end=2, text="Six or seven?")
    kept = loop_guard.collapse_micro_cues([answer, other])
    assert len(kept) == 2 and kept[0]["suspect_reason"] == "repetition"
    assert "suspect" not in answer
    assert loop_guard.collapse_micro_cues([dict(answer, end=0), dict(other, start=0)]) == [dict(other, start=0)]

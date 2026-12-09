"""Splitting a cue and joining the halves again loses and reorders nothing.

Every generated example is a VALID split: the cut falls on a boundary between two timed words, the
word clocks keep the halves in order, and the example is never discarded (no ``assume``, no early
return, no accepted exception). A split or join that the code refuses therefore fails the test
instead of letting the property go unchecked.
"""
from __future__ import annotations

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from core import segment_ops as ops  # noqa: E402

LATIN_WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=7)
CJK_UNIT = st.text(alphabet="你好吗我们世界あいう", min_size=1, max_size=3)
SETTINGS = settings(max_examples=250, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def _cue(units: list[str], joiner: str) -> dict:
    """A cue whose word ``i`` runs from ``10 i + 1`` to ``10 i + 8`` inside ``[0, 10 n]``."""
    return {
        "start": 0.0,
        "end": float(10 * len(units)),
        "text": joiner.join(units),
        "speaker": "A",
        "words": [
            {"word": unit, "start": float(10 * i + 1), "end": float(10 * i + 8)}
            for i, unit in enumerate(units)
        ],
    }


def _check_round_trip(units: list[str], cut: int, joiner: str) -> None:
    cue = _cue(units, joiner)
    offset = len(joiner.join(units[:cut]))
    left, right = ops.split_viewer_cue(cue, offset)

    # Nothing is lost or reordered across the two halves.
    assert [w["word"] for w in left["words"]] + [w["word"] for w in right["words"]] == units
    assert left["words"] == cue["words"][:cut] and right["words"] == cue["words"][cut:]
    assert joiner.join([left["text"], right["text"]]) == cue["text"]
    # The halves keep the cue's span, stay in order and do not overlap.
    assert left["start"] == cue["start"] and right["end"] == cue["end"]
    assert cue["start"] < left["end"] <= right["start"] < cue["end"]
    assert left["speaker"] == right["speaker"] == "A"

    joined = ops.join_viewer_cues(left, right)
    assert joined["text"] == cue["text"]
    assert joined["words"] == cue["words"]
    assert (joined["start"], joined["end"]) == (cue["start"], cue["end"])
    assert joined["speaker"] == "A"


@SETTINGS
@given(data=st.data(), units=st.lists(LATIN_WORD, min_size=2, max_size=12))
def test_split_then_join_conserves_spaced_words(data, units):
    cut = data.draw(st.integers(min_value=1, max_value=len(units) - 1))
    _check_round_trip(units, cut, " ")


@SETTINGS
@given(data=st.data(), units=st.lists(CJK_UNIT, min_size=2, max_size=12))
def test_split_then_join_conserves_unspaced_cjk_text(data, units):
    cut = data.draw(st.integers(min_value=1, max_value=len(units) - 1))
    _check_round_trip(units, cut, "")


def test_the_property_really_rejects_a_lossy_split(monkeypatch):
    """Control: a split that drops one word must fail the same checks the properties run."""
    real = ops.split_viewer_cue

    def lossy(cue, offset, translation_offset=None):
        left, right = real(cue, offset, translation_offset)
        right["words"] = right["words"][1:]
        return [left, right]

    monkeypatch.setattr(ops, "split_viewer_cue", lossy)
    with pytest.raises(AssertionError):
        _check_round_trip(["alpha", "beta", "gamma"], 1, " ")

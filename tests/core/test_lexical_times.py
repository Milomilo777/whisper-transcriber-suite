from types import SimpleNamespace as NS
import sys

import pytest

from core import alignment


def run(monkeypatch, rows, result):
    monkeypatch.setattr(alignment, "is_available", lambda: True)
    monkeypatch.setitem(sys.modules, "stable_whisper", NS(
        WhisperResult=lambda data: NS(language="en"),
        load_model=lambda _: NS(align=lambda *a, **kw: NS(segments=result))))
    return alignment.refine_word_timestamps_in_place(__file__, rows)


def pair(text, new):
    row = dict(start=0, end=2, text=text, words=[
        dict(word=text, start=0, end=1, probability=.8, speaker="A")])
    return row, NS(text=new, words=[NS(word=new, start=.2, end=.9)])


@pytest.mark.parametrize("text", ["می‌گوید", "نعم", "好", "ที่", "Việt", "don't", "25"])
def test_punctuation(monkeypatch, text):
    row, refined = pair(text, text + "!")
    assert run(monkeypatch, [row], [refined])
    assert row["words"] == [dict(word=text, start=.2, end=.9, speaker="A")]


@pytest.mark.parametrize("text,new", [
    ("می‌گوید", "میگوید"), ("نَعَم", "نعم"), ("好", "号"), ("ที่", "ที"),
    ("Việt", "Viet"), ("don't", "dont"), ("25", "2۵"), ("€2", "2"), ("!", "?")])
def test_substitution(monkeypatch, text, new):
    row, refined = pair(text, new)
    assert not run(monkeypatch, [row], [refined])


def test_ambiguous(monkeypatch):
    row, refined = pair("yes", "yes!")
    assert not run(monkeypatch, [row, row], [refined, refined])
    refined.words.append(NS(word="!", start=1, end=2))
    assert not run(monkeypatch, [row], [refined])


def test_rollback_and_count(monkeypatch):
    row, refined = pair("yes", "yes!")
    other, bad = pair("no", "no?")
    bad.words[0].end = float("nan")
    assert not run(monkeypatch, [row, other], [refined, bad])
    assert row["words"][0]["probability"] == .8
    assert not run(monkeypatch, [row], [refined, NS(words=[])])
    row["words"].append(dict(word=""))
    assert not run(monkeypatch, [row], [refined])

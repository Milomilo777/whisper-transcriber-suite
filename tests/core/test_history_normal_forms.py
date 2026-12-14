"""History finds a comparison whatever Unicode normal form a macOS path arrives in.

macOS file names reach the app decomposed (NFD) from the file system and composed (NFC) from typed,
pasted or dropped text, and the volumes treat both spellings as one file. History keeps the keys it
stored; on a lookup that finds nothing it tries the same name in the other form and accepts the
match only when exactly one stored name fits. These tests emulate Darwin paths on any OS.
"""
from __future__ import annotations

import os
import posixpath
import sys
from types import SimpleNamespace
import unicodedata

import pytest

from core import history as history_mod, paths
from core.history import HistoryDB


def _emulate_platform(monkeypatch, platform: str) -> None:
    fake_sys = SimpleNamespace(
        platform=platform, executable=sys.executable, float_info=sys.float_info,
    )
    monkeypatch.setattr(paths.os.path, "normcase", posixpath.normcase)
    monkeypatch.setattr(paths, "sys", fake_sys)
    monkeypatch.setattr(history_mod, "sys", fake_sys)


def forms(path: str) -> tuple[str, str]:
    return unicodedata.normalize("NFC", path), unicodedata.normalize("NFD", path)


@pytest.fixture
def darwin(monkeypatch):
    _emulate_platform(monkeypatch, "darwin")


@pytest.fixture
def history(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        yield db


def names(tmp_path, stem: str) -> tuple[str, str, str]:
    """The same path as NFC, NFD and a mix (composed folder, decomposed file name)."""
    folder = str(tmp_path / "Café München")
    name = stem + " résumé.json"
    composed = unicodedata.normalize("NFC", os.path.join(folder, name))
    decomposed = unicodedata.normalize("NFD", os.path.join(folder, name))
    mixed = os.path.join(unicodedata.normalize("NFC", folder), unicodedata.normalize("NFD", name))
    assert len({composed, decomposed, mixed}) == 3
    return composed, decomposed, mixed


@pytest.mark.parametrize("stored, query", [(1, 0), (0, 1)], ids=["nfd-stored-nfc-query", "nfc-stored-nfd-query"])
def test_comparison_is_found_in_the_other_normal_form(darwin, history, tmp_path, stored, query):
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    history.record_transcript_comparison(original[stored], result[stored])
    expected = (os.path.abspath(original[stored]), os.path.abspath(result[stored]), None)
    assert history.transcript_comparison_for(original[query]) == expected
    assert history.transcript_comparison_for(result[query]) == expected


def test_reuse_of_same_file_under_another_normal_form_clears_vote(darwin, history, tmp_path):
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    history.record_transcript_comparison(original[0], result[0])
    history.prefer_transcript(original[0], result[0], result[0])
    row = history.insert_transcription("talk.wav")
    assert history.finish_transcription(row, "finished", [result[1]])
    assert history.transcript_comparison_for(original[0])[2] is None


def test_comparison_is_found_through_a_mixed_spelling(darwin, history, tmp_path):
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    history.record_transcript_comparison(original[0], result[0])
    assert history.transcript_comparison_for(original[2]) == (
        os.path.abspath(original[0]), os.path.abspath(result[0]), None)


def test_an_exact_match_is_used_even_when_another_form_is_stored(darwin, history, tmp_path):
    """Two stored names that normalise equal stay two names: each query gets its own comparison."""
    composed, decomposed, _ = names(tmp_path, "talk")
    other_a, other_b = names(tmp_path, "first")[0], names(tmp_path, "second")[0]
    history.record_transcript_comparison(composed, other_a)
    history.record_transcript_comparison(decomposed, other_b)
    assert history.transcript_comparison_for(composed)[1] == os.path.abspath(other_a)
    assert history.transcript_comparison_for(decomposed)[1] == os.path.abspath(other_b)


def test_two_stored_names_that_normalise_equal_are_never_merged(darwin, history, tmp_path):
    composed, decomposed, mixed = names(tmp_path, "talk")
    other_a, other_b = names(tmp_path, "first")[0], names(tmp_path, "second")[0]
    history.record_transcript_comparison(composed, other_a)
    history.record_transcript_comparison(decomposed, other_b)
    assert history.transcript_comparison_for(mixed) is None


def test_a_different_name_is_not_taken_for_a_normal_form_variant(darwin, history, tmp_path):
    history.record_transcript_comparison(str(tmp_path / "café.json"), str(tmp_path / "other.json"))
    assert history.transcript_comparison_for(str(tmp_path / "cafe.json")) is None
    assert history.transcript_comparison_for(str(tmp_path / "cafés.json")) is None


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_other_platforms_keep_the_two_spellings_apart(monkeypatch, history, tmp_path, platform):
    """NTFS and Linux file systems store the two spellings as two different files."""
    _emulate_platform(monkeypatch, platform)
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    history.record_transcript_comparison(original[1], result[1])
    assert history.transcript_comparison_for(original[0]) is None
    with pytest.raises(LookupError):
        history.prefer_transcript(original[0], result[0], None)


@pytest.mark.parametrize("stored, query", [(1, 0), (0, 1)], ids=["nfd-stored-nfc-query", "nfc-stored-nfd-query"])
def test_preference_is_saved_through_the_other_normal_form(darwin, history, tmp_path, stored, query):
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    history.record_transcript_comparison(original[stored], result[stored])
    history.prefer_transcript(original[query], result[query], result[query])
    # The row keeps its own spelling, and the preference names the stored file so a viewer that
    # compares it with the stored paths marks the right one.
    assert history.transcript_comparison_for(original[stored]) == (
        os.path.abspath(original[stored]), os.path.abspath(result[stored]), os.path.abspath(result[stored]))
    history.prefer_transcript(original[query], result[query], None)
    assert history.transcript_comparison_for(result[stored])[2] is None


def test_only_one_side_of_the_pair_may_arrive_in_the_other_form(darwin, history, tmp_path):
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    history.record_transcript_comparison(original[0], result[0])
    history.prefer_transcript(original[0], result[1], original[0])
    assert history.transcript_comparison_for(original[1])[2] == os.path.abspath(original[0])
    history.prefer_transcript(original[1], result[0], None)
    assert history.transcript_comparison_for(result[1])[2] is None


def test_a_preferred_file_in_the_other_form_belongs_to_the_comparison(darwin, history, tmp_path):
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    history.record_transcript_comparison(original[0], result[0])
    history.prefer_transcript(original[0], result[0], original[1])
    assert history.transcript_comparison_for(original[0])[2] == os.path.abspath(original[0])


def test_a_foreign_preference_is_still_refused(darwin, history, tmp_path):
    original, result, stranger = names(tmp_path, "talk"), names(tmp_path, "talk (1)"), names(tmp_path, "other")
    history.record_transcript_comparison(original[1], result[1])
    for candidate in (stranger[0], stranger[1]):
        with pytest.raises(ValueError):
            history.prefer_transcript(original[0], result[0], candidate)
        with pytest.raises(ValueError):
            history.prefer_transcript(original[1], result[1], candidate)
    assert history.transcript_comparison_for(original[1])[2] is None


def test_a_preference_never_lands_on_one_of_two_names_that_normalise_equal(darwin, history, tmp_path):
    composed, decomposed, mixed = names(tmp_path, "talk")
    other = names(tmp_path, "second")[0]
    history.record_transcript_comparison(composed, other)
    history.record_transcript_comparison(decomposed, other)
    with pytest.raises(LookupError):
        history.prefer_transcript(mixed, other, other)
    assert history.transcript_comparison_for(composed)[2] is None
    assert history.transcript_comparison_for(decomposed)[2] is None


def test_a_missing_comparison_is_still_reported(darwin, history, tmp_path):
    original, result = names(tmp_path, "talk"), names(tmp_path, "talk (1)")
    with pytest.raises(LookupError):
        history.prefer_transcript(original[0], result[0], None)


def test_unique_other_form_key_picks_only_an_unambiguous_spelling(monkeypatch):
    monkeypatch.setattr(paths, "sys", SimpleNamespace(platform="darwin", executable=sys.executable))
    composed = unicodedata.normalize("NFC", "/m/\u00e9\u00fc.json")
    decomposed = unicodedata.normalize("NFD", composed)
    mixed = "\u00e9" + "u\u0308"
    mixed = "/m/" + mixed + ".json"
    assert len({composed, decomposed, mixed}) == 3
    assert paths.unique_other_form_key(composed, [decomposed, "/m/other.json"]) == decomposed
    assert paths.unique_other_form_key(composed, [composed, "/m/other.json"]) is None  # the same spelling is no "other"
    assert paths.unique_other_form_key(composed, ["/m/other.json"]) is None
    assert paths.unique_other_form_key(composed, [decomposed, mixed]) is None  # two candidates: ambiguous
    assert paths.unique_other_form_key(composed, [decomposed, decomposed]) == decomposed  # one stored name, listed twice
    monkeypatch.setattr(paths, "sys", SimpleNamespace(platform="linux", executable=sys.executable))
    assert paths.unique_other_form_key(composed, [decomposed]) is None

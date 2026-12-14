"""Comparison history must not identify two different on-disk transcripts as one."""
from __future__ import annotations

import os
import sys

import pytest

from core import paths
from core.history import HistoryDB


@pytest.mark.parametrize("alias", [True, False])
def test_live_viewer_reuses_case_variant_only_for_the_same_file(tmp_path, monkeypatch, alias):
    from unittest.mock import Mock
    from app.dialogs import transcript_viewer as tv

    # Model both Mac volume policies even on machines that cannot store
    # two different files with these spellings.
    first, second = (str(tmp_path / name) for name in ("Talk.json", "talk.json"))
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    monkeypatch.setattr(tv.os.path, "realpath", lambda path, **kwargs: os.fspath(path))
    monkeypatch.setattr(paths, "same_existing_file", lambda a, b: alias)
    monkeypatch.setattr(tv.os.path, "isfile", lambda path: True)
    window = Mock(json_path=first, segments=[{"text": "First edit"}])
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {tv._viewer_key(first): window})
    monkeypatch.setattr(tv.share_page, "load_transcript", lambda path: [{"text": "Second"}])
    other = Mock()
    monkeypatch.setattr(tv, "TranscriptViewer", lambda *a, **kw: other)
    assert tv._segments_for_comparison(second) == (window.segments if alias else [{"text": "Second"}])
    assert tv.open_viewer(None, second) is (window if alias else other)


def test_viewer_registration_keeps_case_when_attributes_are_unavailable(monkeypatch):
    from app.dialogs import transcript_viewer as tv

    monkeypatch.setattr(paths.sys, "platform", "darwin")
    monkeypatch.setattr(tv.os.path, "realpath", lambda path, **kwargs: path)
    monkeypatch.setattr(tv.os.path, "isfile", lambda path: False)
    monkeypatch.setattr(paths, "same_existing_file", lambda a, b: False)
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {tv._viewer_path("Talk.json"): object()})
    assert tv._viewer_key("talk.json") not in tv._OPEN_VIEWERS


@pytest.fixture
def separate_files(tmp_path, monkeypatch, request):
    if request.param == "mac-volume":
        # Use a volume which can actually represent both names, then select
        # Darwin's lookup policy as for an external drive mounted on a Mac.
        names = ("caf\u00e9.json", "cafe\u0301.json")
    else:
        if sys.platform != "win32":
            pytest.skip("Requires Windows filename handling")
        names = ("Stra\u00dfe.json", "Stra\u1e9ee.json")
    original, unrelated = (tmp_path / name for name in names)
    original.write_text("[]", encoding="utf-8")
    if unrelated.exists():
        pytest.skip("This volume treats the two spellings as aliases")
    unrelated.write_text('[{"text":"different"}]', encoding="utf-8")
    assert not os.path.samefile(original, unrelated)
    result = tmp_path / "rerun.json"
    result.write_text("[]", encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as history:
        if request.param == "mac-volume":
            monkeypatch.setattr(paths.sys, "platform", "darwin")
        history.record_transcript_comparison(str(original), str(result))
        yield history, str(original), str(unrelated), str(result)


@pytest.mark.parametrize("separate_files", ["mac-volume", "windows"], indirect=True)
def test_uncompared_file_does_not_open_another_files_comparison(separate_files):
    history, original, unrelated, result = separate_files
    assert history.transcript_comparison_for(original) == (original, result, None)
    assert history.transcript_comparison_for(unrelated) is None


def test_case_sensitive_mac_pair_keeps_both_preferences(tmp_path, monkeypatch):
    upper, lower, result = (tmp_path / name for name in ("A.json", "a.json", "result.json"))
    upper.touch()
    if lower.exists():
        pytest.skip("Case-insensitive volume")
    lower.touch()
    result.touch()
    a, b, shared = map(str, (upper, lower, result))
    with HistoryDB(tmp_path / "history.db") as db:
        monkeypatch.setattr(paths.sys, "platform", "darwin")
        db.record_transcript_comparison(a, shared)
        db.prefer_transcript(a, shared, a)
        db.record_transcript_comparison(b, shared)
        db.prefer_transcript(b, shared, shared)
        assert db.transcript_comparison_for(a) == (a, shared, a)
        assert db.transcript_comparison_for(b) == (b, shared, shared)
        moved = str(tmp_path / "moved.json")
        db.relocate_transcription_outputs({b: moved})
        assert db.transcript_comparison_for(a) == (a, shared, a)
        assert db.transcript_comparison_for(moved) == (moved, shared, shared)


@pytest.mark.parametrize("separate_files", ["mac-volume", "windows"], indirect=True)
def test_another_file_cannot_change_the_saved_preference(separate_files):
    history, original, unrelated, result = separate_files
    history.prefer_transcript(original, result, result)
    with pytest.raises(LookupError):
        history.prefer_transcript(unrelated, result, None)
    with pytest.raises(ValueError):
        history.prefer_transcript(original, result, unrelated)
    assert history.transcript_comparison_for(original) == (original, result, result)


@pytest.mark.parametrize("separate_files", ["windows"], indirect=True)
def test_windows_viewers_and_relocated_comparisons_stay_separate(separate_files, tmp_path):
    from app.dialogs.transcript_viewer import _viewer_key

    history, first, second, result = separate_files
    assert _viewer_key(first) != _viewer_key(second)
    history.record_transcript_comparison(second, result)
    history.prefer_transcript(second, result, second)
    with pytest.raises(ValueError):
        history.prefer_transcript(first, result, second)
    moved = str(tmp_path / "moved.json")
    history.relocate_transcription_outputs({second: moved})
    assert history.transcript_comparison_for(first) == (first, result, None)
    assert history.transcript_comparison_for(moved) == (moved, result, moved)


@pytest.mark.parametrize("separate_files", ["windows"], indirect=True)
def test_legacy_windows_key_follows_its_stored_path_and_preference(separate_files):
    history, lower, upper, result = separate_files
    # Simulate a comparison written by an older app for the capital sharp S.
    with history._txn() as conn:
        conn.execute("UPDATE transcript_comparisons SET original_key=?, result_key=?, "
                     "original_path=?, preferred_path=?",
                     (paths.path_key(upper).lower(), paths.path_key(result).lower(), upper, upper))
    with HistoryDB(history.path) as reopened:
        assert reopened.transcript_comparison_for(lower) is None
        assert reopened.transcript_comparison_for(upper) == (upper, result, upper)
        reopened.record_transcript_comparison(lower, result)
        assert reopened.transcript_comparison_for(lower) == (lower, result, None)
        assert reopened.transcript_comparison_for(upper) == (upper, result, upper)
        reopened.prefer_transcript(upper, result, result)
        moved = upper + ".moved"
        reopened.relocate_transcription_outputs({lower: moved})
        assert reopened.transcript_comparison_for(upper) == (upper, result, result)
        assert reopened.transcript_comparison_for(moved) == (moved, result, None)


@pytest.mark.parametrize("separate_files", ["windows"], indirect=True)
def test_legacy_and_new_keys_for_same_pair_do_not_block_history(separate_files):
    history, lower, upper, result = separate_files
    history.record_transcript_comparison(upper, result)
    with history._txn() as conn:
        conn.execute(
            "INSERT INTO transcript_comparisons (original_key, result_key, original_path, result_path) "
            "VALUES (?, ?, ?, ?)",
            (paths.path_key(upper).lower(), paths.path_key(result).lower(), upper, result),
        )
    with HistoryDB(history.path) as reopened:
        assert reopened.transcript_comparison_for(lower) == (lower, result, None)
        assert reopened.transcript_comparison_for(upper) == (upper, result, None)
        reopened.relocate_transcription_outputs({upper: upper + ".moved"})
        assert reopened.transcript_comparison_for(upper) is None
        assert reopened.transcript_comparison_for(upper + ".moved") == (upper + ".moved", result, None)

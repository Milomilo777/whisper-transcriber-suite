"""Timing and word-record defects found while auditing core/segment_ops.py.

Covers the viewer cue split (split_viewer_cue), the pure split_at clamp, and
merge_with_next on hand-edited word records.
"""
from __future__ import annotations

from core.segment_ops import linear_sync, merge_with_next, shift, split_at, split_viewer_cue


def test_split_viewer_cue_rejects_word_clocks_that_overlap_the_boundary():
    # Word records that overlap across the split boundary must not move the
    # right cue start before the left cue end. The split falls back to the
    # character-ratio boundary, which is always strictly inside the cue.
    cue = {
        "start": 0.0, "end": 5.0, "text": "hello world",
        "words": [
            {"start": 0.0, "end": 2.0, "word": "hello"},
            {"start": 1.0, "end": 3.0, "word": "world"},
        ],
    }
    left, right = split_viewer_cue(cue, 5)
    assert left["start"] < left["end"] <= right["start"] < right["end"]
    assert (left["start"], right["end"]) == (0.0, 5.0)
    assert (left["text"], right["text"]) == ("hello", "world")
    assert [w["word"] for w in left["words"]] == ["hello"]
    assert [w["word"] for w in right["words"]] == ["world"]


def test_split_viewer_cue_still_prefers_word_clocks_when_ordered():
    # Monotonic word records keep their word-clock boundary.
    cue = {
        "start": 1.0, "end": 10.0, "text": "hello world",
        "words": [
            {"start": 2.0, "end": 3.0, "word": "hello"},
            {"start": 6.0, "end": 9.0, "word": "world"},
        ],
    }
    left, right = split_viewer_cue(cue, 5)
    assert (left["end"], right["start"]) == (3.0, 6.0)


def test_split_at_keeps_tiny_cue_times_forward():
    # A duration below the 1e-9 clamp slack must not let the second clamp
    # push the split point before the segment start: that made the left cue
    # end before it started.
    seg = [{"start": 10.0, "end": 10.0 + 1e-15, "text": "ab cd"}]
    left, right = split_at(seg, 0, 3)
    assert left["start"] <= left["end"] <= right["start"] <= right["end"]
    assert (left["text"], right["text"]) == ("ab", "cd")


def test_split_at_clamp_still_splits_normal_cues_interior():
    seg = [{"start": 0.0, "end": 10.0, "text": "ab cd"}]
    left, right = split_at(seg, 0, 3)
    assert left["start"] < left["end"] <= right["start"] < right["end"]


def test_merge_with_next_treats_null_words_as_missing():
    # "words": null in a hand-edited transcript must merge like an absent
    # list instead of raising TypeError.
    segs = [
        {"start": 0.0, "end": 1.0, "text": "hello", "words": None},
        {"start": 1.0, "end": 2.0, "text": "world"},
    ]
    merged = merge_with_next(segs, 0)
    assert merged[0]["text"] == "hello world"
    assert merged[0]["words"] == []

    flipped = [
        {"start": 0.0, "end": 1.0, "text": "hello"},
        {"start": 1.0, "end": 2.0, "text": "world", "words": None},
    ]
    assert merge_with_next(flipped, 0)[0]["words"] == []


def test_merge_with_next_keeps_real_word_lists():
    segs = [
        {"start": 0.0, "end": 4.0, "text": "hello",
         "words": [{"start": 0.0, "end": 2.0, "word": "hello"}]},
        {"start": 4.0, "end": 8.0, "text": "world",
         "words": [{"start": 5.0, "end": 7.0, "word": "world"}]},
    ]
    merged = merge_with_next(segs, 0)
    assert [w["word"] for w in merged[0]["words"]] == ["hello", "world"]


def test_shift_and_linear_sync_treat_null_words_as_missing():
    # "words": null must behave like an absent list in every op, matching
    # split_at and merge_with_next, instead of raising TypeError.
    segs = [{"start": 1.0, "end": 2.0, "text": "a", "words": None}]
    shifted = shift(segs, 1.0)
    assert (shifted[0]["start"], shifted[0]["end"]) == (2.0, 3.0)
    assert shifted[0]["words"] is None

    synced = linear_sync(segs, (1.0, 2.0), (2.0, 4.0))
    assert (synced[0]["start"], synced[0]["end"]) == (2.0, 4.0)
    assert synced[0]["words"] is None

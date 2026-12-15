"""Different vowel signs are different speech, even on very short cues."""
from __future__ import annotations

from types import SimpleNamespace

from core import loop_guard
from core.task import TranscriptionTask
from core.transcriber import _run_post_pipeline
from core.writers import srt


def test_short_hindi_words_survive_final_cleanup_and_export(monkeypatch):
    from core import transcriber

    monkeypatch.setattr(transcriber, "config", {
        "auto_chapters_enabled": False, "hallucination_detect_enabled": False,
        "loop_guard_repeats": 0,
    })
    # Short and long i are written with different combining vowel signs.
    cues = [
        {"start": 0.0, "end": 0.24, "text": "दिन"},
        {"start": 0.24, "end": 0.50, "text": "दीन"},
    ]
    expected = srt.write(cues)
    _run_post_pipeline(TranscriptionTask("lesson.wav"), cues, "hi", None)
    assert srt.write(cues) == expected


def test_syllable_drill_is_not_a_streaming_decoder_loop():
    syllables = "का कि की कु कू के कै को कौ".split()
    segments = [SimpleNamespace(start=i, end=i + 1, text=text)
                for i, text in enumerate(syllables)]
    kept = loop_guard.guard_repeats(segments, limit=loop_guard.DEFAULT_REPEATS)
    assert [seg.text for seg in kept] == syllables


def test_neighbour_requires_whole_words_with_the_same_marks():
    anchor = {"start": 0, "end": 1, "text": "एक दिन!"}
    for word in ("दीन", "द", "एकदिन"):
        cues = [anchor, {"start": 1, "end": 1.2, "text": word}]
        assert loop_guard.collapse_micro_cues(cues) == cues
    duplicate = {"start": 1, "end": 1.2, "text": "दिन"}
    assert loop_guard.collapse_micro_cues([anchor, duplicate]) == [anchor]


def test_repeat_key_retains_attached_marks_only():
    assert loop_guard.repeat_key("بَ") != loop_guard.repeat_key("بِ")
    assert loop_guard.repeat_key("क्\u200dष") != loop_guard.repeat_key("कष")
    assert loop_guard.repeat_key("É") == loop_guard.repeat_key("e\u0301")
    assert loop_guard.repeat_key("! \u0301") == ""


def test_numeric_corrections_and_vowel_changes_both_survive():
    phrases = ["दिन -१.२", "दीन -१.२", "दीन १.२", "दीन १२"]
    assert len({loop_guard.repeat_key(text) for text in phrases}) == len(phrases)
    cues = [{"start": i / 5, "end": (i + 1) / 5, "text": text} for i, text in enumerate(phrases)]
    assert loop_guard.collapse_micro_cues(cues) == cues


def test_streaming_repeats_do_not_join_different_words_or_numbers():
    for pair in (("now here", "nowhere"), ("1 23", "12 3"), ("एक दिन", "एकदिन")):
        phrases = list(pair) * loop_guard.HARD_REPEATS
        segments = [SimpleNamespace(start=i, end=i + 1, text=text) for i, text in enumerate(phrases)]
        stats = loop_guard.LoopGuardStats()
        kept = list(loop_guard.guard_repeats(segments, limit=3, stats=stats))
        assert kept == segments and stats.dropped == stats.restarts == 0


def test_rescue_keeps_different_number_groups_but_rejects_real_loops():
    from core import collapse_rescue

    groups = [{"text": value} for value in ("1 23 45", "12 3 45", "123 4 5")]
    assert collapse_rescue.accept([], groups)[0]
    repeats = [{"text": value} for value in ("Now here!", "now   here", "NOW HERE.")]
    assert collapse_rescue.is_loop(repeats)

"""Regression cases for text identity and counts during transcript cleanup."""

import json
import unicodedata
from types import SimpleNamespace

import pytest

from core import collapse_rescue, loop_guard, subtitle_qc, text_metrics, transcriber
from core.task import TranscriptionTask
from core.writers import json_writer


@pytest.mark.parametrize(("language", "question", "correction"), [
    ("ar", "السعر ٣٫٥؟", "٥."),
    ("fa", "قیمت ۳٫۵ بود؟", "۵."),
    ("en", "The reading was −5.", "5."),
    ("en", "Was it 1\u202f500?", "500."),
    ("en", "Was it 1\u00a0500?", "500."),
    ("en", "Was it −\u200e5?", "5."),
], ids=["arabic-decimal", "persian-decimal", "minus-sign", "narrow-group", "nbsp-group", "bidi-sign"])
def test_numeric_correction_survives_cleanup(monkeypatch, language, question, correction):
    for key, value in (("diarization_enabled", False), ("alignment", "none"),
                       ("auto_chapters_enabled", False), ("loop_guard_repeats", 0)):
        monkeypatch.setitem(transcriber.config, key, value)
    decoded = [SimpleNamespace(start=0, end=2, text=question),
               SimpleNamespace(start=2.4, end=2.68, text=correction)]
    segments = [transcriber._segment_to_dict(s, want_words=False) for s in decoded]
    transcriber._run_post_pipeline(TranscriptionTask("talk.wav"), segments, language, None)
    saved = json.loads(json_writer.write(segments))
    assert [s["text"] for s in saved] == [question, correction]


@pytest.mark.parametrize("left,right", [
    ("3.5", "35"), ("3,5", "35"), ("٣٫٥", "٣٥"), ("+5", "5"), ("-5", "5"), ("−.5", ".5"),
])
def test_repeat_checks_keep_numeric_punctuation(left, right):
    segments = [{"start": 0, "end": .2, "text": left},
                {"start": .2, "end": .4, "text": right}]
    assert loop_guard.repeat_key(left) != loop_guard.repeat_key(right)
    assert loop_guard.collapse_micro_cues(segments) == segments
    assert all(issue.code != "repeated" for issue in subtitle_qc.check_segments(segments))


def test_numeric_echo_still_collapses():
    segments = [{"start": 0, "end": 2, "text": "Was it -3.5?"},
                {"start": 2, "end": 2.2, "text": "-3.5."}]
    assert loop_guard.collapse_micro_cues(segments) == segments[:1]


def test_grouped_numeric_echo_still_collapses():
    segments = [{"start": 0, "end": 2, "text": "Was it 1\u202f500?"},
                {"start": 2, "end": 2.2, "text": "1\u00a0500."}]
    assert loop_guard.collapse_micro_cues(segments) == segments[:1]
    assert loop_guard.repeat_tokens("1\u202f500") != loop_guard.repeat_tokens("1 500")


def test_fullwidth_minus_is_not_punctuation_in_a_number():
    segments = [{"start": 0, "end": 1, "text": "－５"},
                {"start": 2, "end": 3, "text": "５"}]
    assert all(issue.code != "repeated" for issue in subtitle_qc.check_segments(segments))


def test_rescue_counts_kana_once():
    original = [{"text": "行こう。", "start": 0, "end": 22}]

    def retry(form):
        text = unicodedata.normalize(form, "がんばる。")
        return collapse_rescue.rescue(
            original, 22, speech_in=lambda start, end: [(1, 11)],
            transcribe_piece=lambda start, end: [{"text": text, "start": start, "end": end}],
        )

    # Four kana fall short of both the five-unit minimum and twice the old count.
    baseline, report = retry("NFC")
    assert baseline == original and report.found == 1 and not report.rescued
    repeated, report = retry("NFD")
    assert repeated == original, report


def test_isolated_kana_marks_do_not_shift_the_script_rate():
    marks = "\u3099\u309a"
    assert text_metrics.count_words(marks) == text_metrics.count_cjk(marks) == 0
    for form in ("NFC", "NFD"):
        text = unicodedata.normalize(form, "がぱ") + " two words " + marks
        assert text_metrics.count_words(text) == 4
        assert text_metrics.count_cjk(text) == 2

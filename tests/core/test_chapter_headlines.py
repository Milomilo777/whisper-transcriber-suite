"""Generated chapter titles at the JSON sidecar boundary."""

import json
from unittest.mock import Mock

import pytest

from core import chapters


@pytest.mark.parametrize(("answer", "expected"), [
    ("  « “「『Résumé』」” » ", "Résumé"),
    ("《‘Cafe\u0301’》", "Cafe\u0301"),
    ("«“「『《五》』」”»", "《五》"),
    ('"A" versus "B"', '"A" versus "B"'),
    ('""Nested""', "Nested"),
    ('" "Title" "', "Title"),
    ("\u2028Title\u2029", "Title"),
    ('"""""Five"""""', '"Five"'),
    ("'A' versus 'B'", "'A' versus 'B'"),
    ("'甲'与'乙'", "'甲'与'乙'"),
    ("‘Cafe\u0301’s menu’", "Cafe\u0301’s menu"),
    ("“甲”与“乙”", "“甲”与“乙”"),
    ("'Tis", "'Tis"), ("Workin'", "Workin'"),
    ("’Tis", "’Tis"), ("Workin’", "Workin’"),
    ("'O'Brien'", "O'Brien"),
    ("‘O’Brien’", "O’Brien"),
    ("«می\u200cروم»", "می\u200cروم"),
    ('"حديث اليوم"', "حديث اليوم"),
    ("A “quoted” name", "A “quoted” name"),
    ("« " + "𠀀" * 120 + " »", "𠀀" * 120),
])
def test_heading_quotes(answer, expected):
    runner = Mock()
    runner.ask.return_value = answer
    rows = [dict(text="Original words", start=1, end=9)]
    result = chapters.build_chapters(rows, runner=runner)
    assert json.loads(json.dumps(result)) == [
        dict(index=0, title=expected, start=1, end=9, segment_start=0, segment_end=0)
    ]
    runner.ask.assert_called_once()


@pytest.mark.parametrize("answer", [
    "", "  ", "« »", "... !", "،؟", "字" * 121, "A\0B", "الف\tب", "«\nA\t»",
    "一\n二", "A\rB", "a\x1fb", "甲\x85乙", "a\u2028b", "มี\u2029ดี", "\x1cTitle",
])
def test_heading_fallback(answer):
    rows = [dict(text="Original words.", start=1, end=9)]
    runner = Mock()
    runner.ask.return_value = answer
    assert chapters.build_chapters(rows, runner=runner) == chapters.build_chapters(rows)
    runner.ask.assert_called_once()


def test_heading_cancel_and_restart():
    rows = [dict(text="Original words.", start=1, end=9)]
    runner = Mock()
    runner.ask.return_value = "«Next»"
    assert chapters.build_chapters(rows, runner=runner, cancelled=lambda: runner.ask.called) == []
    assert chapters.build_chapters(rows, runner=runner)[0]["title"] == "Next"
    assert runner.ask.call_count == 2

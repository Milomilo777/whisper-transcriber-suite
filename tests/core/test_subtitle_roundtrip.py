"""Exercise the export boundary with frozen speech and deliberately difficult edits."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from core import convert, subtitle_qc as qc
from core.subtitle_split import split_long_cues, subtitle_cues
from core.writers import WRITERS

FIXTURE = Path(__file__).parents[1] / "fixtures" / "subtitle_roundtrip.json"
EN = qc.QcLimits(20, 42, 2, .833, 7, .083)
ZH = qc.QcLimits(9, 16, 2, .833, 7, .083)


def _check(rows, cues, parsed, limits, max_fast):
    assert len(parsed) == len(cues)
    previous = 0
    for cue, actual in zip(cues, parsed):
        assert previous <= actual["start"] < actual["end"]
        previous = actual["end"]
        for key in ("start", "end"):
            assert actual[key] == pytest.approx(cue[key], abs=.001)
        assert actual["text"] == cue["text"].strip(" ")

    # Only a line or cue boundary may consume one original ASCII space.
    index = 0
    for row in rows:
        remaining = row["text"]
        assert index < len(parsed)
        assert parsed[index]["start"] == pytest.approx(row["start"], abs=.001)
        while index < len(parsed) and parsed[index]["start"] < row["end"]:
            for line in parsed[index]["text"].split("\n"):
                assert line and remaining.startswith(line), (line, remaining)
                remaining = remaining[len(line):].removeprefix(" ")
            index += 1
        assert not remaining
        assert parsed[index - 1]["end"] == pytest.approx(row["end"], abs=.001)
    assert index == len(parsed)

    issues = qc.check_segments(parsed, limits)
    fast = [(parsed[i.index]["start"], parsed[i.index]["end"], i.value)
            for i in issues if i.code == "reading_speed"]
    if max_fast is not None:
        peak = max((v for _, _, v in fast), default=0)
        assert len(fast) <= max_fast, f"peak {peak:.2f} chars/s, fast (start, end, speed): {fast}"


def _export(tmp_path, rows, lang="en", max_fast=None, mutate=lambda s: s):
    limits = ZH if lang == "zh" else EN
    assert qc.limits_for_language(lang) == limits
    source = deepcopy(rows)
    pieces = split_long_cues(rows, lang).segments
    assert "".join(p["text"] for p in pieces) == "".join(r["text"] for r in source)
    cues = subtitle_cues(pieces, lang)
    path = tmp_path / "زیرنویس 你好.srt"
    srt = mutate(WRITERS["srt"](cues, ""))
    path.write_text(srt, encoding="utf-8")
    original_order = convert.parse_to_segments(str(path))
    parsed = convert.parse_to_segments(str(path), keep_lines=True)
    assert [r["start"] for r in original_order] == [r["start"] for r in parsed]
    # Parsing collapses repeated spaces. Check the on-disk payloads too.
    blocks = path.read_text(encoding="utf-8").rstrip("\n").split("\n\n")
    assert [b.split("\n", 2)[2] for b in blocks] == [r["text"] for r in parsed]
    _check(source, cues, parsed, limits, max_fast)
    return parsed


def test_recording(tmp_path):
    clip = json.loads(FIXTURE.read_text(encoding="utf-8"))
    rows = clip["rows"]
    result = _export(tmp_path, rows, max_fast=clip["max_fast"])
    assert len(result) > len(rows)
    assert _export(tmp_path, deepcopy(rows), max_fast=clip["max_fast"]) == result


def _exchange(middle, empty=False):
    rows = [
        dict(start=3599.125, end=3600.125, text="Ready?"),
        dict(start=3600.125, end=3601.125, text=middle),
        dict(start=3601.125, end=3602.125, text="Go!"),
    ]
    for row in rows[::2]:
        row["words"] = [dict(word=row["text"], start=row["start"], end=row["end"])]
    if empty:
        rows[1]["words"] = []
    return rows


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("middle", [
    "Keep these two words separate.",
    "你好，世界！ می‌روم ที่นี่ two words",
    "你好，世界！再见。一路平安！" * 16,
    "می‌روم و برمی‌گردم. " * 8,
    "ที่นี่ มีน้ำ. " * 12,
])
def test_missing_middle_clocks(tmp_path, middle, empty):
    lang = "zh" if middle.startswith("你好") else "en"
    result = _export(tmp_path, _exchange(middle.rstrip(), empty), lang)
    if len(middle) > 100:
        assert len(result) > 3


@pytest.mark.parametrize("lang,words,separator", [
    ("en", "The quick brown fox jumps over the lazy dog".split() * 4, " "),
    ("zh", ["春天", "到了，", "花儿", "开了。"] * 8, ""),
])
def test_word_onsets(tmp_path, lang, words, separator):
    clocks = [dict(word=w, start=i * .5, end=i * .5 + .375) for i, w in enumerate(words)]
    row = dict(start=0, end=clocks[-1]["end"], text=separator.join(words), words=clocks)
    result = _export(tmp_path, [row], lang)
    assert len(result) > 1
    offset = 0
    for cue in result:
        assert cue["start"] == clocks[offset]["start"]
        size = len(cue["text"].replace(" ", "").replace("\n", ""))
        while size > 0:
            size -= len(words[offset])
            offset += 1
        assert size == 0
        assert cue["end"] == clocks[offset - 1]["end"]


@pytest.mark.parametrize("old,new", [
    ("می‌روم", "میروم"), ("two words", "twowords"), ("你好", "你 好"),
    ("two words", "two  words"), ("two words", "words two"), ("Go!", "Go! Go!"),
    ("01:00:01,125", "01:00:01,129"),
    ("01:00:01,125", "01:00:01,126"),  # Within tolerance, but overlaps.
])
def test_corrupt_export(tmp_path, old, new):
    rows = _exchange("你好， می‌روم two words")
    with pytest.raises(AssertionError):
        _export(tmp_path, rows, mutate=lambda s: s.replace(old, new, 1))


def test_dropped_middle(tmp_path):
    rows = _exchange("Wait!")
    with pytest.raises(AssertionError):
        _export(tmp_path, rows, mutate=lambda s: "\n\n".join(s.split("\n\n")[::2]))


def test_speed_budget(tmp_path):
    rows = _exchange("One more moment, please.")
    _export(tmp_path, rows, max_fast=1)
    with pytest.raises(AssertionError, match="fast"):
        _export(tmp_path, rows, max_fast=0)


def test_reordered_file(tmp_path):
    def reverse(s):
        return "\n\n".join(reversed(s.strip().split("\n\n")))

    with pytest.raises(AssertionError):
        _export(tmp_path, _exchange("Wait!"), mutate=reverse)

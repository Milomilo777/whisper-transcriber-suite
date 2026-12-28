import re

import pytest

from core import subtitle_qc as qc, subtitle_split as split


def timed(text, duration=8):
    return dict(text=text, start=0, end=duration, words=[
        dict(word=m[0], start=duration*m.start()/len(text), end=duration*m.end()/len(text))
        for m in re.finditer(r"\S+", text)])


@pytest.mark.parametrize("name", ["Smith", "Álvarez", "A\u0301vila"])
@pytest.mark.parametrize("title", ["Mr.", "Mrs.", "Ms.", "Prof.", "Dr."])
def test_title_break(title, name):
    left = "Please welcome our guest"
    right = f"{title} {name} from the hospital"
    text = left + " " + right
    row = timed(text)
    for cue in [row, dict(row, words=[])]:
        parts = split.split_long_cues([cue], "en-US").segments
        assert [p["text"] for p in parts] == [left + " ", right]
    short = timed(text, 5)
    assert split.subtitle_cues([short], "en")[0]["text"] == left + "\n" + right
    assert split.split_long_cues([short], "en").wrapped()[0]["text"] == left + "\n" + right
    assert any(i.suggestion == (left, right) for i in qc.check_segments([short], language="en"))


@pytest.mark.parametrize("phrase", ["St. Paul", "Dr. J.", 'Dr. "Jones"', "Dr. smith",
                                    "2. September", "xDr. Name", "Dr. A1", "دکتر می‌گوید",
                                    "د. أحمد", "博士 王明", "ดร. สมชาย", "TS. Nguyễn"])
def test_controls(phrase):
    text = f"Please welcome our guest {phrase} from the hospital"
    assert not qc._title_breaks(text, {}, "en")
    assert qc.suggest_line_break(text, 42, language="en") == qc.suggest_line_break(text, 42)


def test_fallback():
    assert qc.suggest_line_break("Dr. Smith", 6, language="en") == ["Dr.", "Smith"]
    assert qc.suggest_line_break("Dr.\nSmith", 6, language="en") is None
    text = "Please welcome our guest Dr. Smith from the hospital"
    for language in [None, "fa", "de", "auto"]:
        assert split.split_long_cues([dict(timed(text), language=language)], language).segments[0]["text"].endswith("Dr. ")
    row = timed(text)
    row["language"] = "de"
    assert split.split_long_cues([row], "en").segments[0]["text"].endswith("Dr. ")

@pytest.mark.parametrize("gap,speaker,protected", [(1.249, "A", True), (1.25, "A", False), (0, "B", False)])
def test_hard_boundary(gap, speaker, protected):
    text = "Please welcome our guest Dr. Smith from the hospital now"
    row = timed(text, 7.1)
    row["words"][4]["end"] = row["words"][5]["start"]
    for index, word in enumerate(row["words"]):
        word["speaker"] = "A" if index < 5 else speaker
        if index >= 5:
            word["start"] += gap
            word["end"] += gap
    row["end"] += gap
    row["language"] = "en"
    for parts in [split.split_long_cues([row]).segments, split.subtitle_cues([row], None)]:
        assert parts[1]["text"].startswith("Dr.") == protected
    assert any(i.suggestion and i.suggestion[1].startswith("Dr.") == protected for i in qc.check_segments([row]))


def test_short_timed_lead_cannot_take_title_cut():
    row = timed("Please welcome our guest Dr. Smith from the hospital")
    for i, word in enumerate(row["words"][:4]):
        word.update(start=i*.2, end=(i+1)*.2)
    row["words"][4]["start"] = .8
    for parts in [split.split_long_cues([row], "en").segments, split.subtitle_cues([row], "en")]:
        assert all(len(p["text"].strip()) <= 20 * (p["end"] - p["start"]) for p in parts)
        assert not parts[0]["text"].rstrip().endswith("Dr.")


def test_alternate_wrap():
    assert qc.suggest_line_break("Meet Dr. Wu today", 11, language="en") == ["Meet Dr. Wu", "today"]


def test_no_overlong_replacement():
    row = timed("Hello Dr. Smith")
    row["end"] = 8.9
    for w, (a, b) in zip(row["words"], [(0, 1), (1, 1.8), (1.9, 8.9)]):
        w.update(start=a, end=b)
    assert all(p["end"] - p["start"] <= 7 for p in split.subtitle_cues([row], "en"))


def test_wrap_keeps_timed_token():
    row = timed("Please welcome our guest Dr. Smith from the hospital now", 5)
    words = row["words"]
    words[3:5] = [dict(word="guest Dr.", start=words[3]["start"], end=words[4]["end"])]
    assert "guest Dr." in split.split_long_cues([row], "en").wrapped()[0]["text"]


@pytest.mark.parametrize("aligned", [True, False])
def test_label_must_fit_both_pieces(aligned):
    text = "a"*21 + " Dr. Smith " + "b"*(19 if aligned else 15) + " " + "c"*(28 if aligned else 32)
    row = dict(text=text, speaker="S"*15, start=0, end=8 if aligned else 6.6)
    if aligned:
        clocks = [0, 3, 3.25, 3.5, 3.8, 8]
        row["words"] = [dict(word=w, start=a, end=b) for w, a, b in zip(text.split(), clocks, clocks[1:])]
        parts = split.subtitle_cues([row], "en")
    else:
        parts = split.split_long_cues([row], "en").wrapped()
    for p in parts:
        lines = p["text"].strip().splitlines()
        assert len(lines[0]) + 17 <= 42
        assert 17 + sum(map(len, lines)) <= 20 * (p["end"] - p["start"])


def test_uppercase_number_and_joiner():
    assert not qc._title_breaks("Dr. \u2162a", {}, "en")
    text = "Hello\u200d Dr. Wu today"
    assert qc.suggest_line_break(text, 13, language="en") == ["Hello\u200d Dr. Wu", "today"]

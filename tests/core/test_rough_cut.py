import pytest

from core.rough_cut import Script, merge


def cue(*tokens, start=0, **data):
    return dict(start=start, end=start + len(tokens), text=" ".join(tokens),
                words=[dict(word=w, start=start+i, end=start+i+1) for i, w in enumerate(tokens)], **data)


@pytest.mark.parametrize("yes,no", [("Um,", "umbrella"), ("Äh!", "ähnlich"), ("اِم،", "می‌روم"),
                                    ("أُم", "أُمّي"), ("嗯", "嗯哼"), ("เอ่อ", "เธอ"), ("ừ", "từ")])
def test_exact(yes, no):
    s = Script([cue(yes, no)], 2)
    assert s.fillers(yes.strip(",!،").lower()) == {0}
    assert s.transcript({0}, [(0, 1)])[0]["text"] == no


@pytest.mark.parametrize("error", ["instant", "estimated", "edited", "overlap"])
def test_lines(error):
    row = cue("um", "سلام")
    if error == "instant":
        row["words"][0]["end"] = 0
    elif error == "estimated":
        row["words"][0]["timing_estimated"] = True
    elif error == "edited":
        row["text"] = "um شما"
    else:
        row["words"][1]["start"] = .8
    script = Script([row], 2)
    assert not script.fillers("um")
    assert script.items[0].end == 2
    assert script.items[0].text == row["text"]


def test_whole_recording():
    s = Script([cue("Hello", "uh", "sir"), cue("ähm", "می‌روم", start=6, speaker="B")], 8)
    omitted = s.fillers("uh, ähm") | s.pauses(2)
    assert len(omitted) == 3
    assert not s.pauses(4)
    cuts = s.cuts(omitted)
    assert cuts == [(1, 2), (3, 7)]
    a, b = s.transcript(omitted, [(1, 2.01), (3, 6.99)])
    assert a["text"] == "Hello sir" and a["end"] == pytest.approx(1.99)
    assert b["speaker"] == "B" and b["words"][0]["start"] == pytest.approx(2)
    assert b["end"] == pytest.approx(3)
    assert merge([(1, 3), (0, 2)]) == [(0, 3)]


def test_overlapping_voices():
    s = Script([cue("um", "there"), cue("another", start=.25)], 2)
    assert s.overlap({0}) and not s.overlap(set())
    assert s.cuts({0}) == [(0, 1)]
    assert s.transcript({0}, [(0, 1)])[1]["end"] == .25


def test_unspaced():
    row = cue("你", "嗯", "好")
    row["text"] = "你嗯好"
    s = Script([row], 3)
    assert s.transcript({1}, s.cuts({1}))[0]["text"] == "你好"


@pytest.mark.parametrize("bad", [False, True, -1, float("nan"), 20])
def test_bad_clock(bad):
    row = cue("hello")
    row["start"] = bad
    with pytest.raises(ValueError):
        Script([row], 1)


def test_no_short_word_lost():
    row = cue("uh", "a")
    row["end"] = row["words"][1]["end"] = 1.03
    script = Script([row], 3)
    assert script.adjust({0}, [(0, 1.034)], 44100) == [(0, 1)]
    assert script.adjust({0}, [(0, .983125)], 44100) == [(0, round(.983125*44100)/44100)]


def test_off_end():
    with pytest.raises(ValueError):
        Script([dict(start=2, end=2.04, text="late")], 2)


def test_overlap_at_end():
    s = Script([cue("keep", "cut"), dict(start=1.5, end=2.04, text="covered")], 2)
    assert s.overlap({1})
    assert [r["text"] for r in s.transcript({1}, [(1, 2)])] == ["keep"]
    assert s.transcript(set(), [])[1]["end"] == 2


def test_a_filler_of_one_language_is_a_word_in_another():
    script = Script([cue("um", "acht", language="de"), cue("Um,", "yes", start=2)], 4)
    assert [script.items[i].row for i in script.fillers("um", "en")] == [1]
    assert len(script.fillers("um")) == 2

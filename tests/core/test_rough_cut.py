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


@pytest.mark.parametrize("phrase,first,last", [
    ("you know", "you", "know"), ("می‌روم خانه", "می‌روم", "خانه"),
    ("是 的", "是", "的"), ("أنت تعرف", "أنت", "تعرف"),
])
def test_filler_phrase(phrase, first, last):
    s = Script([cue(first, last + "!", first, "x", last, "um", "uh", "oh")], 8)
    ids = s.fillers(f"{phrase}, um،uh，oh")
    assert ids == {0, 1, 5, 6, 7}
    assert s.transcript(ids, s.cuts(ids))[0]["text"] == f"{first} x {last}"
    assert s.fillers(f"{first};{last}") == {0, 1, 2, 4}
    assert not s.fillers(f"{first}/{last}")


def test_phrase_boundaries():
    s = Script([cue("you", "know", language="de"), cue("you", start=2, speaker="a"),
                cue("know", start=3, speaker="b"), cue("you", "know", start=4)], 6)
    assert s.fillers("you know", "en") == {4, 5}
    assert not s.fillers("you know him")
    whole = Script([dict(start=0, end=1, text="you know!"),
                    dict(start=1, end=2, text="you know him")], 2)
    assert whole.fillers("you know") == {0}


@pytest.mark.parametrize("bad", [dict(start=-.04, end=.5), dict(start=1, end=None),
                                  dict(start=float("nan"), end=2), dict(start=2, end=10)])
def test_isolated_bad_line(bad):
    row = dict(bad, text="می‌روم")
    s = Script([cue("hello"), row, cue("你好", start=3)], 4)
    first, repaired, last = s.transcript(set(), [])
    assert (first["text"], first["start"], last["text"], last["end"]) == ("hello", 0, "你好", 4)
    assert repaired["marked"] and repaired["text"] == "می‌روم"
    assert 0 <= repaired["start"] < repaired["end"] <= 4
    assert s.items[s.lines[1][0]].end == repaired["end"]
    if bad["start"] != bad["start"]:
        assert repaired["start"] == first["end"]
    assert not s.fillers("می‌روم")
    assert "marked" not in row


@pytest.mark.parametrize("bad", [None, dict(start=1, end=2, text=None)])
def test_bad_shape_is_not_an_audio_cut(bad):
    s = Script([cue("hello"), bad, cue("你好", start=3)], 4)
    first, unknown, last = s.transcript(set(), [])
    assert (first["text"], unknown["text"], last["text"]) == ("hello", "?", "你好")
    assert unknown["marked"] and s.cuts(set(s.lines[1])) == []
    assert s.transcript(set(s.lines[1]), []) == [first, unknown, last]


def test_chinese_list_comma():
    assert Script([cue("嗯", "啊", "呀")], 3).fillers("嗯、啊") == {0, 1}


@pytest.mark.parametrize("separator", [";", "; ", "؛", "؛ "])
def test_semicolon_lists(separator):
    s = Script([cue("um", "so", "uh", "می‌روم", "خانه", "می‌روم")], 6)
    assert s.fillers(separator.join(("um", "uh", "می‌روم خانه"))) == {0, 2, 3, 4}
    assert not s.fillers("um uh")


@pytest.mark.parametrize("start,end,cut_start", [(None, None, 2), (3, 2.5, 3)])
def test_repaired_line_inside_cut(start, end, cut_start):
    bad = dict(start=start, end=end, text="می‌روم خانه", speaker="B", language="fa")
    s = Script([dict(start=0, end=2, text="before"), bad,
                dict(start=cut_start, end=cut_start+3, text="um"),
                dict(start=cut_start+3, end=8, text="after")], 8)
    omitted = s.fillers("um")
    cuts = s.cuts(omitted)
    assert cuts == [(cut_start, cut_start+3)]
    assert s.overlap(omitted)
    before, repaired, after = s.transcript(omitted, cuts)
    assert [before["text"], repaired["text"], after["text"]] == ["before", bad["text"], "after"]
    assert repaired["marked"] and repaired["speaker"] == "B" and repaired["language"] == "fa"
    assert "words" not in repaired
    assert repaired["start"] == after["start"] == cut_start
    assert repaired["end"] == pytest.approx(cut_start + .001)
    assert s.transcript(set(), [])[1]["end"] == cut_start + 2


@pytest.mark.parametrize("tail", [False, True])
def test_repaired_line_at_cut_edge(tail):
    damaged = dict(text="lost")
    filler = dict(start=1 if tail else 0, end=3 if tail else 2, text="um")
    keep = cue("stay", start=0 if tail else 2)
    s = Script([keep, damaged, filler] if tail else [damaged, filler, keep], 3)
    omitted = s.fillers("um") | set(s.lines[int(tail)])
    rows = s.transcript(omitted, s.cuts(omitted))
    assert len(rows) == 2
    repaired = rows[int(tail)]
    assert repaired["marked"] and repaired["text"] == "lost"
    assert 0 <= repaired["start"] < repaired["end"] <= 1
    assert repaired["end"] - repaired["start"] == pytest.approx(.001)
    all_items = set(range(len(s.items)))
    assert s.transcript(all_items, s.cuts(all_items)) == []

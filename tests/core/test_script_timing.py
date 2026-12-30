"""Script placement, review and literal SubRip text."""
import pytest

from core.script_timing import match, parse, render


def words(lines):
    return [dict(word=w, start=i/4, end=(i+1)/4)
            for i, w in enumerate(" ".join(lines).split())]


SAMPLES = [
    "Speech by the river today", "کتاب‌های من اینجا هستند", "这是今天上午的第二场重要演讲",
    "التَّجربة الأولى في القاهرة ١٢", "วันนี้เรากำลังพูดถึงการเดินทาง", "Những bông hoa trong khu vườn",
]


@pytest.mark.parametrize("line", SAMPLES)
def test_refrain_and_control(line):
    assert match([line], words([line])) == [(0, len(line.split())/4)]
    assert match([line, line], words([line])) == [None, None]
    # An extended refrain can vanish, leaving a tempting unique match.
    assert match([line, line+" encore"], words([line])) == [None, None]
    assert match([line], words([line, line])) == [None]


def test_omissions_and_inversions():
    a, b, c = SAMPLES[:3]
    assert match([a, b, c], words([a, c])) == [(0, 1.25), None, (1.25, 1.5)]
    assert match([c, a], words([a, c])) == [None, None]
    assert match([a], words([b])) == [None]
    assert match([a, c], words([a, b, c])) == [(0, 1.25), (2.25, 2.5)]
    assert match(["Speech by a river today"], words([a])) == [(0, 1.25)]


@pytest.mark.parametrize("issue", ["nan", "gap", "stretch", "backwards", "inside", "insert"])
def test_bad_clocks_or_uncertain_edges(issue):
    a = SAMPLES[0]
    w = words([a])
    if issue == "nan":
        w[1]["end"] = float("nan")
    elif issue == "gap":
        for t in w[2:]:
            t["start"] += 4
            t["end"] += 4
    elif issue == "stretch":
        w[-1]["end"] = 8
    elif issue == "backwards":
        w[1]["start"] = 0
    elif issue == "inside":
        w[0]["word"] = "midSpeech"
    else:
        w[2]["word"] = "the missing paragraph"
    assert match([a], w) == [None]


def test_manual_or_explicit_skip_only():
    a, b, c = SAMPLES[:3]
    for bad in [(None, 500), (1, None), (800, 200), (-1, 250), (250, 1001), (0, 100)]:
        with pytest.raises(ValueError):
            render([a, b], [(0, 250), bad], 1000)
    with pytest.raises(ValueError):
        render([a], [], 1000)
    with pytest.raises(ValueError):
        render([a], [None], 1000)
    result = render([a, b, c], [(0, 250), None, (250, 500)], 500).decode()
    assert a in result and b not in result and c in result


def test_uncertain_interior():
    a = "Please listen"
    assert match([a], words(["Please never listen"])) == [None]
    w = words(["Please really listen"])
    w[1]["end"], w[2]["start"], w[2]["end"] = 10, 10, 10.25
    assert match(["Please really listen"], w) == [None]


@pytest.mark.parametrize("raw", [b"", b"  ", b"\xff", b"\0", pytest.param(b"x"*8193, id="oversize")])
def test_invalid_script(raw):
    with pytest.raises(ValueError):
        parse(raw)

@pytest.mark.parametrize("line,heard", [
    ("The twenty five people will arrive here before noon", "The 25 people will arrive here before noon"),
    ("بیست و پنج کتاب‌های کوچک روی میز بود", "٢٥ كتاب هاي كوچك روي ميز بود"),
    ("أهلاً بكم في مدينة القاهرة ١٢", "اهلا بكم في مدينة القاهرة 12"),
    ("这次我们一起去公园看看花", "这时我们一起去公园看看花"),
    ("Hôm nay chúng ta cùng đến thăm trường", "Hôm nay chúng tôi cùng đến thăm trường"),
    ("วันนี้เรากำลังพูดถึงการเดินทาง", "วันนี้เรากำลังพูดถึงการเดีนทาง"),
])
def test_ordered_noisy_lines(line, heard):
    before, after = "Welcome to the opening address", "Thank you all for listening"
    w = words([before, heard, after])
    assert match([before, line, after], w)[1] == (1.25, w[-6]["end"])
    assert match([before, line, after], words([before, after]))[1] is None


def test_false_friend_and_proposal():
    from core.script_timing import align

    line = "Welcome to the annual gathering here in London"
    last = "This time we will cover a different subject"
    assert not any(match([line, last] + SAMPLES, words([line, "Unrelated material " * 50])))
    w = words([line, last])
    for word in w[:8]:
        word["probability"] = .01
    out = align([line, last], w)
    assert out[0].span == (0., 2.) and not out[0].accepted
    assert out[1].accepted


def test_context_carries_a_changed_sentence_but_does_not_accept_it():
    from core.script_timing import align
    a, b, c = SAMPLES[:3]
    results = align([a, "این جمله را عوض کردیم", c], words([a, b, c]))
    assert results[1].span == (1.25, 2.25) and not results[1].accepted
    assert results[0].accepted and results[2].accepted


def test_almost_identical_refrain_and_wrong_recording():
    a, b, c = SAMPLES[:3]
    assert match([a, a+" encore", b], words([a, b])) == [None, None, (1.25, 2.25)]
    assert not any(match([a, b, c], words([a, "different words "*42])))
    assert match([a, b, c], words([a, b, c]))[0] == (0., 1.25)


def test_german_number():
    assert match(["Wir kamen mit 25 Kindern"], words(["Wir kamen mit fünfundzwanzig Kindern"])) == [(0., 1.25)]


def test_acoustic_clock_and_confidence():
    from core.script_timing import Placement, refine
    items = [Placement((i, i+1), True) for i in range(4)]
    refine(items, SAMPLES[:4], lambda windows: [
        (.1, .8, SAMPLES[0], .9), (1., 2., SAMPLES[1], .02),
        (1.1, 2.9, SAMPLES[2], .9), (3., float("nan"), SAMPLES[3], .9)])
    assert items[0].span == (.1, .8) and items[0].accepted
    assert not any(o.accepted for o in items[1:])


def test_inserted_refrain_does_not_invalidate_unrelated_lines():
    a, b, c, d = SAMPLES[:4]
    assert match([a, b, c, a, d], words([a, b, c, d])) == [
        None, (1.25, 2.25), (2.25, 2.5), None, (2.5, 3.75)]


def test_short_reversed_passages():
    a, b = "책을읽으러갑니다", "春天到了花儿开放"
    assert not any(match([a, b], words([b, a])))
    assert all(match([a, b], words([a, b])))


def test_cancel_before_comparison():
    from threading import Event
    from core.script_timing import align
    cancel = Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        align(SAMPLES, words(SAMPLES), cancel)


def test_inserted_word_needs_review():
    line = "I will attend the meeting"
    assert match([line], words(["I will not attend the meeting"])) == [None]
    assert match([line], words([line])) == [(0, 1.25)]


def test_shared_intro_is_not_enough():
    script = ["Welcome to today's lecture", "Black bears hunt salmon", "Bears sleep in winter"]
    other = [script[0], "Quantum fields and photons", "Wave functions in physics"]
    assert not any(match(script, words(other)))
    assert all(match(script, words(script)))


def test_cancel_during_alignment():
    from core.script_timing import align
    from unittest.mock import Mock
    event = Mock()
    event.is_set.side_effect = [False, True]
    with pytest.raises(InterruptedError):
        align(SAMPLES, words(SAMPLES[:-1]), event)


def test_added_script_word_and_short_wrong_recording():
    a = "I will attend the meeting"
    b = "I will not attend the meeting"
    assert not any(match([b], words([a])))
    assert not any(match([a, "Black bears hunt salmon"], words([a, "Quantum fields and photons"])))
    assert match([a, b], words([a, b])) == [(0., 1.25), (1.25, 2.75)]


def test_reversed_passages_with_surrounding_agreement():
    a, b, c, d = SAMPLES[:4]
    assert not any(match([a, c, b, d], words([a, b, c, d])))
    assert all(match([a, b, c, d], words([a, b, c, d])))

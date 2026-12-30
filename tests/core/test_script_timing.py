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

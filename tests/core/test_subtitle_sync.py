import random

import numpy as np
import pytest

from core import subtitle_sync as sync


def rows(delay=0):
    rng = random.Random(510)
    t = 35 + delay
    cues = []
    for i in range(40):
        end = t + rng.uniform(1, 6)
        cues.append(dict(start=t, end=end, text="می‌روم"))
        t = end + rng.uniform(.3, 5)
    return cues


def match(a, b):
    return sync.estimate(sync.snapshot(a), sync.snapshot(b))


@pytest.mark.parametrize("delay", [-30, -4.23, -.01, 0, .01, .02, 4.23, 30, 30.01, -30.01])
def test_direction(delay):
    expected = None if abs(delay) > 30 else 0 if abs(delay) < .02 else delay
    assert match(rows()[::-1] + rows()[:5], rows(delay)) == expected


def test_plateau():
    for width, expected in [(1, .005), (5, .025), (6, None)]:
        hits = np.zeros(12001, dtype=int)
        hits[6000:6001 + width] = 100
        assert sync._peak(hits, 200) == expected
        hits[6000 + width + 2] = 100
        assert sync._peak(hits, 200) is None
    hits[:] = 0
    hits[6000], hits[6201] = 100, 91
    assert sync._peak(hits, 200) is None
    hits[6201] = 90
    assert sync._peak(hits, 200) == 0


def test_masks():
    rng = np.random.default_rng(2026)
    for n in range(1, 60):
        a, b = (rng.integers(2, size=k) for k in [n, 61-n])
        np.testing.assert_array_equal(sync._correlate(a, b), np.correlate(b, a, "full"))


def test_refuse():
    a = rows()
    periodic = [dict(start=i*5, end=i*5+2, text="中") for i in range(40)]
    assert match(periodic, periodic) is None
    for b in [[], a[:19], a[:1]*20, periodic, a[:12]+a[26:],
              [dict(r, start=400-r["end"], end=400-r["start"]) for r in a],
              [dict(r, start=r["start"]*24/25, end=r["end"]*24/25) for r in a]]:
        assert match(a, b) is None
    sparse = a[:10] + rows(300)[-10:]
    assert match(sparse, sparse) is None
    assert match(a + [dict(start=14399, end=14400)], rows(4)) is None
    a[0]["words"] = [dict(start=1, end=2, word="中")]
    assert match(a, rows(-4)) is None


@pytest.mark.parametrize("bad", [dict(start=True), dict(end=float("inf")), dict(end=14401),
                                 dict(words={}), dict(words=[{}]), dict(words=[None]), dict(start=55)])
def test_invalid(bad):
    with pytest.raises(ValueError):
        sync.snapshot([{**rows()[0], **bad}])
    with pytest.raises(ValueError):
        sync.snapshot(rows()*1251)


def test_a_word_without_length_does_not_refuse_the_transcript():
    """Whisper gives some words no length; nearly every real transcript has one."""
    def spoken(cues):
        return [dict(r, words=[dict(start=r["start"], end=r["start"], word="می‌"),
                               dict(start=r["start"], end=r["end"], word="روم")]) for r in cues]

    assert match(spoken(rows()), rows(4.23)) == 4.23
    moved = sync.Fit(25 / 24, 1.).apply(spoken(rows()))
    assert moved[0]["words"][0]["start"] == moved[0]["words"][0]["end"] == moved[0]["start"]
    backwards = spoken(rows())
    backwards[0]["words"][0]["end"] -= .1
    with pytest.raises(ValueError):
        sync.snapshot(backwards)


@pytest.mark.parametrize("ext", ["srt", "vtt"])
def test_file(tmp_path, ext):
    path = tmp_path / ("می‌روم." + ext)
    def clock(t):
        m, ms = divmod(round(t*1000), 60000)
        return f"00:{m:02}:{ms//1000:02}.{ms%1000:03}"
    text = "".join(f"{i}\n{clock(r['start'])} --> {clock(r['end'])}\nภาษาไทย\n\n"
                   for i, r in enumerate(rows(4.23), 1))
    path.write_text("WEBVTT\n\n"+text if ext == "vtt" else text.replace(".", ","), encoding="utf8")
    current = sync.snapshot(rows())
    assert sync.match_file(current, str(path)) == 4.23
    path.write_bytes(b"x" * (8*1024**2+1))
    for invalid in [str(path), "https://host/file.srt", "//host/share/file.vtt", "x.json"]:
        with pytest.raises(ValueError):
            sync.match_file(current, invalid)

def test_exact_minimum_span():
    rng = random.Random(91)
    cues = [dict(start=i*3, end=i*3+rng.uniform(1, 2.5), text="中文") for i in range(20)]
    cues[-1]["end"] = 60
    later = [dict(r, start=r["start"]+4.23, end=r["end"]+4.23) for r in cues]
    assert match(cues, later) == 4.23
    assert match(later, cues) == -4.23


def test_partial_parse(tmp_path):
    f = tmp_path / "tiếng Việt.srt"
    f.write_text("00:00:00,000 --> BAD\nX\n\n00:00:02,000 --> 00:00:03,000\nY", encoding="utf8")
    with pytest.raises(ValueError):
        sync.match_file(sync.snapshot(rows()), str(f))


def test_evidence():
    hits = np.zeros(12001, dtype=int)
    hits[6000] = 84
    assert sync._peak(hits, 200) is None
    hits[6000] = 85
    assert sync._peak(hits, 200) == 0
    a = rows()
    short = [dict(r, start=r["start"]/10, end=r["end"]/10) for r in a]
    assert sync._mask(sync.snapshot(short)) is None
    assert sync._mask(sync.snapshot(a[:10]*2)) is None
    assert match(a, a[:15]+a[23:]) is None
    assert match(a, a[:15]+a[16:]) == 0

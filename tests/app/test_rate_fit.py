import random

import pytest

from core import subtitle_sync as sync


def rows(r=1., shift=0., cut=False):
    rng = random.Random(444)
    result = []
    for i in range(240):
        t = 40 + i*6 + rng.random()*2
        a = t*r + shift + (4 if cut and i >= 120 else 0)
        b = a + rng.uniform(.8, 3)*r
        result.append(dict(start=a, end=b, text="中文", words=[dict(start=a, end=b, word="中文")]))
    return result


@pytest.mark.parametrize("r", [1, 24/25, 25/24, 1.001, 1/1.001])
def test_direction(r):
    a = rows()
    fit = sync.fit(sync.snapshot(a), sync.snapshot(rows(r, -2)))
    assert fit is not None and fit.ratio == pytest.approx(r)
    assert fit.delay == pytest.approx(-2, abs=.01)
    assert fit.apply(a)[-1]["words"][0]["end"] == pytest.approx(rows(r,-2)[-1]["end"], abs=.01)


def test_refuse():
    a = rows()
    b = rows(.96, -2)
    for ref in [rows(.96,-2,True), b[:90]+b[150:]]:
        assert sync.fit(sync.snapshot(a), sync.snapshot(ref)) is None
    a[0]["words"][0]["start"] = 1
    assert sync.fit(sync.snapshot(a), sync.snapshot(b)) is None
    a[0]["words"][0].update(start=5,end=5.00001)
    with pytest.raises(ValueError):
        sync.Fit(.96, -2).apply(a)

def test_short_evidence_with_distant_label():
    a = rows()[:60]
    b = rows(.96,-2)[:60]
    a[0]["words"][0]["end"] = 1300
    b[0]["words"][0]["end"] = 1300
    assert sync.fit(sync.snapshot(a), sync.snapshot(b)) is None


def test_cancel():
    clocks = sync.snapshot(rows())
    assert sync.fit(clocks, clocks, cancelled=lambda: True) is None

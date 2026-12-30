import csv
import io
from fractions import Fraction
from xml.etree import ElementTree as ET

import pytest

from core import timeline_markers as tm


@pytest.mark.parametrize("rate", ["25", "29.97 DF", "29.97 NDF"])
def test_two_hours(rate):
    fps = Fraction(25) if rate == "25" else Fraction(30000, 1001)
    times = [0, 59.99, 60.06, 599.99, 600] + [i * 7199 / 495 for i in range(1, 496)]
    marks = [(s, f'می‌شود,"中文" & <{i}> ไทย Việt عَرَبي') for i, s in enumerate(times)]
    plan = tm.Plan.make(marks, rate, 17)
    root = ET.fromstring(plan.render(".fcpxml"))
    assert root.find(".//sequence").get("tcFormat") == ("DF" if rate.endswith(" DF") else "NDF")
    assert Fraction(root.find(".//format").get("frameDuration")[:-1]) == 1 / fps
    rows = list(csv.reader(io.StringIO(plan.render(".csv").decode())))
    markers = root.findall(".//gap/marker")
    assert len(rows) == len(markers) == 500
    for (s, label), node, (start, end, name) in zip(marks, markers, rows):
        assert label == name == node.get("value") and not end
        assert Fraction(node.get("duration")[:-1]) == 1 / fps
        for actual in [Fraction(node.get("start")[:-1]), Fraction(start)]:
            assert abs((actual - s) * fps - 17) <= .52
    assert tm.restore(plan.snapshot()) == plan


@pytest.mark.parametrize("label", ["می‌شود", "中文", "ไทย", "Việt", "عَرَبي"])
def test_invalid(label):
    for bad in (None, True, -1, float("nan"), float("inf"), "0", 10**90):
        with pytest.raises(ValueError, match=label):
            tm.Plan.make([(0, "OK"), (bad, label)], "25", 0)
    assert tm.Plan.make([(0, label)], "25", 0).points[0].label == label
    with pytest.raises(ValueError, match=label):
        tm.Plan.make([(1, label + "\x00")], "25", 0)


def test_settings():
    for rate, first in [("VFR", 0), ("25", -1), ("25", True), ("25", 10**10)]:
        with pytest.raises(ValueError):
            tm.Plan.make([(0, "ok")], rate, first)
    with pytest.raises(ValueError):
        tm.Plan.make([], "25", 0)
    plan = tm.Plan.make([(1, "one"), (1.001, "two")], "25", 0)
    assert plan.collisions == {25}
    assert len(plan.render(".csv").splitlines()) == 2
    with pytest.raises(ValueError):
        tm.restore(plan.snapshot().replace(b"one", b"bad"))

def test_preview_matches_import():
    plan = tm.Plan.make([(.117, "中文")], "29.97 DF", 17)
    assert round(float(plan.render(".csv").split(b",")[0])*30000/1001) == plan.points[0].frame

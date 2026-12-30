import csv
import io
from fractions import Fraction
from xml.etree import ElementTree as ET

import pytest

from core import timeline_markers as tm


@pytest.mark.parametrize("rate", ["25", "29.97 DF", "29.97 NDF", "59.94"])
def test_two_hours(rate):
    fps = Fraction(25) if rate == "25" else Fraction(60000 if rate == "59.94" else 30000, 1001)
    times = [0, 59.99, 60.06, 599.99, 600] + [i * 7199 / 495 for i in range(1, 496)]
    marks = [(s, f'می‌شود,"中文" & <{i}> ไทย Việt عَرَبي') for i, s in enumerate(times)]
    plan = tm.Plan.make(marks, rate, "01:00:00:17")
    root = ET.fromstring(plan.render(".fcpxml"))
    assert root.find(".//sequence").get("tcFormat") == ("DF" if rate.endswith(" DF") else "NDF")
    assert Fraction(root.find(".//format").get("frameDuration")[:-1]) == 1 / fps
    df = rate.endswith(" DF")
    first = round(fps) * 3600 + 17 - (108 if df else 0)
    assert Fraction(root.find(".//sequence").get("tcStart")[:-1]) * fps == first
    lines = plan.render(".edl").decode().splitlines()
    assert lines[1] == ("FCM: DROP FRAME" if df else "FCM: NON-DROP FRAME")
    events = [line.split() for line in lines if line[:1].isdigit()]
    assert len(events) == 500
    assert [line.split("|M:")[1] for line in lines if "|M:" in line] == [
        label + " |D:1" for _, label in marks]
    rows = list(csv.reader(io.StringIO(plan.render(".csv").decode())))
    markers = root.findall(".//gap/marker")
    assert len(rows) == len(markers) == 500
    for (s, label), node, (start, end, name), event in zip(marks, markers, rows, events):
        assert label == name == node.get("value") and not end
        assert Fraction(node.get("duration")[:-1]) == 1 / fps
        assert abs(Fraction(node.get("start")[:-1]) * fps - s * fps) <= .501
        assert abs(float(start) - s) <= .000501
        assert event[4:6] == event[6:8]
        for delta, code in enumerate(event[4:6]):
            h, m, sec, f = map(int, code.replace(";", ":").split(":"))
            minutes = h * 60 + m
            assert not (df and m % 10 and sec == 0 and f < 2)
            actual = (minutes * 60 + sec) * round(fps) + f
            if df:
                actual -= 2 * (minutes - minutes // 10)
            assert abs(actual - first - delta - s * fps) <= .501


@pytest.mark.parametrize("label", ["می‌شود", "中文", "ไทย", "Việt", "عَرَبي"])
def test_invalid(label):
    for bad in (None, True, -1, float("nan"), float("inf"), "0", 10**90):
        with pytest.raises(ValueError, match=label):
            tm.Plan.make([(0, "OK"), (bad, label)])
    assert tm.Plan.make([(0, label)]).points[0].label == label
    with pytest.raises(ValueError, match=label):
        tm.Plan.make([(1, label + "\x00")])



def test_clock():
    assert list(tm.RATES) == ["23.976", "24", "25", "29.97 DF", "29.97 NDF", "30", "50", "59.94", "60"]
    for code in ["24:00:00:00", "00:60:00:00", "00:00:60:00", "00:00:00:30",
                 "00:01:00:01", "1", "00:00:00:000"]:
        with pytest.raises(ValueError):
            tm.Plan.make([(0, "ok")], "29.97 DF", code)
    assert tm.Plan.make([(0, "ok")], "29.97 DF", "00:01:00:02").first == 1800
    assert tm.Plan.make([(0, "ok")], "29.97 DF", "00:10:00:00").first == 17982
    assert tm.Plan.make([(0, "ok")], "29.97 NDF", "00:01:00:01").first == 1801
    with pytest.raises(ValueError):
        tm.Plan.make([])
    with pytest.raises(ValueError):
        tm.Plan.make([(0, "ok")], "VFR")
    plan = tm.Plan.make([(1, "one"), (1.001, "two")], "25")
    assert plan.collisions == {25}
    assert not tm.Plan.make([(1, "one"), (1.001, "two")]).collisions


@pytest.mark.parametrize("label", ["می‌شود", "中文", "ไทย", "Việt", "عَرَبي"])
def test_edl_fields(label):
    for bad in ("|D:", "|M:", "|C:"):
        with pytest.raises(tm.EdlLabelError, match=label):
            tm.Plan.make([(0, label + bad + "2")], "25").render(".edl")
    assert label in tm.Plan.make([(0, label)], "25").render(".edl").decode()
    for row_break in ("\n", "\r\n"):
        rendered = tm.Plan.make([(0, label + row_break + "2")], "25").render(".edl").decode()
        assert f"|M:{label} 2 |D:1" in rendered
    with pytest.raises(ValueError):
        tm.Plan.make([(0, label)], "25", "23:59:59:24").render(".edl")
    assert b"23:59:59:24" in tm.Plan.make([(0, label)], "25", "23:59:59:23").render(".edl")


def test_precision():
    assert tm.Plan.make([(0.001, "a"), (.0005, "b")]).collisions
    assert not tm.Plan.make([(0, "a"), (.0005, "b")]).collisions
    with pytest.raises(ValueError):
        tm.Plan.make([(0, "a")]).render(".edl")


def test_resolve_sample():
    # https://github.com/shellshape/chapterize#usage
    assert tm.Plan.make([(0, "Intro")], "25").render(".edl").decode().splitlines() == [
        "TITLE: Markers", "FCM: NON-DROP FRAME", "",
        "001  001      V     C        00:00:00:00 00:00:00:01 00:00:00:00 00:00:00:01",
        " |C:ResolveColorBlue |M:Intro |D:1"]

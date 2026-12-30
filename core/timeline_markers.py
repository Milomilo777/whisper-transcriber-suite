"""Point markers on an explicit destination clock. No source frame-rate inference."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any
from xml.etree import ElementTree as ET

RATES = {"23.976": Fraction(24000, 1001), "24": Fraction(24), "25": Fraction(25),
         "29.97 DF": Fraction(30000, 1001), "29.97 NDF": Fraction(30000, 1001),
         "30": Fraction(30), "50": Fraction(50), "59.94": Fraction(60000, 1001), "60": Fraction(60)}


class EdlLabelError(ValueError):
    """The marker name contains a record boundary or a field delimiter."""


def start_frame(rate: str, code: str) -> int:
    if rate not in RATES or not re.fullmatch(r"[0-9]{2}(:[0-9]{2}){3}", code):
        raise ValueError
    h, m, s, f = map(int, code.split(":"))
    nominal = round(RATES[rate])
    if h >= 24 or m >= 60 or s >= 60 or f >= nominal:
        raise ValueError
    minutes = h * 60 + m
    frame = (minutes * 60 + s) * nominal + f
    if rate == "29.97 DF":
        if m % 10 and not s and f < 2:
            raise ValueError
        frame -= 2 * (minutes - minutes // 10)
    return frame


def timecode(rate: str, frame: int) -> str:
    if rate == "29.97 DF":
        # Each ten-minute block starts with 1800 frames, then nine minutes of 1798.
        blocks, rest = divmod(frame, 17982)
        frame += 18 * blocks + 2 * max(0, (rest - 2) // 1798)
    seconds, f = divmod(frame, round(RATES[rate]))
    minutes, s = divmod(seconds, 60)
    h, m = divmod(minutes, 60)
    if h >= 24:
        raise ValueError
    return f"{h:02}:{m:02}:{s:02}:{f:02}"


_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


@dataclass(frozen=True)
class Point:
    seconds: float
    label: str
    frame: int


@dataclass(frozen=True)
class Plan:
    rate: str
    first: int
    points: tuple[Point, ...]
    collisions: frozenset[int]

    @property
    def csv_trims(self) -> bool:
        return any(p.label != p.label.strip().strip("\ufeff") for p in self.points)

    @classmethod
    def make(cls, marks: list[tuple[Any, Any]], rate: str = "", start: str = "00:00:00:00") -> Plan:
        if not marks:
            raise ValueError
        first = start_frame(rate, start) if rate else 0
        points = []
        seen: set[int] = set()
        duplicates: set[int] = set()
        for i, (seconds, label) in enumerate(marks, 1):
            if (type(seconds) not in (float, int) or not 0 <= seconds <= 10_000_000
                    or not isinstance(label, str) or not label.strip() or _INVALID.search(label)):
                raise ValueError(f"#{i}  {_INVALID.sub('?', str(label))}")
            # Use the exact CSV millisecond spelling for collision warnings.
            frame = (round(Fraction(str(seconds)) * RATES[rate]) if rate
                     else int(f"{seconds:.3f}".replace(".", "")))
            if frame in seen:
                duplicates.add(frame)
            seen.add(frame)
            points.append(Point(seconds, label, frame))
        return cls(rate, first, tuple(points), frozenset(duplicates))

    def check_edl(self) -> None:
        if not self.rate:
            raise ValueError
        for i, p in enumerate(self.points, 1):
            if re.search(r"\|[CMD]:", p.label):
                raise EdlLabelError(f"#{i}  {p.label}")
        timecode(self.rate, self.first + max(p.frame for p in self.points) + 1)

    def render(self, suffix: str) -> bytes:
        if suffix == ".edl":
            self.check_edl()
            # Resolve timeline marker sample: https://github.com/shellshape/chapterize#usage
            mode = "DROP FRAME" if self.rate == "29.97 DF" else "NON-DROP FRAME"
            lines = ["TITLE: Markers", f"FCM: {mode}", ""]
            for i, p in enumerate(self.points, 1):
                start = self.first + p.frame
                label = " ".join(p.label.splitlines())  # A caption of two rows is one marker name.
                pair = f"{timecode(self.rate, start)} {timecode(self.rate, start + 1)}"
                lines.extend((f"{i:03}  001      V     C        {pair} {pair}",
                              f" |C:ResolveColorBlue |M:{label} |D:1", ""))
            return "\r\n".join(lines).encode()
        if suffix == ".csv":
            # LosslessCut treats an empty end as a marker and trims outer whitespace.
            out = io.StringIO(newline="")
            writer = csv.writer(out)
            for p in self.points:
                writer.writerow((f"{p.seconds:.3f}", "", p.label))
            return out.getvalue().encode()
        if suffix != ".fcpxml" or not self.rate:
            raise ValueError

        fps = RATES[self.rate]

        def clock(frame: int) -> str:
            return f"{frame / fps}s"

        root = ET.Element("fcpxml", version="1.7")
        ET.SubElement(ET.SubElement(root, "resources"), "format", id="r1",
                      frameDuration=clock(1), width="1920", height="1080")
        project = ET.SubElement(root, "project", name="Markers")
        duration = clock(max(p.frame for p in self.points) + 1)
        seq = ET.SubElement(project, "sequence", format="r1", duration=duration, tcStart=clock(self.first),
                            tcFormat="DF" if self.rate.endswith(" DF") else "NDF")
        gap = ET.SubElement(ET.SubElement(seq, "spine"), "gap", start="0s", duration=duration)
        for p in self.points:
            ET.SubElement(gap, "marker", start=clock(p.frame), duration=clock(1), value=p.label)
        return b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(root, encoding="utf-8")

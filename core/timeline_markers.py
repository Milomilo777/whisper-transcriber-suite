"""Point markers on an explicit destination clock. No source frame-rate inference."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any
from xml.etree import ElementTree as ET

RATES = {"25": Fraction(25), "29.97 DF": Fraction(30000, 1001),
         "29.97 NDF": Fraction(30000, 1001), "24": Fraction(24),
         "23.976": Fraction(24000, 1001), "30": Fraction(30)}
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
    def make(cls, marks: list[tuple[Any, Any]], rate: str, first: int) -> Plan:
        if (not marks or not isinstance(rate, str) or rate not in RATES
                or type(first) is not int or not 0 <= first <= 10_000_000):
            raise ValueError
        points = []
        seen: set[int] = set()
        duplicates: set[int] = set()
        for i, (seconds, label) in enumerate(marks, 1):
            if (type(seconds) not in (float, int) or not 0 <= seconds <= 10_000_000
                    or not isinstance(label, str) or not label.strip() or _INVALID.search(label)):
                raise ValueError(f"#{i}  {_INVALID.sub('?', str(label))}")
            frame = first + round(Fraction(str(seconds)) * RATES[rate])
            if frame in seen:
                duplicates.add(frame)
            seen.add(frame)
            points.append(Point(seconds, label, frame))
        return cls(rate, first, tuple(points), frozenset(duplicates))

    def snapshot(self) -> bytes:
        data = json.dumps([self.rate, self.first, [(p.seconds, p.label) for p in self.points]],
                          ensure_ascii=False).encode()
        return hashlib.sha256(data).hexdigest().encode() + b"\n" + data

    def render(self, suffix: str) -> bytes:
        fps = RATES[self.rate]
        if suffix == ".csv":
            # LosslessCut treats an empty end as a marker and trims outer whitespace.
            out = io.StringIO(newline="")
            writer = csv.writer(out)
            for p in self.points:
                writer.writerow((f"{float(p.frame / fps):.3f}", "", p.label))
            return out.getvalue().encode()
        if suffix != ".fcpxml":
            raise ValueError

        def clock(frame: int) -> str:
            return f"{frame / fps}s"

        root = ET.Element("fcpxml", version="1.7")
        ET.SubElement(ET.SubElement(root, "resources"), "format", id="r1",
                      frameDuration=clock(1), width="1920", height="1080")
        project = ET.SubElement(root, "project", name="Markers")
        duration = clock(max(p.frame for p in self.points) + 1)
        seq = ET.SubElement(project, "sequence", format="r1", duration=duration, tcStart="0s",
                            tcFormat="DF" if self.rate.endswith(" DF") else "NDF")
        gap = ET.SubElement(ET.SubElement(seq, "spine"), "gap", start="0s", duration=duration)
        for p in self.points:
            ET.SubElement(gap, "marker", start=clock(p.frame), duration=clock(1), value=p.label)
        return b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(root, encoding="utf-8")


def restore(raw: bytes) -> Plan:
    digest, _, data = raw.partition(b"\n")
    if hashlib.sha256(data).hexdigest().encode() != digest:
        raise ValueError
    rate, first, marks = json.loads(data)
    return Plan.make(marks, rate, first)

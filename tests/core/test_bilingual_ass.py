import json
from pathlib import Path
import zipfile

import pytest

from core import convert
from core.writers import ass, bilingual_srt as bilingual


CUE = dict(start=1.25, end=3, text="می‌روم\nالعربية", speaker="A,\nB")


def test_positioned_pairs():
    body = ass.write_bilingual([CUE, dict(CUE, start=0)], ["中文,字", r"{\an8}\N"])
    styles = [line.split(",") for line in body.splitlines() if line.startswith("Style:")]
    assert [(s[0], s[18]) for s in styles] == [("Style: Original", "8"), ("Style: Translation", "2")]
    events = [line.split(",", 9) for line in body.splitlines() if line.startswith("Dialogue:")]
    assert len(events) == 4
    for i, start in [(0, "0:00:01.25"), (2, "0:00:00.00")]:
        for event, style in zip(events[i:i+2], ["Original", "Translation"]):
            assert event[1:5] == [start, "0:00:03.00", style, "A; B"]
    assert events[0][-1] == "می‌روم\\Nالعربية"
    assert events[1][-1] == "中文,字"
    assert r"{\an8}" not in body and r"\N" not in events[3][-1]


@pytest.mark.parametrize("change,target", [
    ({}, " "), ({}, None), ({"text": ""}, "中文"), ({"end": 1.251}, "فارسی"),
    ({"start": -1}, "ไทย"), ({"start": None}, "Hello"), ({"end": float("nan")}, "Việt"),
])
def test_invalid_pair_aborts(tmp_path, change, target):
    with pytest.raises(ValueError):
        bilingual.SavedBilingual([CUE, dict(CUE, **change)], ["Hello", target],
                                 source_json="a.json", language="en", target=str(tmp_path / "a.ass"),
                                 format="ass")
    assert not list(tmp_path.iterdir())


def test_disk_full_and_restart(tmp_path, monkeypatch):
    path = tmp_path / "نام.ass"
    path.write_bytes(b"keep")
    result = bilingual.SavedBilingual([CUE], ["中文"], source_json="a.json",
                                     language="zh", target=str(path), format="ass")
    with monkeypatch.context() as patch:
        def full(*args):
            raise OSError(28, "disk full")
        patch.setattr(convert, "_publish_new_output", full)
        bilingual.retry_save(result)
    assert result.error and bilingual._valid_recovery(result)
    archive = result.recovery_path
    del result
    with zipfile.ZipFile(archive) as z:
        assert json.loads(z.read("metadata.json"))["format"] == "ass"
        body = z.read("translation.ass")
    restored = convert._publish_new_output(str(path), body)
    assert Path(restored).read_bytes() == body and path.read_bytes() == b"keep"


@pytest.mark.parametrize("fmt,record,valid", [
    ("srt", {}, True), ("ass", {}, False), ("srt", {"format": "ass"}, False),
    ("ass", {"version": 1, "format": "srt"}, False), ("srt", {"version": 1}, True),
])
def test_recovery_format(tmp_path, fmt, record, valid):
    result = bilingual.SavedBilingual([CUE], ["Hello"], source_json="a.json", language="en",
                                     target=str(tmp_path / ("a." + fmt)), format=fmt)
    result.recovery_path = bilingual._save_recovery(result)
    with zipfile.ZipFile(result.recovery_path) as z:
        metadata = json.loads(z.read("metadata.json"))
    del metadata["version"], metadata["format"]
    with zipfile.ZipFile(result.recovery_path, "w") as z:
        z.writestr("metadata.json", json.dumps({**metadata, **record}))
        z.writestr("translation." + fmt, result.body)
    assert bilingual._valid_recovery(result) is valid


@pytest.mark.parametrize("segments,targets", [([], []), ([CUE], []), ([None], ["中文"])])
def test_missing_pair(segments, targets):
    with pytest.raises(ValueError):
        ass.write_bilingual(segments, targets)


def test_literal_path_round_trip():
    path = r"C:\new\درس\N{test}.txt"
    body = ass.write_bilingual([CUE], [path])
    assert convert._parse_ass(body, "sample.ass")[1]["text"] == path

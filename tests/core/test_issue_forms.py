"""A public report must be possible with only non-identifying observations."""
from pathlib import Path
import re

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
HELP = "https://github.com/Milomilo777/whisper-transcriber-suite/blob/master/docs/TESTING.md#"


@pytest.mark.parametrize("kind,example", [
    ("recognition", dict(setup="2.7, Faster-Whisper unknown, tiny unknown",
                         audio="English, silence", timing="00:05, repetition, twice")),
    ("download", dict(setup="2.7 Windows portable", site="Example",
                      selection="single, MP4, no captions", stage="conversion",
                      tools="unknown", error="conversion failed")),
])
def test_public_report(kind, example):
    form = yaml.safe_load((ROOT / f".github/ISSUE_TEMPLATE/{kind}.yml").read_text("utf-8"))
    assert form["name"] and form["description"]
    intro, *fields = form["body"]
    assert intro["type"] == "markdown"
    notice = intro["attributes"]["value"]
    assert "public" in notice and "full logs" in notice
    assert HELP + kind + "-report" in notice
    assert f"## {kind.title()} report\n" in (ROOT / "docs/TESTING.md").read_text("utf-8")
    assert len(fields) == len(example) and {f["id"] for f in fields} == set(example)
    labels = {f["id"]: f["attributes"]["label"].lower() for f in fields}
    if kind == "download":
        assert "site name only" in labels["site"] and "leave out links" in labels["site"]
        assert "short error" in labels["error"] and "private details removed" in labels["error"]
    assert "recordings, transcripts and full logs private" in notice
    assert "links, paths, passwords, cookies and account details" in notice
    for field in fields:
        assert not re.search(r"\b(urls?|transcripts?|recordings?|attachments?|logs?|passwords?|paths?|cookies?)\b",
                             labels[field["id"]])
        assert field["type"] == "input" and field["attributes"]["label"]
        assert not field.get("validations", {}).get("required", False)
        assert example[field["id"]]
